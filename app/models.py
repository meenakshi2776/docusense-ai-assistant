"""Database schema. Every row that holds user content carries user_id and is deleted with its owner."""
import uuid
from datetime import datetime

from sqlalchemy import (
    JSON,
    Boolean,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, deferred, mapped_column, relationship

from .crypto import EncryptedBytes, EncryptedJSON, EncryptedText
from .db import Base, UTCDateTime, utcnow

PRIORITIES = ["critical", "high", "normal", "info"]
TASK_STATUSES = ["pending", "in_progress", "completed", "dismissed"]


def new_id() -> str:
    return uuid.uuid4().hex


def pk():
    return mapped_column(String(32), primary_key=True, default=new_id)


def owner():
    return mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)


def source_fk(nullable=False):
    return mapped_column(ForeignKey("sources.id", ondelete="CASCADE"), index=True, nullable=nullable)


class User(Base):
    __tablename__ = "users"
    id: Mapped[str] = pk()
    email: Mapped[str | None] = mapped_column(String(254), unique=True)
    password_hash: Mapped[str | None] = mapped_column(String(255))
    display_name: Mapped[str] = mapped_column(String(80), default="")
    is_guest: Mapped[bool] = mapped_column(Boolean, default=False)
    expires_at: Mapped[datetime | None] = mapped_column(UTCDateTime, index=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    # Preferences
    timezone: Mapped[str] = mapped_column(String(64), default="Asia/Kolkata")
    date_order: Mapped[str] = mapped_column(String(3), default="DMY")
    chat_names: Mapped[list] = mapped_column(JSON, default=list)
    reminder_offsets: Mapped[list] = mapped_column(JSON, default=lambda: [1440, 120])
    keep_originals: Mapped[bool] = mapped_column(Boolean, default=True)
    allow_llm: Mapped[bool] = mapped_column(Boolean, default=False)
    # Channels
    notify_email: Mapped[str | None] = mapped_column(String(254))
    notify_email_verified: Mapped[bool] = mapped_column(Boolean, default=False)
    verify_code_hash: Mapped[str | None] = mapped_column(String(64))
    verify_sent_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    verify_attempts: Mapped[int] = mapped_column(Integer, default=0)
    reminder_channels: Mapped[list] = mapped_column(JSON, default=lambda: ["in_app"])
    whatsapp_number: Mapped[str | None] = mapped_column(String(20))
    whatsapp_opt_in_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    # Digest
    digest_enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    digest_time: Mapped[str] = mapped_column(String(5), default="08:00")
    digest_channel: Mapped[str] = mapped_column(String(10), default="in_app")
    calendar_token: Mapped[str | None] = mapped_column(String(64), unique=True)


class LoginSession(Base):
    __tablename__ = "login_sessions"
    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = owner()
    csrf_token: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    expires_at: Mapped[datetime] = mapped_column(UTCDateTime)
    user: Mapped[User] = relationship()


class PasswordReset(Base):
    """One-time reset link. Only a hash of the token is stored."""
    __tablename__ = "password_resets"
    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = owner()
    expires_at: Mapped[datetime] = mapped_column(UTCDateTime)


class Source(Base):
    """One entry in the unified inbox: a document, a chat export, an email or pasted text."""
    __tablename__ = "sources"
    __table_args__ = (UniqueConstraint("user_id", "sha256"),)
    id: Mapped[str] = pk()
    user_id: Mapped[str] = owner()
    kind: Mapped[str] = mapped_column(String(12))  # document | whatsapp | email | text
    origin: Mapped[str] = mapped_column(String(12), default="upload")  # upload | paste | gmail
    title: Mapped[str] = mapped_column(EncryptedText("sources.title"))
    sender: Mapped[str | None] = mapped_column(EncryptedText("sources.sender"))
    received_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    imported_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, index=True)
    sha256: Mapped[str] = mapped_column(String(64))
    text_sha256: Mapped[str | None] = mapped_column(String(64), index=True)
    text: Mapped[str] = deferred(mapped_column(EncryptedText("sources.text"), default=""))
    category: Mapped[str | None] = mapped_column(String(20))
    category_confidence: Mapped[float | None] = mapped_column(Float)
    summary: Mapped[str] = mapped_column(EncryptedText("sources.summary"), default="")
    keywords: Mapped[list] = mapped_column(EncryptedJSON("sources.keywords"), default=list)
    priority: Mapped[str] = mapped_column(String(10), default="info")
    priority_score: Mapped[int] = mapped_column(Integer, default=0)
    priority_reasons: Mapped[list] = mapped_column(EncryptedJSON("sources.priority_reasons"), default=list)
    priority_manual: Mapped[bool] = mapped_column(Boolean, default=False)
    status: Mapped[str] = mapped_column(String(12), default="queued")  # queued | processing | ready | failed
    error: Mapped[str | None] = mapped_column(String(500))
    notes: Mapped[list] = mapped_column(EncryptedJSON("sources.notes"), default=list)
    is_read: Mapped[bool] = mapped_column(Boolean, default=False)
    similar_to: Mapped[str | None] = mapped_column(String(32))

    document: Mapped["Document"] = relationship(back_populates="source", uselist=False, passive_deletes=True)
    conversation: Mapped["Conversation"] = relationship(uselist=False, passive_deletes=True)
    facts: Mapped[list["ExtractedInfo"]] = relationship(back_populates="source", passive_deletes=True)
    tasks: Mapped[list["ActionItem"]] = relationship(back_populates="source", passive_deletes=True)


class Document(Base):
    __tablename__ = "documents"
    id: Mapped[str] = pk()
    user_id: Mapped[str] = owner()
    source_id: Mapped[str] = mapped_column(ForeignKey("sources.id", ondelete="CASCADE"), unique=True)
    filename: Mapped[str] = mapped_column(EncryptedText("documents.filename"))
    media_type: Mapped[str] = mapped_column(String(100))
    size_bytes: Mapped[int] = mapped_column(Integer)
    page_count: Mapped[int | None] = mapped_column(Integer)
    ocr_pages: Mapped[int] = mapped_column(Integer, default=0)
    content: Mapped[bytes | None] = deferred(mapped_column(EncryptedBytes("documents.content")))
    source: Mapped[Source] = relationship(back_populates="document")


class Conversation(Base):
    __tablename__ = "conversations"
    id: Mapped[str] = pk()
    user_id: Mapped[str] = owner()
    source_id: Mapped[str] = mapped_column(ForeignKey("sources.id", ondelete="CASCADE"), unique=True)
    participants: Mapped[list] = mapped_column(EncryptedJSON("conversations.participants"), default=list)
    message_count: Mapped[int] = mapped_column(Integer, default=0)
    first_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    last_at: Mapped[datetime | None] = mapped_column(UTCDateTime)


class Message(Base):
    """A single chat message or email."""
    __tablename__ = "messages"
    id: Mapped[str] = pk()
    user_id: Mapped[str] = owner()
    source_id: Mapped[str] = source_fk()
    conversation_id: Mapped[str | None] = mapped_column(ForeignKey("conversations.id", ondelete="CASCADE"), index=True)
    position: Mapped[int] = mapped_column(Integer, default=0)
    sender: Mapped[str | None] = mapped_column(EncryptedText("messages.sender"))
    recipients: Mapped[str | None] = mapped_column(EncryptedText("messages.recipients"))
    subject: Mapped[str | None] = mapped_column(EncryptedText("messages.subject"))
    sent_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    body: Mapped[str] = mapped_column(EncryptedText("messages.body"))
    char_start: Mapped[int] = mapped_column(Integer, default=0)
    external_id: Mapped[str | None] = mapped_column(String(300), index=True)


class ExtractedInfo(Base):
    __tablename__ = "extracted_info"
    __table_args__ = (Index("ix_info_user_kind", "user_id", "kind"),)
    id: Mapped[str] = pk()
    user_id: Mapped[str] = owner()
    source_id: Mapped[str] = source_fk()
    kind: Mapped[str] = mapped_column(String(20))
    label: Mapped[str] = mapped_column(EncryptedText("extracted_info.label"), default="")
    value: Mapped[str] = mapped_column(EncryptedText("extracted_info.value"))
    when_at: Mapped[datetime | None] = mapped_column(UTCDateTime, index=True)
    has_time: Mapped[bool] = mapped_column(Boolean, default=False)
    needs_confirmation: Mapped[bool] = mapped_column(Boolean, default=False)
    note: Mapped[str | None] = mapped_column(EncryptedText("extracted_info.note"))
    method: Mapped[str] = mapped_column(String(20), default="rule")  # rule | spacy | user
    excerpt: Mapped[str] = mapped_column(EncryptedText("extracted_info.excerpt"), default="")
    char_start: Mapped[int] = mapped_column(Integer, default=0)
    char_end: Mapped[int] = mapped_column(Integer, default=0)
    page: Mapped[int | None] = mapped_column(Integer)
    sender: Mapped[str | None] = mapped_column(EncryptedText("extracted_info.sender"))
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    source: Mapped[Source] = relationship(back_populates="facts")


class ActionItem(Base):
    __tablename__ = "action_items"
    id: Mapped[str] = pk()
    user_id: Mapped[str] = owner()
    source_id: Mapped[str | None] = source_fk(nullable=True)
    info_id: Mapped[str | None] = mapped_column(ForeignKey("extracted_info.id", ondelete="SET NULL"))
    kind: Mapped[str] = mapped_column(String(12), default="task")  # task | event | payment
    title: Mapped[str] = mapped_column(EncryptedText("action_items.title"))
    description: Mapped[str] = mapped_column(EncryptedText("action_items.description"), default="")
    due_at: Mapped[datetime | None] = mapped_column(UTCDateTime, index=True)
    due_has_time: Mapped[bool] = mapped_column(Boolean, default=False)
    needs_confirmation: Mapped[bool] = mapped_column(Boolean, default=False)
    note: Mapped[str | None] = mapped_column(EncryptedText("action_items.note"))
    priority: Mapped[str] = mapped_column(String(10), default="normal")
    priority_score: Mapped[int] = mapped_column(Integer, default=0)
    priority_reasons: Mapped[list] = mapped_column(EncryptedJSON("action_items.priority_reasons"), default=list)
    priority_factors: Mapped[dict] = mapped_column(JSON, default=dict)
    priority_manual: Mapped[bool] = mapped_column(Boolean, default=False)
    status: Mapped[str] = mapped_column(String(12), default="pending", index=True)
    excerpt: Mapped[str] = mapped_column(EncryptedText("action_items.excerpt"), default="")
    reminder_offsets: Mapped[list | None] = mapped_column(JSON)
    overdue_notified: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    completed_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    source: Mapped[Source | None] = relationship(back_populates="tasks")
    reminders: Mapped[list["Reminder"]] = relationship(back_populates="task", passive_deletes=True)


class Reminder(Base):
    __tablename__ = "reminders"
    __table_args__ = (Index("ix_reminders_due", "state", "remind_at"),)
    id: Mapped[str] = pk()
    user_id: Mapped[str] = owner()
    task_id: Mapped[str] = mapped_column(ForeignKey("action_items.id", ondelete="CASCADE"), index=True)
    kind: Mapped[str] = mapped_column(String(10), default="deadline")  # deadline | event | custom
    remind_at: Mapped[datetime] = mapped_column(UTCDateTime)
    minutes_before: Mapped[int | None] = mapped_column(Integer)
    state: Mapped[str] = mapped_column(String(10), default="scheduled")  # scheduled | fired | cancelled
    fired_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    task: Mapped[ActionItem] = relationship(back_populates="reminders")


class Notification(Base):
    """One delivery attempt chain on one channel. `status` only moves on provider confirmation."""
    __tablename__ = "notifications"
    id: Mapped[str] = pk()
    user_id: Mapped[str] = owner()
    reminder_id: Mapped[str | None] = mapped_column(ForeignKey("reminders.id", ondelete="SET NULL"))
    task_id: Mapped[str | None] = mapped_column(ForeignKey("action_items.id", ondelete="SET NULL"))
    kind: Mapped[str] = mapped_column(String(10))  # reminder | overdue | digest | test
    channel: Mapped[str] = mapped_column(String(10))  # in_app | email | whatsapp
    title: Mapped[str] = mapped_column(EncryptedText("notifications.title"))
    body: Mapped[str] = mapped_column(EncryptedText("notifications.body"), default="")
    status: Mapped[str] = mapped_column(String(10), default="queued")  # queued | sending | accepted | delivered | failed
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    next_attempt_at: Mapped[datetime | None] = mapped_column(UTCDateTime, index=True)
    provider_ref: Mapped[str | None] = mapped_column(String(300), index=True)
    error: Mapped[str | None] = mapped_column(String(500))
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    confirmed_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    read_at: Mapped[datetime | None] = mapped_column(UTCDateTime)


class IntegrationConnection(Base):
    __tablename__ = "integration_connections"
    __table_args__ = (UniqueConstraint("user_id", "provider"),)
    id: Mapped[str] = pk()
    user_id: Mapped[str] = owner()
    provider: Mapped[str] = mapped_column(String(20))
    status: Mapped[str] = mapped_column(String(20), default="connected")  # connected | expired | error
    account: Mapped[str | None] = mapped_column(String(254))
    scopes: Mapped[str] = mapped_column(Text, default="")
    credentials: Mapped[str | None] = deferred(mapped_column(Text))  # Fernet-encrypted JSON
    last_sync_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    last_error: Mapped[str | None] = mapped_column(String(500))
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)


class ProcessingEvent(Base):
    __tablename__ = "processing_history"
    id: Mapped[str] = pk()
    user_id: Mapped[str] = owner()
    source_id: Mapped[str] = source_fk()
    stage: Mapped[str] = mapped_column(String(20))
    status: Mapped[str] = mapped_column(String(10))
    detail: Mapped[str] = mapped_column(String(300), default="")
    duration_ms: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)


class Chunk(Base):
    """Retrieval passage with its embedding (float32 bytes)."""
    __tablename__ = "chunks"
    id: Mapped[str] = pk()
    user_id: Mapped[str] = owner()
    source_id: Mapped[str] = source_fk()
    position: Mapped[int] = mapped_column(Integer)
    text: Mapped[str] = mapped_column(EncryptedText("chunks.text"))
    char_start: Mapped[int] = mapped_column(Integer)
    page: Mapped[int | None] = mapped_column(Integer)
    embedding: Mapped[bytes] = mapped_column(EncryptedBytes("chunks.embedding"))


class Digest(Base):
    __tablename__ = "digests"
    __table_args__ = (UniqueConstraint("user_id", "local_date"),)
    id: Mapped[str] = pk()
    user_id: Mapped[str] = owner()
    local_date: Mapped[str] = mapped_column(String(10))
    content: Mapped[dict] = mapped_column(EncryptedJSON("digests.content"))
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
