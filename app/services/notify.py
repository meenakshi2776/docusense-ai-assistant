"""Notification creation and delivery. A message is only marked sent when the provider confirms it."""
import logging
import smtplib
import ssl
from datetime import datetime, timedelta
from email.message import EmailMessage
from email.utils import formataddr, make_msgid

import httpx
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from ..config import get_settings
from ..db import utcnow
from ..models import Notification, User

log = logging.getLogger("docusense.notify")
RETRY_MINUTES = [5, 30]  # after the first and second failed attempts; then it is final


class DeliveryError(Exception):
    """`permanent` means trying again will not help."""

    def __init__(self, message: str, permanent: bool = False) -> None:
        super().__init__(message)
        self.permanent = permanent


def channel_ready(user: User, channel: str) -> bool:
    cfg = get_settings()
    if channel == "email":
        return cfg.email_ready and user.notify_email_verified and bool(user.notify_email)
    if channel == "whatsapp":
        return cfg.whatsapp_ready and bool(user.whatsapp_number and user.whatsapp_opt_in_at)
    return True


def create(db: Session, user: User, kind: str, title: str, body: str, *, task=None, reminder=None, channels=None) -> list[Notification]:
    now, rows = utcnow(), []
    for channel in dict.fromkeys(channels or ["in_app", *user.reminder_channels]):
        if not channel_ready(user, channel):
            continue
        stored = channel == "in_app"  # storing it is delivering it: the app shows this table
        rows.append(Notification(
            user_id=user.id, kind=kind, channel=channel, title=title[:300], body=body[:4000], task_id=task and task.id,
            reminder_id=reminder and reminder.id, status="delivered" if stored else "queued", confirmed_at=now if stored else None,
            next_attempt_at=None if stored else now))
    db.add_all(rows)
    db.flush()
    return rows


def flush(db: Session, now: datetime) -> tuple[int, int]:
    """Send queued email and WhatsApp messages."""
    # A crash between sending and recording leaves the outcome unknown; say so instead of risking a duplicate.
    db.execute(update(Notification).where(Notification.status == "sending", Notification.next_attempt_at < now - timedelta(minutes=15)).values(
        status="failed", error="The server stopped while sending, so it isn't known whether this arrived."))
    db.commit()
    sent = failed = 0
    waiting = select(Notification).where(Notification.status == "queued", Notification.next_attempt_at <= now).order_by(Notification.created_at).limit(100)
    for row in db.scalars(waiting).all():
        claimed = db.execute(update(Notification).where(Notification.id == row.id, Notification.status == "queued").values(
            status="sending", attempts=Notification.attempts + 1, next_attempt_at=now))
        db.commit()
        if not claimed.rowcount:
            continue
        db.refresh(row)
        user = db.get(User, row.user_id)
        try:
            if not channel_ready(user, row.channel):
                raise DeliveryError("This channel was disconnected before the message was sent.", permanent=True)
            if row.channel == "email":
                ref = send_email(user.notify_email, row.title, email_body(row))
            else:
                ref = send_whatsapp(user.whatsapp_number, row.title)
            row.status, row.provider_ref, row.confirmed_at, row.error = "accepted", ref[:300], utcnow(), None
            sent += 1
        except DeliveryError as exc:
            row.error = str(exc)[:500]
            if exc.permanent or row.attempts > len(RETRY_MINUTES):
                row.status = "failed"
                failed += 1
            else:
                row.status, row.next_attempt_at = "queued", now + timedelta(minutes=RETRY_MINUTES[row.attempts - 1])
        db.commit()
    return sent, failed


def email_body(row: Notification) -> str:
    return f"{row.title}\n\n{row.body}\n\nOpen DocuSense: {get_settings().base_url}\n\nYou get this because email notifications are on in your DocuSense settings."


def send_email(to: str, subject: str, body: str, transport: httpx.BaseTransport | None = None) -> str:
    """Send one plain-text email and return the provider's reference. Raises DeliveryError unless it was accepted."""
    cfg = get_settings()
    subject = " ".join(subject.split())
    if not cfg.email_ready:
        raise DeliveryError("Email isn't set up on this server.", permanent=True)
    if cfg.email_provider == "brevo":
        payload = {"sender": {"email": cfg.email_from, "name": cfg.email_from_name}, "to": [{"email": to}], "subject": subject, "textContent": body}
        try:
            with httpx.Client(timeout=20, transport=transport) as client:
                r = client.post("https://api.brevo.com/v3/smtp/email", json=payload, headers={"api-key": cfg.brevo_api_key})
        except httpx.HTTPError as exc:
            raise DeliveryError(f"Couldn't reach the email provider ({type(exc).__name__}).") from exc
        if r.status_code not in (200, 201, 202) or "messageId" not in r.text:
            raise DeliveryError(f"The email provider refused the message (HTTP {r.status_code}).", permanent=r.status_code in (400, 401, 403))
        return r.json()["messageId"]
    msg = EmailMessage()
    msg["Subject"], msg["To"] = subject, to
    msg["From"] = formataddr((cfg.email_from_name, cfg.email_from))
    msg["Message-ID"] = make_msgid(domain=cfg.email_from.rsplit("@", 1)[-1])
    msg.set_content(body)
    context = ssl.create_default_context()
    try:
        server = smtplib.SMTP_SSL(cfg.smtp_host, cfg.smtp_port, timeout=20, context=context) if cfg.smtp_tls == "ssl" else smtplib.SMTP(cfg.smtp_host, cfg.smtp_port, timeout=20)
        with server:
            if cfg.smtp_tls == "starttls":
                server.starttls(context=context)
            if cfg.smtp_username:
                server.login(cfg.smtp_username, cfg.smtp_password)
            server.send_message(msg)  # raises unless the server accepted the only recipient
    except smtplib.SMTPAuthenticationError as exc:
        raise DeliveryError("The mail server rejected the login.", permanent=True) from exc
    except smtplib.SMTPRecipientsRefused as exc:
        code = next(iter(exc.recipients.values()))[0]
        raise DeliveryError(f"The mail server refused this address (code {code}).", permanent=code >= 500) from exc
    except (smtplib.SMTPException, OSError) as exc:
        raise DeliveryError(f"Couldn't hand the message to the mail server ({type(exc).__name__}).") from exc
    return msg["Message-ID"]


def send_whatsapp(to: str, text: str, transport: httpx.BaseTransport | None = None) -> str:
    """Send an approved template through the official WhatsApp Business Platform (Cloud API)."""
    cfg = get_settings()
    if not cfg.whatsapp_ready:
        raise DeliveryError("WhatsApp Business isn't set up on this server.", permanent=True)
    payload = {
        "messaging_product": "whatsapp", "to": to.lstrip("+"), "type": "template",
        "template": {"name": cfg.whatsapp_template, "language": {"code": cfg.whatsapp_template_language},
                     "components": [{"type": "body", "parameters": [{"type": "text", "text": " ".join(text.split())[:900]}]}]},
    }
    try:
        with httpx.Client(timeout=20, transport=transport) as client:
            r = client.post(f"https://graph.facebook.com/{cfg.whatsapp_api_version}/{cfg.whatsapp_phone_number_id}/messages",
                            json=payload, headers={"Authorization": f"Bearer {cfg.whatsapp_token}"})
        body = r.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise DeliveryError(f"Couldn't reach WhatsApp ({type(exc).__name__}).") from exc
    if r.status_code != 200 or not body.get("messages"):
        code = (body.get("error") or {}).get("code", r.status_code)
        raise DeliveryError(f"WhatsApp refused the message (code {code}).", permanent=400 <= r.status_code < 500 and r.status_code != 429)
    return body["messages"][0]["id"]


def apply_whatsapp_status(db: Session, payload: dict) -> int:
    """Webhook: only here does a WhatsApp message move from accepted to delivered."""
    changed = 0
    for entry in payload.get("entry", []):
        for change in entry.get("changes", []):
            for status in (change.get("value") or {}).get("statuses", []):
                row = db.scalar(select(Notification).where(Notification.provider_ref == status.get("id"), Notification.channel == "whatsapp"))
                if not row:
                    continue
                if status.get("status") in ("delivered", "read"):
                    row.status, row.confirmed_at = "delivered", utcnow()
                elif status.get("status") == "failed":
                    errors = status.get("errors") or [{}]
                    row.status, row.error = "failed", f"WhatsApp reported a failure (code {errors[0].get('code', 'unknown')})."
                changed += 1
    db.commit()
    return changed
