"""JSON API. Every query is filtered by the signed-in user's id."""
import json
import logging
import re
import secrets
from datetime import datetime, time, timedelta
from typing import Annotated, Literal
from zoneinfo import ZoneInfo, available_timezones

from fastapi import APIRouter, BackgroundTasks, Depends, File, Header, HTTPException, Request, Response, UploadFile
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session

from ..config import get_settings
from ..db import get_db, utcnow
from ..ingest import ImportProblem, documents
from ..models import (
    PRIORITIES,
    TASK_STATUSES,
    ActionItem,
    Conversation,
    Digest,
    Document,
    ExtractedInfo,
    IntegrationConnection,
    LoginSession,
    Message,
    Notification,
    PasswordReset,
    Reminder,
    Source,
    User,
)
from ..nlp.classify import CATEGORIES
from ..security import (
    COOKIE,
    api_user,
    client_ip,
    digest,
    hash_password,
    keyed_digest,
    limiter,
    set_cookie,
    start_session,
    verify_password,
)
from ..services import ask as ask_service
from ..services import calendar, gmail, notify, pipeline, reminders
from ..services import digest as digest_service

router = APIRouter(prefix="/api")
log = logging.getLogger("docusense.accounts")
DB = Annotated[Session, Depends(get_db)]
Me = Annotated[User, Depends(api_user)]
EMAIL_RX = re.compile(r"^[^@\s]{1,64}@[^@\s]+\.[^@\s.]{2,}$")


def ours(request: Request) -> None:
    """Sign-in calls have no session yet; a custom header stops other sites from posting them."""
    if request.headers.get("x-requested-with") != "docusense":
        raise HTTPException(403, "Request blocked.")


def owned(db: Session, model, row_id: str, user: User):
    row = db.get(model, row_id)
    if row is None or row.user_id != user.id:  # same answer for "missing" and "someone else's"
        raise HTTPException(404, "Not found.")
    return row


# --- accounts -----------------------------------------------------------------------------------
class Credentials(BaseModel):
    email: str = Field(max_length=254)
    password: str = Field(max_length=200)

    @field_validator("email")
    @classmethod
    def _email(cls, v):
        v = v.strip().lower()
        if not EMAIL_RX.match(v):
            raise ValueError("Enter a valid email address.")
        return v


class Signup(Credentials):
    password: str = Field(min_length=10, max_length=200)
    name: str = Field("", max_length=80)
    timezone: str = ""


def _signed_in(db: Session, user: User) -> JSONResponse:
    token, _ = start_session(db, user)
    response = JSONResponse({"ok": True})
    set_cookie(response, token)
    return response


def _zone(name: str) -> str:
    return name if name in available_timezones() else get_settings().default_timezone


@router.post("/auth/signup", dependencies=[Depends(ours)])
def signup(body: Signup, request: Request, db: DB):
    if not get_settings().allow_signup:
        raise HTTPException(403, "New accounts are turned off on this server.")
    limiter.check(f"signup:{client_ip(request)}", 10, 3600)
    if db.scalar(select(User.id).where(User.email == body.email)):
        raise HTTPException(409, "An account with this email already exists. Sign in instead.")
    user = User(email=body.email, password_hash=hash_password(body.password), display_name=body.name.strip(), timezone=_zone(body.timezone),
                chat_names=[body.name.strip()] if body.name.strip() else [])
    db.add(user)
    db.flush()
    return _signed_in(db, user)


@router.post("/auth/login", dependencies=[Depends(ours)])
def login(body: Credentials, request: Request, db: DB):
    limiter.check(f"login:{client_ip(request)}", 30, 900)
    limiter.check(f"login:{body.email}", 8, 900)
    user = db.scalar(select(User).where(User.email == body.email))
    if not verify_password(user.password_hash if user else None, body.password):
        raise HTTPException(401, "That email and password don't match.")
    return _signed_in(db, user)


class Forgot(BaseModel):
    email: str = Field(max_length=254)


def _send_reset(user_email: str, link: str) -> None:
    try:
        notify.send_email(user_email, "Reset your DocuSense password",
                          f"Use this link to choose a new password. It works once, for 30 minutes.\n\n{link}\n\nIf you didn't ask for this, ignore this email. Your password stays the same.")
    except notify.DeliveryError as exc:
        log.error("reset email failed error=%s", exc)


@router.post("/auth/forgot", dependencies=[Depends(ours)])
def forgot_password(body: Forgot, request: Request, db: DB, background: BackgroundTasks):
    """Gives the same answer whether or not the account exists, and sends after replying so timing doesn't tell either."""
    if not get_settings().email_ready:
        raise HTTPException(409, "Password reset needs email, which isn't set up on this server yet.")
    email = body.email.strip().lower()
    limiter.check(f"forgot:{client_ip(request)}", 10, 3600)
    limiter.check(f"forgot:{email}", 3, 3600)
    user = db.scalar(select(User).where(User.email == email))
    if user:
        token = secrets.token_urlsafe(32)
        db.execute(delete(PasswordReset).where(PasswordReset.user_id == user.id))
        db.add(PasswordReset(token_hash=digest(token), user_id=user.id, expires_at=utcnow() + timedelta(minutes=30)))
        db.commit()
        # After "#" the token is never sent to a server, so it can't end up in access logs.
        background.add_task(_send_reset, email, f"{get_settings().base_url}/reset#{token}")
    return {"ok": True, "message": "If that address has an account, a reset link is on its way. Check your spam folder too."}


class Reset(BaseModel):
    token: str = Field(min_length=20, max_length=100)
    password: str = Field(min_length=10, max_length=200)


@router.post("/auth/reset", dependencies=[Depends(ours)])
def reset_password(body: Reset, request: Request, db: DB):
    limiter.check(f"reset:{client_ip(request)}", 20, 3600)
    row = db.get(PasswordReset, digest(body.token))
    used = db.execute(delete(PasswordReset).where(PasswordReset.token_hash == digest(body.token))) if row and row.expires_at > utcnow() else None
    if used is None or not used.rowcount:
        raise HTTPException(410, "This link has expired or was already used. Ask for a new one.")
    user = db.get(User, row.user_id)
    user.password_hash = hash_password(body.password)
    db.execute(delete(PasswordReset).where(PasswordReset.user_id == user.id))
    db.execute(delete(LoginSession).where(LoginSession.user_id == user.id))  # sign out everywhere
    db.commit()
    return _signed_in(db, user)


class Guest(BaseModel):
    timezone: str = ""


@router.post("/auth/guest", dependencies=[Depends(ours)])
def guest(body: Guest, request: Request, db: DB):
    cfg = get_settings()
    if not cfg.allow_guest:
        raise HTTPException(403, "Guest workspaces are turned off on this server.")
    limiter.check(f"guest:{client_ip(request)}", 10, 3600)
    user = User(is_guest=True, display_name="Guest", expires_at=utcnow() + timedelta(hours=cfg.guest_hours), timezone=_zone(body.timezone))
    db.add(user)
    db.flush()
    return _signed_in(db, user)


@router.post("/auth/logout")
def logout(request: Request, user: Me, db: DB):
    db.execute(delete(LoginSession).where(LoginSession.token_hash == digest(request.cookies.get(COOKIE, ""))))
    if user.is_guest:
        db.delete(user)
    db.commit()
    response = JSONResponse({"ok": True})
    response.delete_cookie(COOKIE)
    return response


# --- imports ------------------------------------------------------------------------------------
@router.post("/import/{kind}")
def import_files(kind: Literal["document", "whatsapp", "email"], user: Me, db: DB, files: Annotated[list[UploadFile], File()]):
    cfg = get_settings()
    limiter.check(f"import:{user.id}", 60, 3600)
    if len(files) > cfg.max_files_per_upload:
        raise HTTPException(413, f"Upload up to {cfg.max_files_per_upload} files at a time.")
    results = []
    for f in files:
        name = documents.safe_filename(f.filename or "")
        try:
            data = f.file.read(cfg.max_upload_mb * 1024 * 1024 + 1)
            source = pipeline.import_file(db, user, name, data, kind)
            results.append({"name": name, "status": "queued", "id": source.id})
        except pipeline.DuplicateImport as dup:
            db.rollback()
            results.append({"name": name, "status": "duplicate", "id": dup.source.id, "message": f"{name}: already imported."})
        except ImportProblem as problem:
            db.rollback()
            text = str(problem)
            results.append({"name": name, "status": "rejected", "message": text if text.startswith(name) else f"{name}: {text}"})
    for r in results:
        if r["status"] == "queued":
            pipeline.enqueue(r["id"])
    return {"results": results}


class Pasted(BaseModel):
    text: str = Field(max_length=250_000)
    title: str = Field("", max_length=200)
    kind: Literal["text", "email", "whatsapp"] = "text"


@router.post("/import-text")
def import_text(body: Pasted, user: Me, db: DB):
    limiter.check(f"import:{user.id}", 60, 3600)
    try:
        source = pipeline.import_text(db, user, body.text, body.title.strip(), body.kind)
    except pipeline.DuplicateImport as dup:
        return {"results": [{"name": "Pasted text", "status": "duplicate", "id": dup.source.id, "message": "You already imported this text."}]}
    except ImportProblem as problem:
        raise HTTPException(422, str(problem)) from problem
    pipeline.enqueue(source.id)
    return {"results": [{"name": source.title, "status": "queued", "id": source.id}]}


def source_json(s: Source) -> dict:
    return {
        "id": s.id, "kind": s.kind, "origin": s.origin, "title": s.title, "sender": s.sender, "received_at": s.received_at, "imported_at": s.imported_at,
        "category": s.category, "category_confidence": s.category_confidence, "summary": s.summary, "keywords": s.keywords, "priority": s.priority,
        "priority_score": s.priority_score, "priority_reasons": s.priority_reasons, "status": s.status, "error": s.error, "notes": s.notes,
        "is_read": s.is_read, "similar_to": s.similar_to,
    }


@router.get("/sources")
def list_sources(user: Me, db: DB, kind: str = "", priority: str = "", category: str = "", status: str = "", q: str = "", limit: int = 100):
    query = select(Source).where(Source.user_id == user.id)
    for column, value in ((Source.kind, kind), (Source.priority, priority), (Source.category, category), (Source.status, status)):
        if value:
            query = query.where(column == value)
    if q:
        query = query.where(Source.id.in_(pipeline.search_ids(db, user.id, q[:100])))
    rows = db.scalars(query.order_by(Source.imported_at.desc()).limit(min(max(limit, 1), 200)))
    return [source_json(s) for s in rows]


@router.get("/sources/status")
def sources_status(user: Me, db: DB, ids: str):
    wanted = ids.split(",")[:50]
    return {i: s for i, s in db.execute(select(Source.id, Source.status).where(Source.user_id == user.id, Source.id.in_(wanted)))}


@router.get("/sources/{source_id}")
def get_source(source_id: str, user: Me, db: DB):
    s = owned(db, Source, source_id, user)
    return {**source_json(s), "text": s.text, "facts": [fact_json(f) for f in s.facts], "tasks": [task_json(t) for t in s.tasks]}


class SourcePatch(BaseModel):
    priority: Literal["critical", "high", "normal", "info", "auto"] | None = None
    category: str | None = None
    is_read: bool | None = None


@router.patch("/sources/{source_id}")
def patch_source(source_id: str, body: SourcePatch, user: Me, db: DB):
    s = owned(db, Source, source_id, user)
    if body.priority == "auto":
        s.priority_manual = False
        pipeline.rescore_source(db, s, utcnow().astimezone(ZoneInfo(user.timezone)))
    elif body.priority:
        s.priority, s.priority_manual, s.priority_reasons = body.priority, True, ["You set this priority"]
    if body.category:
        if body.category not in CATEGORIES:
            raise HTTPException(422, "Unknown category.")
        s.category, s.category_confidence = body.category, None
    if body.is_read is not None:
        s.is_read = body.is_read
    db.commit()
    return source_json(s)


@router.post("/sources/{source_id}/retry")
def retry_source(source_id: str, user: Me, db: DB):
    s = owned(db, Source, source_id, user)
    if s.status in ("queued", "processing"):
        raise HTTPException(409, "This item is already being processed.")
    s.status = "queued"
    db.commit()
    pipeline.enqueue(s.id)
    return {"ok": True}


@router.delete("/sources/{source_id}")
def delete_source(source_id: str, user: Me, db: DB):
    db.delete(owned(db, Source, source_id, user))  # facts, tasks, reminders, passages and the file go with it
    db.commit()
    return {"ok": True}


def _content(db: Session, source_id: str, user: User) -> Document:
    doc = owned(db, Source, source_id, user).document
    if doc is None or doc.content is None:
        raise HTTPException(404, "The original file isn't stored.")
    return doc


@router.get("/sources/{source_id}/original")
def download_original(source_id: str, user: Me, db: DB):
    from urllib.parse import quote

    doc = _content(db, source_id, user)
    return Response(doc.content, media_type="application/octet-stream",
                    headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(doc.filename)}"})


@router.get("/sources/{source_id}/preview/{page}")
def preview(source_id: str, page: int, user: Me, db: DB):
    doc = _content(db, source_id, user)
    if doc.media_type in ("image/png", "image/jpeg"):
        return Response(doc.content, media_type=doc.media_type)
    if doc.media_type != "application/pdf":
        raise HTTPException(404, "No preview for this file type.")
    try:
        return Response(documents.render_preview(doc.content, page - 1), media_type="image/png")
    except IndexError as exc:
        raise HTTPException(404, "No such page.") from exc


# --- facts ----------------------------------------------------------------------------------------
def fact_json(f: ExtractedInfo) -> dict:
    return {k: getattr(f, k) for k in ("id", "source_id", "kind", "label", "value", "when_at", "has_time", "needs_confirmation", "note",
                                       "method", "excerpt", "char_start", "char_end", "page", "sender")}


@router.get("/facts")
def list_facts(user: Me, db: DB, kind: str = "", limit: int = 200):
    query = select(ExtractedInfo).where(ExtractedInfo.user_id == user.id)
    if kind:
        query = query.where(ExtractedInfo.kind == kind)
    return [fact_json(f) for f in db.scalars(query.order_by(ExtractedInfo.created_at.desc()).limit(min(limit, 500)))]


@router.delete("/facts/{fact_id}")
def delete_fact(fact_id: str, user: Me, db: DB):
    db.delete(owned(db, ExtractedInfo, fact_id, user))
    db.commit()
    return {"ok": True}


# --- tasks ----------------------------------------------------------------------------------------
def task_json(t: ActionItem) -> dict:
    return {k: getattr(t, k) for k in ("id", "source_id", "kind", "title", "description", "due_at", "due_has_time", "needs_confirmation", "note",
                                       "priority", "priority_score", "priority_reasons", "status", "excerpt", "reminder_offsets", "created_at", "completed_at")}


class TaskIn(BaseModel):
    title: str | None = Field(None, min_length=1, max_length=300)
    description: str | None = Field(None, max_length=4000)
    due_date: str | None = Field(None, pattern=r"^(\d{4}-\d{2}-\d{2})?$")
    due_time: str | None = Field(None, pattern=r"^(\d{2}:\d{2})?$")
    priority: Literal["critical", "high", "normal", "info", "auto"] | None = None
    status: Literal["pending", "in_progress", "completed", "dismissed"] | None = None
    reminder_offsets: list[Annotated[int, Field(ge=0, le=43200)]] | None = Field(None, max_length=8)
    use_default_reminders: bool | None = None


def _apply(db: Session, user: User, task: ActionItem, body: TaskIn) -> None:
    zone = ZoneInfo(user.timezone)
    if body.title is not None:
        task.title = body.title.strip() or task.title
    if body.description is not None:
        task.description = body.description.strip()
    if body.due_date is not None:
        if body.due_date:
            try:
                clock = time.fromisoformat(body.due_time) if body.due_time else time(23, 59)
                due = datetime.combine(datetime.strptime(body.due_date, "%Y-%m-%d").date(), clock, tzinfo=zone)
            except ValueError as exc:
                raise HTTPException(422, "Enter a real date and time.") from exc
            if due != task.due_at:
                task.overdue_notified = due < utcnow()
            task.due_at, task.due_has_time = due, bool(body.due_time)
        else:
            task.due_at, task.due_has_time = None, False
        task.needs_confirmation, task.note = False, None  # the user has now decided
        if task.info_id:
            fact = db.get(ExtractedInfo, task.info_id)
            if fact and task.due_at:
                fact.when_at, fact.has_time, fact.needs_confirmation, fact.method, fact.note = task.due_at, task.due_has_time, False, "user", "Date confirmed by you."
    if body.priority and body.priority != "auto":
        if body.priority != task.priority or task.priority_manual:
            task.priority, task.priority_manual, task.priority_reasons = body.priority, True, ["You set this priority"]
    elif body.priority == "auto":
        task.priority_manual = False
    if body.status:
        if body.status == "completed" and task.status != "completed":
            task.completed_at = utcnow()
        elif body.status != "completed":
            task.completed_at = None
        task.status = body.status
    if body.use_default_reminders:
        task.reminder_offsets = None
    elif body.reminder_offsets is not None:
        task.reminder_offsets = sorted(set(body.reminder_offsets), reverse=True)
    db.flush()
    now = utcnow().astimezone(zone)
    pipeline.rescore_task(task, task.source.text if task.source and task.source.kind != "whatsapp" else task.excerpt, now)
    reminders.sync(db, user, task)
    if task.source:
        pipeline.rescore_source(db, task.source, now)


@router.get("/tasks")
def list_tasks(user: Me, db: DB, status: str = "", priority: str = ""):
    query = select(ActionItem).where(ActionItem.user_id == user.id)
    if status:
        query = query.where(ActionItem.status == status)
    if priority:
        query = query.where(ActionItem.priority == priority)
    return [task_json(t) for t in db.scalars(query.order_by(ActionItem.due_at.is_(None), ActionItem.due_at).limit(500))]


@router.post("/tasks", status_code=201)
def create_task(body: TaskIn, user: Me, db: DB):
    if not body.title or not body.title.strip():
        raise HTTPException(422, "Give the task a title.")
    task = ActionItem(user_id=user.id, title=body.title.strip(), priority_factors={})
    db.add(task)
    db.flush()
    _apply(db, user, task, body)
    db.commit()
    return task_json(task)


@router.patch("/tasks/{task_id}")
def patch_task(task_id: str, body: TaskIn, user: Me, db: DB):
    task = owned(db, ActionItem, task_id, user)
    _apply(db, user, task, body)
    db.commit()
    return task_json(task)


@router.post("/tasks/{task_id}/confirm-date")
def confirm_date(task_id: str, user: Me, db: DB):
    """Accept the suggested date as it stands. Reminders are scheduled from here on."""
    task = owned(db, ActionItem, task_id, user)
    if not task.due_at:
        raise HTTPException(422, "This task has no date.")
    local = task.due_at.astimezone(ZoneInfo(user.timezone))
    _apply(db, user, task, TaskIn(due_date=local.date().isoformat(), due_time=local.strftime("%H:%M") if task.due_has_time else ""))
    db.commit()
    return task_json(task)


@router.delete("/tasks/{task_id}")
def delete_task(task_id: str, user: Me, db: DB):
    task = owned(db, ActionItem, task_id, user)
    source = task.source
    db.delete(task)
    if source:
        pipeline.rescore_source(db, source, utcnow().astimezone(ZoneInfo(user.timezone)))
    db.commit()
    return {"ok": True}


# --- reminders and notifications ------------------------------------------------------------------
class ReminderIn(BaseModel):
    task_id: str
    date: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    time: str = Field(pattern=r"^\d{2}:\d{2}$")


@router.post("/reminders", status_code=201)
def add_reminder(body: ReminderIn, user: Me, db: DB):
    task = owned(db, ActionItem, body.task_id, user)
    try:
        when = datetime.fromisoformat(f"{body.date}T{body.time}").replace(tzinfo=ZoneInfo(user.timezone))
    except ValueError as exc:
        raise HTTPException(422, "Enter a real date and time.") from exc
    if when <= utcnow():
        raise HTTPException(422, "Choose a time in the future.")
    if task.status not in reminders.OPEN:
        raise HTTPException(422, "This task is closed. Reopen it to add a reminder.")
    row = Reminder(user_id=user.id, task_id=task.id, kind="custom", remind_at=when)
    db.add(row)
    db.commit()
    return {"id": row.id, "remind_at": row.remind_at}


@router.delete("/reminders/{reminder_id}")
def cancel_reminder(reminder_id: str, user: Me, db: DB):
    row = owned(db, Reminder, reminder_id, user)
    if row.state == "scheduled":
        row.state = "cancelled"
        db.commit()
    return {"ok": True}


@router.get("/notifications")
def list_notifications(user: Me, db: DB, unread: bool = False):
    query = select(Notification).where(Notification.user_id == user.id)
    if unread:
        query = query.where(Notification.channel == "in_app", Notification.read_at.is_(None))
    fields = ("id", "kind", "channel", "title", "body", "status", "error", "attempts", "created_at", "confirmed_at", "read_at")
    return [{k: getattr(n, k) for k in fields} for n in db.scalars(query.order_by(Notification.created_at.desc()).limit(100))]


@router.post("/notifications/read")
def read_notifications(user: Me, db: DB):
    db.execute(update(Notification).where(Notification.user_id == user.id, Notification.read_at.is_(None)).values(read_at=utcnow()))
    db.commit()
    return {"ok": True}


@router.post("/notifications/test-email")
def test_email(user: Me, db: DB):
    limiter.check(f"test-email:{user.id}", 5, 3600)
    if not notify.channel_ready(user, "email"):
        raise HTTPException(409, "Verify an email address first.")
    row = notify.create(db, user, "test", "DocuSense test message", "Email notifications are working.", channels=["email"])[0]
    db.commit()
    notify.flush(db, utcnow())
    db.refresh(row)
    if row.status != "accepted":
        raise HTTPException(502, row.error or "The message wasn't sent.")
    return {"ok": True, "message": "The mail server accepted the test message. Check your inbox."}


# --- questions and digest --------------------------------------------------------------------------
class Question(BaseModel):
    question: str = Field(min_length=3, max_length=500)
    source_id: str | None = None


@router.post("/ask")
def ask(body: Question, user: Me, db: DB):
    limiter.check(f"ask:{user.id}", 60, 600)
    if body.source_id:
        owned(db, Source, body.source_id, user)
    return ask_service.ask(db, user, body.question.strip(), body.source_id or None)


@router.get("/digest")
def get_digest(user: Me, db: DB):
    return digest_service.build(db, user)


# --- settings ----------------------------------------------------------------------------------------
class SettingsIn(BaseModel):
    display_name: str | None = Field(None, max_length=80)
    timezone: str | None = None
    date_order: Literal["DMY", "MDY"] | None = None
    chat_names: str | None = Field(None, max_length=300)
    reminder_offsets: list[Annotated[int, Field(ge=0, le=43200)]] | None = Field(None, max_length=8)
    reminder_channels: list[Literal["in_app", "email", "whatsapp"]] | None = None
    keep_originals: bool | None = None
    allow_llm: bool | None = None
    digest_enabled: bool | None = None
    digest_time: str | None = Field(None, pattern=r"^([01]\d|2[0-3]):[0-5]\d$")
    digest_channel: Literal["in_app", "email", "whatsapp"] | None = None


@router.patch("/settings")
def save_settings(body: SettingsIn, user: Me, db: DB):
    values = body.model_dump(exclude_none=True)
    if "timezone" in values and values["timezone"] not in available_timezones():
        raise HTTPException(422, "Choose a time zone from the list.")
    if "chat_names" in values:
        values["chat_names"] = [n.strip() for n in values["chat_names"].split(",") if n.strip()][:5]
    for channel in {*values.get("reminder_channels", []), values.get("digest_channel", "in_app")} - {"in_app"}:
        if not notify.channel_ready(user, channel):
            raise HTTPException(409, f"Set up {'email' if channel == 'email' else 'WhatsApp'} notifications before choosing them.")
    if "reminder_channels" in values:
        values["reminder_channels"] = sorted({"in_app", *values["reminder_channels"]})
    resync = {"timezone", "reminder_offsets"} & values.keys()
    for key, value in values.items():
        setattr(user, key, value)
    db.flush()
    if resync:
        for task in db.scalars(select(ActionItem).where(ActionItem.user_id == user.id, ActionItem.status.in_(reminders.OPEN))).all():
            reminders.sync(db, user, task)
    if values.get("keep_originals") is False:
        db.execute(update(Document).where(Document.user_id == user.id).values(content=None))
    db.commit()
    return {"ok": True}


class NotifyEmail(BaseModel):
    email: str = Field(max_length=254)


@router.post("/settings/email")
def set_email(body: NotifyEmail, request: Request, user: Me, db: DB):
    """Send a code first: nobody can point reminders at an address they don't control."""
    address = body.email.strip().lower()
    if not EMAIL_RX.match(address):
        raise HTTPException(422, "Enter a valid email address.")
    if not get_settings().email_ready:
        raise HTTPException(409, "Email isn't set up on this server yet.")
    limiter.check(f"verify:{user.id}", 5, 3600)
    limiter.check(f"verify:{client_ip(request)}", 10, 3600)
    limiter.check(f"verify:{address}", 5, 3600)
    code = f"{secrets.randbelow(10**6):06d}"
    try:
        notify.send_email(address, "Your DocuSense code", f"Your confirmation code is {code}. It works for 15 minutes.\n\nIf you didn't ask for this, ignore this email.")
    except notify.DeliveryError as exc:
        raise HTTPException(502, str(exc)) from exc
    user.notify_email, user.notify_email_verified = address, False
    user.verify_code_hash, user.verify_sent_at, user.verify_attempts = keyed_digest(f"{user.id}:{code}"), utcnow(), 0
    db.commit()
    return {"ok": True, "message": f"A code is on its way to {address}."}


class Code(BaseModel):
    code: str = Field(pattern=r"^\s*\d{6}\s*$")


@router.post("/settings/email/confirm")
def confirm_email(body: Code, user: Me, db: DB):
    if not user.verify_code_hash or not user.verify_sent_at or user.verify_sent_at < utcnow() - timedelta(minutes=15) or user.verify_attempts >= 5:
        raise HTTPException(410, "This code has expired. Ask for a new one.")
    user.verify_attempts += 1
    if not secrets.compare_digest(user.verify_code_hash, keyed_digest(f"{user.id}:{body.code.strip()}")):
        db.commit()
        raise HTTPException(422, "That code isn't right.")
    user.notify_email_verified, user.verify_code_hash = True, None
    user.reminder_channels = sorted({*user.reminder_channels, "email"})
    db.commit()
    return {"ok": True, "message": "Email notifications are on."}


@router.delete("/settings/email")
def remove_email(user: Me, db: DB):
    user.notify_email, user.notify_email_verified, user.verify_code_hash = None, False, None
    user.reminder_channels = [c for c in user.reminder_channels if c != "email"]
    user.digest_channel = "in_app" if user.digest_channel == "email" else user.digest_channel
    db.commit()
    return {"ok": True}


class PasswordChange(BaseModel):
    current: str = Field(max_length=200)
    new: str = Field(min_length=10, max_length=200)


@router.post("/settings/password")
def change_password(body: PasswordChange, request: Request, user: Me, db: DB):
    limiter.check(f"password:{user.id}", 8, 900)
    if user.is_guest or not verify_password(user.password_hash, body.current):
        raise HTTPException(403, "Your current password isn't right.")
    user.password_hash = hash_password(body.new)
    db.execute(delete(LoginSession).where(LoginSession.user_id == user.id, LoginSession.token_hash != digest(request.cookies.get(COOKIE, ""))))
    db.commit()
    return {"ok": True, "message": "Password changed. Other devices have been signed out."}


@router.get("/export")
def export_data(user: Me, db: DB):
    """Everything stored about the user, except file bytes, vectors and credentials."""
    def rows(model, skip=()):
        columns = [c.key for c in model.__table__.columns if c.key not in {"content", "credentials", "embedding", *skip}]
        return [{c: getattr(r, c) for c in columns} for r in db.scalars(select(model).where(model.user_id == user.id))]

    profile = {c.key: getattr(user, c.key) for c in User.__table__.columns if c.key not in ("password_hash", "verify_code_hash", "calendar_token")}
    data = {"profile": profile, **{m.__tablename__: rows(m) for m in (Source, Document, Conversation, Message, ExtractedInfo, ActionItem, Reminder, Notification, Digest, IntegrationConnection)}}
    return Response(json.dumps(data, default=str, ensure_ascii=False, indent=1), media_type="application/json",
                    headers={"Content-Disposition": "attachment; filename=docusense-export.json"})


@router.delete("/data")
def delete_content(user: Me, db: DB):
    """Delete everything imported and derived, keep the account and its settings."""
    for model in (Source, ActionItem, Notification, Digest):
        db.execute(delete(model).where(model.user_id == user.id))
    db.commit()
    return {"ok": True, "message": "All imported content has been deleted."}


@router.delete("/account")
def delete_account(user: Me, db: DB):
    gmail.disconnect(db, user)
    db.delete(user)
    db.commit()
    response = JSONResponse({"ok": True})
    response.delete_cookie(COOKIE)
    return response


# --- integrations ------------------------------------------------------------------------------------
class GmailSync(BaseModel):
    query: str = Field("in:inbox newer_than:7d", max_length=200)
    limit: int = Field(10, ge=1, le=25)


@router.post("/integrations/gmail/sync")
def gmail_sync(body: GmailSync, user: Me, db: DB):
    limiter.check(f"gmail:{user.id}", 20, 3600)
    try:
        result = gmail.sync(db, user, body.query, body.limit)
    except gmail.GmailError as exc:
        raise HTTPException(502, str(exc)) from exc
    return {**result, "message": f"Imported {result['imported']} email(s). {result['skipped']} were already here or too large."}


@router.delete("/integrations/gmail")
def gmail_disconnect(user: Me, db: DB, delete_imported: bool = False):
    revoked = gmail.disconnect(db, user)
    if delete_imported:
        db.execute(delete(Source).where(Source.user_id == user.id, Source.origin == "gmail"))
        db.commit()
    note = "" if revoked else " Google didn't confirm the removal, so also check myaccount.google.com/permissions."
    return {"ok": True, "message": "Gmail disconnected." + note}


@router.post("/integrations/calendar")
def calendar_on(user: Me, db: DB):
    user.calendar_token = secrets.token_urlsafe(32)
    db.commit()
    return {"ok": True, "url": f"{get_settings().base_url.rstrip('/')}/calendar/{user.calendar_token}.ics"}


@router.delete("/integrations/calendar")
def calendar_off(user: Me, db: DB):
    user.calendar_token = None
    db.commit()
    return {"ok": True, "message": "The calendar link no longer works."}


@router.get("/tasks/{task_id}/calendar.ics")
def task_calendar(task_id: str, user: Me, db: DB):
    task = owned(db, ActionItem, task_id, user)
    if not task.due_at:
        raise HTTPException(422, "This task has no date.")
    return Response(calendar.render([task], user), media_type="text/calendar", headers={"Content-Disposition": "attachment; filename=docusense.ics"})


class WhatsAppOptIn(BaseModel):
    number: str = Field(pattern=r"^\+[1-9]\d{7,14}$")
    consent: Literal[True]


@router.post("/integrations/whatsapp")
def whatsapp_opt_in(body: WhatsAppOptIn, user: Me, db: DB):
    if not get_settings().whatsapp_ready:
        raise HTTPException(409, "WhatsApp Business isn't set up on this server.")
    if user.is_guest:
        raise HTTPException(403, "Create an account to use WhatsApp notifications.")
    user.whatsapp_number, user.whatsapp_opt_in_at = body.number, utcnow()
    user.reminder_channels = sorted({*user.reminder_channels, "whatsapp"})
    db.commit()
    return {"ok": True, "message": "WhatsApp notifications are on for this number."}


@router.delete("/integrations/whatsapp")
def whatsapp_opt_out(user: Me, db: DB):
    user.whatsapp_number = user.whatsapp_opt_in_at = None
    user.reminder_channels = [c for c in user.reminder_channels if c != "whatsapp"]
    user.digest_channel = "in_app" if user.digest_channel == "whatsapp" else user.digest_channel
    db.commit()
    return {"ok": True}


@router.post("/jobs/tick")
def jobs_tick(authorization: Annotated[str, Header()] = ""):
    """Lets an external scheduler run a pass on hosts that sleep."""
    token = get_settings().jobs_token
    if len(token) < 20 or not secrets.compare_digest(authorization.encode(), f"Bearer {token}".encode()):
        raise HTTPException(403, "Not allowed.")
    from ..jobs import tick

    return tick()


__all__ = ["router", "PRIORITIES", "TASK_STATUSES"]
