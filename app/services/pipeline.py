"""Import and processing pipeline: file or text in, structured facts, tasks and searchable passages out."""
import hashlib
import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime
from zoneinfo import ZoneInfo

import numpy as np
from sqlalchemy import delete, func, select, update
from sqlalchemy.orm import Session

from .. import db as database
from ..config import get_settings
from ..db import utcnow
from ..ingest import ImportProblem, documents, email_import, whatsapp
from ..models import (
    ActionItem,
    Chunk,
    Conversation,
    Document,
    ExtractedInfo,
    Message,
    ProcessingEvent,
    Source,
    User,
)
from ..nlp import chat as chat_nlp
from ..nlp import classify, extract, priority, summarize
from ..nlp.dates import find_dates
from ..nlp.embeddings import embed
from ..nlp.preprocess import chunk, clean_text, shorten
from ..security import keyed_digest
from . import reminders

log = logging.getLogger("docusense.pipeline")
_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="process")
_busy = threading.Lock()
STALE_DAYS = 7  # deadlines further in the past than this are kept as facts but do not become tasks


class DuplicateImport(Exception):
    def __init__(self, source: Source) -> None:
        super().__init__("duplicate")
        self.source = source


def sha(data: bytes) -> str:
    """Keyed, so the stored fingerprint does not reveal whether a known file was imported."""
    return keyed_digest(hashlib.sha256(data).hexdigest())


def _create(db: Session, user: User, *, kind: str, title: str, raw: bytes, origin="upload", text="", **extra) -> Source:
    limit = get_settings().guest_max_items if user.is_guest else get_settings().user_max_items
    if db.scalar(select(func.count(Source.id)).where(Source.user_id == user.id)) >= limit:
        raise ImportProblem(f"You've reached the limit of {limit} imported items. Delete some to add more.")
    fingerprint = sha(kind.encode() + b":" + raw)
    existing = db.scalar(select(Source).where(Source.user_id == user.id, Source.sha256 == fingerprint))
    if existing:
        raise DuplicateImport(existing)
    source = Source(user_id=user.id, kind=kind, origin=origin, title=shorten(title, 290) or "Untitled", sha256=fingerprint, text=text, **extra)
    db.add(source)
    db.flush()
    return source


def import_file(db: Session, user: User, filename: str, data: bytes, kind: str) -> Source:
    """Validate and store an upload. Parsing happens later in process()."""
    filename = documents.safe_filename(filename)
    allowed = {"document": documents.DOCUMENT_TYPES, "whatsapp": {".txt"}, "email": {".eml", ".txt"}}[kind]
    ext = documents.validate(filename, data, allowed)
    if kind == "document" and ext == ".txt" and whatsapp.looks_like_export(documents.decode_text(data)):
        kind = "whatsapp"
    if kind == "whatsapp" and not whatsapp.looks_like_export(documents.decode_text(data)):
        whatsapp.parse(documents.decode_text(data))  # raises a helpful message, or accepts a one-line export
    source = _create(db, user, kind=kind, title=filename, raw=data)
    db.add(Document(user_id=user.id, source_id=source.id, filename=filename, media_type=documents.MEDIA_TYPES[ext],
                    size_bytes=len(data), content=data))
    db.commit()
    return source


def import_text(db: Session, user: User, text: str, title: str = "", kind: str = "text", origin: str = "paste") -> Source:
    text = text.strip()
    if len(text) < 10:
        raise ImportProblem("Paste at least a sentence of text.")
    if len(text) > get_settings().max_text_chars:
        raise ImportProblem(f"Pasted text is limited to {get_settings().max_text_chars:,} characters.")
    if kind == "text" and whatsapp.looks_like_export(text):
        kind = "whatsapp"
    source = _create(db, user, kind=kind, title=title or shorten(text.split("\n")[0], 80), raw=text.encode(), origin=origin, text=text)
    db.commit()
    return source


def enqueue(source_id: str) -> None:
    if get_settings().process_inline:
        process(source_id)
    else:
        _pool.submit(process, source_id)


def recover_interrupted() -> None:
    """After a restart: resume what was waiting, and report what was cut off instead of looping on it."""
    with database.SessionLocal() as db:
        db.execute(update(Source).where(Source.status == "processing").values(
            status="failed", error="Processing was interrupted by a server restart. Choose Retry to run it again."))
        db.commit()
        waiting = db.scalars(select(Source.id).where(Source.status == "queued").order_by(Source.imported_at)).all()
    for source_id in waiting:
        enqueue(source_id)


def process(source_id: str) -> None:
    with _busy, database.SessionLocal() as db:
        claimed = db.execute(update(Source).where(Source.id == source_id, Source.status == "queued").values(status="processing", error=None))
        db.commit()
        if not claimed.rowcount:
            return
        source = db.get(Source, source_id)
        user = db.get(User, source.user_id)
        try:
            _run(db, user, source)
            source.status = "ready"
            db.commit()
        except Exception as exc:
            db.rollback()
            known = isinstance(exc, ImportProblem)
            if not known:
                log.error("processing failed source=%s error=%s", source_id, type(exc).__name__)  # no content in logs
            message = str(exc) if known else "Something went wrong while reading this item. Choose Retry, or import it again."
            db.execute(update(Source).where(Source.id == source_id).values(status="failed", error=message[:500]))
            db.commit()


def _run(db: Session, user: User, source: Source) -> None:
    zone = ZoneInfo(user.timezone)
    now = utcnow().astimezone(zone)
    for table in (ExtractedInfo, Chunk, Message, Conversation):
        db.execute(delete(table).where(table.source_id == source.id))
    db.execute(delete(ActionItem).where(ActionItem.source_id == source.id))

    @contextmanager
    def stage(name: str):
        began = time.perf_counter()
        event = ProcessingEvent(user_id=user.id, source_id=source.id, stage=name, status="ok")
        yield event
        event.duration_ms = round((time.perf_counter() - began) * 1000)
        db.add(event)

    doc = source.document
    data = doc.content if doc else None
    if doc and data is None:
        raise ImportProblem("The original file wasn't kept, so it can't be processed again. Upload it once more.")
    notes: list[str] = []
    page_at = None
    lines: list[chat_nlp.ChatLine] = []
    ref, ref_known = now, source.kind != "document"

    with stage("extract") as event:
        if source.kind == "whatsapp":
            raw = documents.decode_text(data) if data is not None else source.text
            parsed = whatsapp.parse(raw, user.timezone, user.date_order)
            keep = parsed.messages[-3000:]
            if len(parsed.messages) > len(keep):
                notes.append(f"Only the latest {len(keep):,} of {len(parsed.messages):,} messages were analysed.")
            notes += parsed.notes
            talk = Conversation(user_id=user.id, source_id=source.id, participants=parsed.participants, message_count=len(parsed.messages),
                                first_at=parsed.messages[0].sent_at, last_at=parsed.messages[-1].sent_at)
            db.add(talk)
            db.flush()
            text = ""
            for i, m in enumerate(keep):
                body = clean_text(m.body)
                prefix = f"[{m.sent_at:%d %b %Y, %I:%M %p}] {m.sender}: "
                offset = len(text) + len(prefix)
                text += prefix + body + "\n"
                lines.append(chat_nlp.ChatLine(m.sender, m.sent_at, body, offset))
                row = Message(user_id=user.id, source_id=source.id, conversation_id=talk.id, position=i, sender=m.sender[:300], sent_at=m.sent_at,
                              body=body, char_start=offset)
                db.add(row)
            source.received_at = parsed.messages[-1].sent_at
            source.sender = shorten(", ".join(parsed.participants), 290)
            ref = keep[-1].sent_at
            mine = [p for p in parsed.participants if any(chat_nlp._same(p, n) for n in user.chat_names)]
            if not mine and len(parsed.participants) > 2:
                notes.append("Add your WhatsApp name in Settings so requests and promises can be matched to you.")
            event.detail = f"{len(parsed.messages)} messages"
        elif source.kind == "email":
            if data is not None and doc.media_type == "message/rfc822":
                mail = email_import.parse_eml(data)
            else:
                mail = email_import.parse_pasted(documents.decode_text(data) if data is not None else source.text)
            text = mail.body or mail.subject
            notes += mail.notes
            source.title = shorten(mail.subject, 290) or source.title
            source.sender = shorten(mail.sender, 290) or None
            source.received_at = mail.sent_at or source.received_at
            if source.received_at:
                ref = source.received_at.astimezone(zone)
            db.add(Message(user_id=user.id, source_id=source.id, sender=source.sender, recipients=mail.recipients[:2000], subject=mail.subject[:500],
                           sent_at=mail.sent_at, body=text, external_id=mail.message_id and mail.message_id[:300]))
        elif doc:
            ext = "." + doc.filename.rsplit(".", 1)[-1].lower()
            result = documents.extract(ext, data)
            text, page_at = result.text, result.page_at
            doc.page_count, doc.ocr_pages = result.page_count, result.ocr_pages
            notes += result.notes
            event.detail = f"{len(text):,} characters" + (f", {result.ocr_pages} page(s) by OCR" if result.ocr_pages else "")
            stated = _document_date(text, now, user.date_order)
            if stated:
                ref, ref_known, source.received_at = stated, True, stated
        else:
            text = clean_text(source.text)
            source.received_at = source.received_at or now
        source.text = text
        source.text_sha256 = sha(" ".join(text.lower().split()).encode())

    with stage("analyse") as event:
        if source.kind == "whatsapp":
            result = chat_nlp.analyse(lines, user.chat_names, order=user.date_order)
            source.summary = chat_nlp.summarise_chat(lines, result)
            topic = "\n".join(line.body for line in lines[-60:])
        else:
            title = source.title if source.kind == "email" else ""
            result = extract.extract_segment(text, ref, order=user.date_order, ref_known=ref_known, title=title, sender=source.sender)
            spans = [(h.start, h.end) for h in find_dates(text, ref, order=user.date_order)]
            source.summary = summarize.summarize(text, dates=spans)
            topic = f"{title}\n{text}"
        source.keywords = summarize.keywords(text)
        source.category, source.category_confidence = classify.classify(topic)
        event.detail = f"{len(result.facts)} facts, {len(result.tasks)} actions"

    with stage("index"):
        parts = chunk(text)[:400]
        vectors = embed([f"{source.title}. {p.text}" for p in parts])
        for i, (p, v) in enumerate(zip(parts, vectors, strict=True)):
            db.add(Chunk(user_id=user.id, source_id=source.id, position=i, text=p.text, char_start=p.start,
                         page=page_at(p.start) if page_at else None, embedding=v.tobytes()))
        _flag_similar(db, source, vectors, notes)

    with stage("save"):
        ids = _save_facts(db, user, source, result, page_at)
        _save_tasks(db, user, source, result, ids, now)
        rescore_source(db, source, now)
    if doc and not user.keep_originals:
        doc.content = None
    source.notes = notes
    db.flush()


def _document_date(text: str, now: datetime, order: str) -> datetime | None:
    """A notice's own "Date: 10 December 2026" line anchors relative dates and missing years."""
    import re

    head = re.search(r"^(?:date|dated|issued on|issue date|notice date)\s*[:\-–]?\s*(?P<d>[^\n]{6,40})$", text[:1500], re.I | re.M)
    if not head or not re.search(r"\d{4}|\d[/.-]\d+[/.-]\d\d", head["d"]):
        return None
    found = find_dates(head["d"], now, order=order)
    # A date still to come is more likely the event's own date than the day the notice was written.
    if found and not found[0].needs_confirmation and found[0].day <= now.date() and found[0].clock is None:
        return datetime.combine(found[0].day, datetime.min.time().replace(hour=9), tzinfo=now.tzinfo)
    return None


def _flag_similar(db: Session, source: Source, vectors: np.ndarray, notes: list[str]) -> None:
    others = db.execute(select(Source.id, Source.title, Source.text_sha256).where(
        Source.user_id == source.user_id, Source.id != source.id, Source.status == "ready")).all()
    if not others or not len(vectors):
        return
    match = next((o for o in others if o.text_sha256 == source.text_sha256), None)
    if match is None:
        mine = vectors.mean(axis=0)
        mine /= np.linalg.norm(mine)
        groups: dict[str, list[np.ndarray]] = {}
        for sid, blob in db.execute(select(Chunk.source_id, Chunk.embedding).where(Chunk.user_id == source.user_id, Chunk.source_id != source.id, Chunk.position < 40)):
            groups.setdefault(sid, []).append(np.frombuffer(blob, dtype=np.float32))
        best, best_score = None, 0.0
        for sid, rows in groups.items():
            centre = np.mean(rows, axis=0)
            value = float(centre @ mine / max(np.linalg.norm(centre), 1e-9))
            if value > best_score:
                best, best_score = sid, value
        if best_score >= 0.97:
            match = next((o for o in others if o.id == best), None)
    if match:
        source.similar_to = match.id
        notes.append(f"Very similar to “{shorten(match.title, 80)}”, which you already imported.")


def _save_facts(db, user, source, result, page_at) -> dict[int, str]:
    ids = {}
    for f in result.facts[:1500]:
        row = ExtractedInfo(
            user_id=user.id, source_id=source.id, kind=f.kind, label=f.label[:200], value=f.value, when_at=f.when, has_time=f.has_time,
            needs_confirmation=f.needs_confirmation, note=f.note and f.note[:300], method=f.method, excerpt=f.excerpt, char_start=f.start,
            char_end=f.end, page=page_at(f.start) if page_at else None, sender=f.sender and f.sender[:300])
        db.add(row)
        db.flush()
        ids[id(f)] = row.id
    return ids


def _save_tasks(db, user, source, result, ids, now) -> None:
    from datetime import timedelta

    for t in result.tasks[:60]:
        if t.due and t.due < now - timedelta(days=STALE_DAYS) or (t.kind == "event" and t.due and t.due < now):
            continue
        row = ActionItem(
            user_id=user.id, source_id=source.id, info_id=ids.get(id(t.fact)), kind=t.kind, title=t.title, description=t.description,
            due_at=t.due, due_has_time=t.has_time, needs_confirmation=t.needs_confirmation, note=t.note and t.note[:300], excerpt=t.excerpt)
        row.priority_factors = {"event_type": t.event_type} if t.event_type else {}
        db.add(row)
        db.flush()
        rescore_task(row, source.text if source.kind != "whatsapp" else t.excerpt, now)
        reminders.sync(db, user, row)


def search_ids(db: Session, user_id: str, words: str) -> list[str]:
    """Content is encrypted in the database, so text search decrypts and compares here."""
    needle, found = words.casefold(), []
    rows = db.execute(select(Source.id, Source.title, Source.sender, Source.text).where(Source.user_id == user_id)
                      .order_by(Source.imported_at.desc()).execution_options(yield_per=10))
    for source_id, title, sender, text in rows:
        if any(needle in (value or "").casefold() for value in (title, sender, text)):
            found.append(source_id)
    return found


def rescore_task(task: ActionItem, context: str, now: datetime) -> bool:
    """Recompute the score. A priority chosen by the user is never overwritten."""
    if task.priority_manual:
        return False
    event_type = (task.priority_factors or {}).get("event_type", "")
    due = task.due_at.astimezone(now.tzinfo) if task.due_at else None
    p = priority.score(f"{task.title} {task.excerpt} {context[:1500]}", now, due=due, has_time=task.due_has_time, kind=task.kind,
                       event_type=event_type, needs_confirmation=task.needs_confirmation)
    changed = (task.priority, task.priority_score, task.priority_reasons) != (p.level, p.score, p.reasons)
    if changed:
        task.priority, task.priority_score, task.priority_reasons = p.level, p.score, p.reasons
        task.priority_factors = {**p.factors, **({"event_type": event_type} if event_type else {})}
    return changed


def rescore_source(db: Session, source: Source, now: datetime) -> None:
    """An inbox item is as important as its most important open task."""
    if source.priority_manual:
        return
    db.flush()
    top = db.scalar(select(ActionItem).where(ActionItem.source_id == source.id, ActionItem.status.in_(["pending", "in_progress"]))
                    .order_by(ActionItem.priority_score.desc()).limit(1))
    if top:
        source.priority, source.priority_score = top.priority, top.priority_score
        source.priority_reasons = [f"From “{shorten(top.title, 80)}”", *top.priority_reasons]
    else:
        p = priority.score(source.text[-3000:] if source.kind == "whatsapp" else source.text[:6000], now, action=False)
        source.priority, source.priority_score, source.priority_reasons = p.level, p.score, p.reasons


def refresh_priorities(db: Session) -> int:
    """Deadlines get closer every day, so scores are recomputed by the scheduler."""
    changed, sources = 0, {}
    rows = db.scalars(select(ActionItem).where(ActionItem.status.in_(["pending", "in_progress"]), ActionItem.due_at.is_not(None),
                                               ActionItem.priority_manual.is_(False))).all()
    zones: dict[str, ZoneInfo] = {}
    for task in rows:
        zone = zones.get(task.user_id) or zones.setdefault(task.user_id, ZoneInfo(db.get(User, task.user_id).timezone))
        now = utcnow().astimezone(zone)
        source = task.source
        context = source.text if source and source.kind != "whatsapp" else task.excerpt
        if rescore_task(task, context, now):
            changed += 1
            if source:
                sources[source.id] = (source, now)
    for source, now in sources.values():
        rescore_source(db, source, now)
    db.commit()
    return changed
