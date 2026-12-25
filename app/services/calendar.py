"""iCalendar output: a private feed that Google Calendar, Outlook or Apple Calendar can subscribe to."""
from datetime import UTC, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..db import utcnow
from ..models import ActionItem, User


def _escape(text: str) -> str:
    return text.replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace("\r", "").replace("\n", "\\n")


def _fold(line: str) -> str:
    """RFC 5545: lines are at most 75 bytes."""
    out, current = [], b""
    for ch in line:
        piece = ch.encode()
        if len(current) + len(piece) > 73:
            out.append(current.decode())
            current = b" "
        current += piece
    return "\r\n".join([*out, current.decode()])


def render(tasks: list[ActionItem], user: User) -> str:
    zone = ZoneInfo(user.timezone)
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//DocuSense AI//EN", "CALSCALE:GREGORIAN", "X-WR-CALNAME:DocuSense"]
    for t in tasks:
        lines += ["BEGIN:VEVENT", f"UID:{t.id}@docusense", f"DTSTAMP:{utcnow():%Y%m%dT%H%M%SZ}"]
        if t.due_has_time:
            start = t.due_at.astimezone(UTC)
            length = timedelta(hours=1) if t.kind == "event" else timedelta(minutes=15)
            lines += [f"DTSTART:{start:%Y%m%dT%H%M%SZ}", f"DTEND:{start + length:%Y%m%dT%H%M%SZ}"]
        else:
            day = t.due_at.astimezone(zone).date()
            lines += [f"DTSTART;VALUE=DATE:{day:%Y%m%d}", f"DTEND;VALUE=DATE:{day + timedelta(1):%Y%m%d}"]
        title = t.title if t.kind == "event" else f"Due: {t.title}"
        lines += [f"SUMMARY:{_escape(title)}", f"DESCRIPTION:{_escape(t.description or t.excerpt)}", "END:VEVENT"]
    return "\r\n".join(_fold(line) for line in [*lines, "END:VCALENDAR"]) + "\r\n"


def feed(db: Session, user: User) -> str:
    """Open, dated tasks. Dates that still need confirmation are left out."""
    return render(list(db.scalars(select(ActionItem).where(
        ActionItem.user_id == user.id, ActionItem.status.in_(["pending", "in_progress"]), ActionItem.due_at.is_not(None),
        ActionItem.needs_confirmation.is_(False)).order_by(ActionItem.due_at).limit(500))), user)
