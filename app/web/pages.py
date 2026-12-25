"""Server-rendered pages."""
import hmac
from datetime import datetime, timedelta
from pathlib import Path
from typing import Annotated
from zoneinfo import ZoneInfo, available_timezones

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates
from markupsafe import Markup, escape
from sqlalchemy import func, select
from sqlalchemy.orm import Session, joinedload

from ..config import get_settings
from ..db import get_db, utcnow
from ..models import ActionItem, ExtractedInfo, LoginSession, Notification, ProcessingEvent, Reminder, Source, User
from ..nlp.classify import CATEGORIES
from ..security import current_session
from ..services import calendar, digest, gmail, notify, pipeline
from ..services.reminders import OPEN, describe_due

router = APIRouter(include_in_schema=False)
templates = Jinja2Templates(directory=Path(__file__).parent / "templates")
templates.env.trim_blocks = templates.env.lstrip_blocks = True
DB = Annotated[Session, Depends(get_db)]

ZONES = sorted(z for z in available_timezones() if "/" in z and not z.startswith(("Etc/", "SystemV/")))
KINDS = {"document": "Document", "whatsapp": "WhatsApp chat", "email": "Email", "text": "Pasted text"}
PRIORITY_NAMES = {"critical": "Critical", "high": "High", "normal": "Normal", "info": "Info"}
STATUS_NAMES = {"pending": "Pending", "in_progress": "In progress", "completed": "Completed", "dismissed": "Dismissed"}
FACT_NAMES = {
    "deadline": "Deadlines", "event": "Events and interviews", "amount": "Payment amounts", "required_document": "What to bring or submit",
    "requirement": "Eligibility and requirements", "instruction": "Important instructions", "decision": "Decisions", "commitment": "Promises and requests",
    "question": "Possibly unanswered questions", "contact": "Contacts and links", "location": "Places", "person": "People", "organisation": "Organisations",
    "date": "Other dates", "time": "Other times",
}
NAV = [
    ("", [("dashboard", "/", "Dashboard"), ("inbox", "/inbox", "Inbox"), ("tasks", "/tasks", "Tasks"), ("reminders", "/reminders", "Reminders")]),
    ("Add", [("documents", "/documents", "Documents"), ("whatsapp", "/whatsapp", "WhatsApp chat"), ("email", "/email", "Email")]),
    ("Find", [("info", "/info", "Important information"), ("ask", "/ask", "Ask your documents"), ("digest", "/digest", "Daily digest")]),
    ("Set up", [("integrations", "/integrations", "Integrations"), ("settings", "/settings", "Settings")]),
]


class NeedsLogin(Exception):
    pass


def page_session(session: LoginSession | None = Depends(current_session)) -> LoginSession:
    if session is None:
        raise NeedsLogin
    return session


Here = Annotated[LoginSession, Depends(page_session)]


def render(request: Request, db: Session, session: LoginSession, name: str, page: str, **ctx) -> HTMLResponse:
    user = session.user
    zone = ZoneInfo(user.timezone)

    def day(value: datetime | None, clock: bool = False) -> str:
        if value is None:
            return ""
        local = value.astimezone(zone)
        year = f" {local.year}" if local.year != utcnow().astimezone(zone).year else ""
        return f"{local.day} {local:%b}{year}" + (f", {local.strftime('%I:%M %p').lstrip('0')}" if clock else "")

    unread = db.scalar(select(func.count(Notification.id)).where(Notification.user_id == user.id, Notification.channel == "in_app", Notification.read_at.is_(None)))
    return templates.TemplateResponse(request, f"{name}.html", {
        "user": user, "csrf": session.csrf_token, "page": page, "nav": NAV, "unread": unread, "cfg": get_settings(), "day": day,
        "due": lambda t: describe_due(t, zone), "local": lambda v: v.astimezone(zone), "kinds": KINDS, "priorities": PRIORITY_NAMES, "statuses": STATUS_NAMES,
        "categories": CATEGORIES, "fact_names": FACT_NAMES, "now": utcnow().astimezone(zone), "mark": highlight, **ctx})


def highlight(excerpt: str, phrase: str) -> Markup:
    """Escape an excerpt and mark the phrase the fact came from."""
    at = excerpt.lower().find(phrase.lower()) if phrase else -1
    if at < 0:
        return escape(excerpt)
    end = at + len(phrase)
    return escape(excerpt[:at]) + Markup("<mark>") + escape(excerpt[at:end]) + Markup("</mark>") + escape(excerpt[end:])


@router.get("/login", response_class=HTMLResponse)
def login(request: Request, session: Annotated[LoginSession | None, Depends(current_session)]):
    if session:
        return RedirectResponse("/", 303)
    return templates.TemplateResponse(request, "login.html", {"cfg": get_settings()})


@router.get("/forgot", response_class=HTMLResponse)
def forgot(request: Request):
    return templates.TemplateResponse(request, "forgot.html", {"cfg": get_settings()})


@router.get("/reset", response_class=HTMLResponse)
def reset(request: Request):
    return templates.TemplateResponse(request, "reset.html", {})


@router.get("/privacy", response_class=HTMLResponse)
def privacy(request: Request):
    return templates.TemplateResponse(request, "privacy.html", {"cfg": get_settings()})


@router.get("/", response_class=HTMLResponse)
def dashboard(request: Request, here: Here, db: DB):
    user = here.user
    now = utcnow().astimezone(ZoneInfo(user.timezone))
    groups = digest.buckets(db, user)
    dated = [t for k in ("overdue", "today", "soon", "events", "later") for t in groups[k]]
    strip = []
    for offset in range(14):
        date = now.date() + timedelta(offset)
        items = [t for t in dated if t.due_at.astimezone(now.tzinfo).date() == date]
        top = min((list(PRIORITY_NAMES).index(t.priority) for t in items), default=None)
        strip.append({"date": date, "items": items, "level": None if top is None else list(PRIORITY_NAMES)[top]})
    upcoming = [t for k in ("today", "soon", "events", "later") for t in groups[k]]
    recent = select(Source).where(Source.user_id == user.id, Source.status == "ready").order_by(Source.imported_at.desc())
    return render(request, db, here, "dashboard", "dashboard", groups=groups, strip=strip,
                  critical=[t for t in dated if t.priority == "critical" and t not in groups["overdue"]],
                  interviews=[t for t in upcoming if t.kind == "event" and (t.priority_factors or {}).get("event_type") in ("interview", "exam")][:4],
                  meetings=[t for t in upcoming if t.kind == "event" and (t.priority_factors or {}).get("event_type") not in ("interview", "exam")][:4],
                  payments=[t for t in upcoming + groups["overdue"] if t.kind == "payment"][:4],
                  unread_items=db.scalars(recent.where(Source.is_read.is_(False), Source.priority.in_(["critical", "high"])).limit(4)).all(),
                  recent_docs=db.scalars(recent.where(Source.kind != "whatsapp").limit(3)).all(),
                  recent_chats=db.scalars(recent.where(Source.kind == "whatsapp").limit(2)).all(),
                  total=db.scalar(select(func.count(Source.id)).where(Source.user_id == user.id)))


@router.get("/inbox", response_class=HTMLResponse)
def inbox(request: Request, here: Here, db: DB, kind: str = "", priority: str = "", category: str = "", status: str = "", since: str = "", q: str = ""):
    query = select(Source).options(joinedload(Source.document)).where(Source.user_id == here.user.id)
    for column, value in ((Source.kind, kind), (Source.priority, priority), (Source.category, category)):
        if value:
            query = query.where(column == value)
    if status in ("read", "unread"):
        query = query.where(Source.is_read.is_(status == "read"))
    elif status:
        query = query.where(Source.status == status)
    if since in ("1", "7", "30"):
        query = query.where(Source.imported_at >= utcnow() - timedelta(days=int(since)))
    if q:
        query = query.where(Source.id.in_(pipeline.search_ids(db, here.user.id, q[:100])))
    rows = db.scalars(query.order_by(Source.imported_at.desc()).limit(200)).all()
    dates: dict[str, list] = {}
    actions: dict[str, int] = {}
    if rows:
        ids = [r.id for r in rows]
        for t in db.scalars(select(ActionItem).where(ActionItem.source_id.in_(ids), ActionItem.status.in_(OPEN)).order_by(ActionItem.due_at)):
            actions[t.source_id] = actions.get(t.source_id, 0) + 1
            if t.due_at and len(dates.setdefault(t.source_id, [])) < 2:
                dates[t.source_id].append(t)
    total = db.scalar(select(func.count(Source.id)).where(Source.user_id == here.user.id))
    return render(request, db, here, "inbox", "inbox", rows=rows, dates=dates, actions=actions, total=total,
                  f={"kind": kind, "priority": priority, "category": category, "status": status, "since": since, "q": q})


@router.get("/item/{source_id}", response_class=HTMLResponse)
def item(request: Request, source_id: str, here: Here, db: DB, at: int = -1):
    source = db.get(Source, source_id)
    if source is None or source.user_id != here.user.id:
        raise HTTPException(404)
    if not source.is_read and source.status == "ready":
        source.is_read = True
        db.commit()
    order = list(FACT_NAMES)
    facts: dict[str, list[ExtractedInfo]] = {}
    for f in sorted(source.facts, key=lambda f: (order.index(f.kind) if f.kind in order else 99, f.char_start)):
        facts.setdefault(f.kind, []).append(f)
    history = db.scalars(select(ProcessingEvent).where(ProcessingEvent.source_id == source.id).order_by(ProcessingEvent.created_at.desc()).limit(8)).all()
    doc = source.document
    pages = []
    if doc and db.scalar(select(func.length(type(doc).content)).where(type(doc).id == doc.id)):
        pages = [1] if doc.media_type.startswith("image/") else list(range(1, min(doc.page_count or 0, 60) + 1)) if doc.media_type == "application/pdf" else []
    similar = db.get(Source, source.similar_to) if source.similar_to else None
    return render(request, db, here, "item", "inbox", s=source, facts=facts, history=history, pages=pages, has_file=bool(doc and doc.size_bytes and (pages or _stored(db, doc))),
                  similar=similar if similar and similar.user_id == here.user.id else None, marked=_marked_text(source, at),
                  tasks=sorted(source.tasks, key=lambda t: (t.status not in OPEN, t.due_at is None, t.due_at or utcnow())))


def _stored(db: Session, doc) -> bool:
    return bool(db.scalar(select(type(doc).content.is_not(None)).where(type(doc).id == doc.id)))


def _marked_text(source: Source, at: int) -> Markup:
    """The full text with every dated or key fact highlighted where it was found."""
    text = source.text or ""
    spans, last = [], 0
    keep = {"deadline", "event", "amount", "decision", "commitment", "required_document", "requirement"}
    for f in sorted(source.facts, key=lambda f: (f.char_start, -f.char_end)):
        if f.kind in keep and f.char_start >= last and f.char_end <= len(text) and f.char_end - f.char_start <= 400:
            spans.append((f.char_start, f.char_end, f.id))
            last = f.char_end
    out, cursor, anchored = Markup(""), 0, False
    for start, end, fact_id in spans:
        if at >= 0 and not anchored and at <= start:
            out += escape(text[cursor:max(at, cursor)]) + Markup('<span id="here"></span>')
            cursor, anchored = max(at, cursor), True
        out += escape(text[cursor:start]) + Markup('<mark id="f-{}">').format(fact_id) + escape(text[start:end]) + Markup("</mark>")
        cursor = end
    if at >= cursor and not anchored:
        out += escape(text[cursor:at]) + Markup('<span id="here"></span>')
        cursor = at
    return out + escape(text[cursor:])


@router.get("/documents", response_class=HTMLResponse)
def documents_page(request: Request, here: Here, db: DB):
    return render(request, db, here, "documents", "documents", recent=_recent(db, here.user, ["document", "text"]))


@router.get("/whatsapp", response_class=HTMLResponse)
def whatsapp_page(request: Request, here: Here, db: DB):
    return render(request, db, here, "whatsapp", "whatsapp", recent=_recent(db, here.user, ["whatsapp"]))


@router.get("/email", response_class=HTMLResponse)
def email_page(request: Request, here: Here, db: DB):
    return render(request, db, here, "email", "email", recent=_recent(db, here.user, ["email"]), gmail=gmail.connection(db, here.user))


def _recent(db: Session, user: User, kinds: list[str]):
    return db.scalars(select(Source).options(joinedload(Source.document)).where(Source.user_id == user.id, Source.kind.in_(kinds)).order_by(Source.imported_at.desc()).limit(8)).all()


@router.get("/info", response_class=HTMLResponse)
def info(request: Request, here: Here, db: DB, kind: str = "deadline"):
    user = here.user
    kind = kind if kind in FACT_NAMES else "deadline"
    counts = dict(db.execute(select(ExtractedInfo.kind, func.count(ExtractedInfo.id)).where(ExtractedInfo.user_id == user.id).group_by(ExtractedInfo.kind)).all())
    query = select(ExtractedInfo).options(joinedload(ExtractedInfo.source)).where(ExtractedInfo.user_id == user.id, ExtractedInfo.kind == kind)
    order = [ExtractedInfo.when_at] if kind in ("deadline", "event", "date") else [ExtractedInfo.created_at.desc()]
    rows = db.scalars(query.order_by(*order).limit(300)).all()
    if kind in ("deadline", "event", "date"):  # upcoming first, then the past, newest first
        now = utcnow()
        rows = [r for r in rows if r.when_at and r.when_at >= now] + [r for r in reversed(rows) if not r.when_at or r.when_at < now]
    return render(request, db, here, "info", "info", kind=kind, counts=counts, rows=rows)


@router.get("/tasks", response_class=HTMLResponse)
def tasks(request: Request, here: Here, db: DB, show: str = "open"):
    query = select(ActionItem).options(joinedload(ActionItem.source)).where(ActionItem.user_id == here.user.id)
    groups = digest.buckets(db, here.user) if show == "open" else {}
    past = []
    if show == "open":
        listed = {t.id for g in groups.values() for t in g}
        past = [t for t in db.scalars(query.where(ActionItem.status.in_(OPEN), ActionItem.kind == "event").order_by(ActionItem.due_at.desc()).limit(50)) if t.id not in listed]
        rows = []
    else:
        rows = db.scalars(query.where(ActionItem.status == ("dismissed" if show == "dismissed" else "completed")).order_by(ActionItem.completed_at.desc(), ActionItem.created_at.desc()).limit(200)).all()
    return render(request, db, here, "tasks", "tasks", groups=groups, rows=rows, show=show, past=past)


@router.get("/reminders", response_class=HTMLResponse)
def reminders_page(request: Request, here: Here, db: DB):
    user = here.user
    upcoming = db.scalars(select(Reminder).options(joinedload(Reminder.task)).where(Reminder.user_id == user.id, Reminder.state == "scheduled").order_by(Reminder.remind_at).limit(100)).all()
    history = db.scalars(select(Notification).where(Notification.user_id == user.id).order_by(Notification.created_at.desc()).limit(100)).all()
    tasks_ = digest.open_tasks(db, user)[:200]
    return render(request, db, here, "reminders", "reminders", upcoming=upcoming, history=history, tasks=tasks_)


@router.get("/ask", response_class=HTMLResponse)
def ask_page(request: Request, here: Here, db: DB):
    sources = db.execute(select(Source.id, Source.title).where(Source.user_id == here.user.id, Source.status == "ready").order_by(Source.imported_at.desc()).limit(100)).all()
    return render(request, db, here, "ask", "ask", sources=sources)


@router.get("/digest", response_class=HTMLResponse)
def digest_page(request: Request, here: Here, db: DB):
    return render(request, db, here, "digest", "digest", d=digest.build(db, here.user), sections=digest.SECTIONS, ready=_channels(here.user))


def _channels(user: User) -> dict[str, bool]:
    return {c: notify.channel_ready(user, c) for c in ("in_app", "email", "whatsapp")}


@router.get("/integrations", response_class=HTMLResponse)
def integrations(request: Request, here: Here, db: DB, gmail_result: str = ""):
    cfg = get_settings()
    messages = {"connected": "Gmail is connected.", "cancelled": "Gmail was not connected: permission wasn't given.", "failed": "Gmail couldn't be connected. Try again."}
    return render(request, db, here, "integrations", "integrations", gmail=gmail.connection(db, here.user), result=messages.get(gmail_result, ""),
                  redirect_uri=gmail.redirect_uri(), ready=_channels(here.user),
                  feed=f"{cfg.base_url.rstrip('/')}/calendar/{here.user.calendar_token}.ics" if here.user.calendar_token else "")


@router.get("/settings", response_class=HTMLResponse)
def settings_page(request: Request, here: Here, db: DB):
    return render(request, db, here, "settings", "settings", zones=ZONES, ready=_channels(here.user))


# --- OAuth, calendar feed and webhooks -----------------------------------------------------------------
@router.post("/integrations/gmail/connect")
async def gmail_connect(request: Request, here: Here):
    form = await request.form()
    if not hmac.compare_digest(str(form.get("csrf", "")), here.csrf_token):
        raise HTTPException(403)
    if not get_settings().gmail_ready or here.user.is_guest:
        return RedirectResponse("/integrations", 303)
    url, state, verifier = gmail.authorization_url()
    response = RedirectResponse(url, 303)
    response.set_cookie("gmail_oauth", f"{state}.{verifier}", max_age=600, httponly=True, samesite="lax", secure=get_settings().production, path="/integrations/gmail")
    return response


@router.get("/integrations/gmail/callback")
def gmail_callback(request: Request, here: Here, db: DB, code: str = "", state: str = "", error: str = ""):
    expected, _, verifier = request.cookies.get("gmail_oauth", "").partition(".")
    outcome = "failed"
    if error:
        outcome = "cancelled"
    elif code and expected and hmac.compare_digest(state.encode(), expected.encode()):
        try:
            gmail.complete(db, here.user, code, verifier)
            outcome = "connected"
        except gmail.GmailError:
            outcome = "failed"
    response = RedirectResponse(f"/integrations?gmail_result={outcome}", 303)
    response.delete_cookie("gmail_oauth", path="/integrations/gmail")
    return response


@router.get("/calendar/{token}.ics")
def calendar_feed(token: str, db: DB):
    user = db.scalar(select(User).where(User.calendar_token == token)) if len(token) > 20 else None
    if user is None or (user.expires_at and user.expires_at < utcnow()):
        raise HTTPException(404)
    return Response(calendar.feed(db, user), media_type="text/calendar; charset=utf-8", headers={"Cache-Control": "private, max-age=900"})


@router.get("/webhooks/whatsapp")
def whatsapp_verify(request: Request):
    cfg, q = get_settings(), request.query_params
    if cfg.whatsapp_verify_token and hmac.compare_digest(q.get("hub.verify_token", "").encode(), cfg.whatsapp_verify_token.encode()):
        return Response(q.get("hub.challenge", ""), media_type="text/plain")
    raise HTTPException(403)


@router.post("/webhooks/whatsapp")
async def whatsapp_webhook(request: Request, db: DB):
    import hashlib
    import json

    secret, body = get_settings().whatsapp_app_secret, await request.body()
    expected = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    if not secret or not hmac.compare_digest(request.headers.get("x-hub-signature-256", "").encode(), expected.encode()):
        raise HTTPException(403)
    try:
        payload = json.loads(body)
    except ValueError as exc:
        raise HTTPException(400) from exc
    return {"updated": notify.apply_whatsapp_status(db, payload)}
