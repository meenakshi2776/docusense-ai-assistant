"""Reminder scheduling and the periodic job that fires reminders, overdue alerts and digests."""
import logging
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import delete, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..db import utcnow
from ..models import ActionItem, Digest, LoginSession, Notification, PasswordReset, Reminder, User
from . import notify

log = logging.getLogger("docusense.reminders")
OPEN = ("pending", "in_progress")


def describe_due(task: ActionItem, zone: ZoneInfo, now: datetime | None = None) -> str:
    if not task.due_at:
        return "no date"
    due, today = task.due_at.astimezone(zone), (now or utcnow()).astimezone(zone).date()
    days = (due.date() - today).days
    day = {0: "today", 1: "tomorrow", -1: "yesterday"}.get(days, f"{due:%a} {due.day} {due:%b}" + (f" {due.year}" if due.year != today.year else ""))
    return day + (f" at {due.strftime('%I:%M %p').lstrip('0')}" if task.due_has_time else "")


def anchor(task: ActionItem, zone: ZoneInfo) -> datetime:
    """Reminders count back from the exact time, or from 9 AM when only a day is known."""
    if task.due_has_time:
        return task.due_at
    return datetime.combine(task.due_at.astimezone(zone).date(), time(9), tzinfo=zone)


def sync(db: Session, user: User, task: ActionItem) -> None:
    """Rebuild the automatic reminders after a task is created or edited. Custom ones are kept."""
    db.flush()
    keep_custom = task.status in OPEN
    scheduled = [Reminder.task_id == task.id, Reminder.state == "scheduled"]
    if not keep_custom:
        db.execute(update(Reminder).where(*scheduled).values(state="cancelled"))
        return
    db.execute(delete(Reminder).where(*scheduled, Reminder.kind != "custom"))
    now = utcnow()
    # An unconfirmed date is a guess, and a reminder built on a guess is worse than none.
    if not task.due_at or task.needs_confirmation or task.due_at <= now:
        return
    offsets = user.reminder_offsets if task.reminder_offsets is None else task.reminder_offsets
    base, kind = anchor(task, ZoneInfo(user.timezone)), "event" if task.kind == "event" else "deadline"
    times = {minutes: base - timedelta(minutes=minutes) for minutes in sorted(set(offsets), reverse=True)}
    future = {m: t for m, t in times.items() if t > now}
    already = db.scalar(select(Reminder.id).where(Reminder.task_id == task.id, Reminder.state == "fired").limit(1))
    if times and not future and not already:  # imported late: remind right away rather than never
        future = {min(times): now}
    for minutes, when in future.items():
        db.add(Reminder(user_id=user.id, task_id=task.id, kind=kind, remind_at=when, minutes_before=minutes))
    db.flush()


def run_due(db: Session, now: datetime | None = None) -> dict:
    """One scheduler pass. Every step claims its row first, so two workers cannot send the same thing twice."""
    now = now or utcnow()
    done = {"reminders": 0, "overdue": 0, "digests": 0, "sent": 0, "failed": 0, "cleaned": 0}
    for reminder in db.scalars(select(Reminder).where(Reminder.state == "scheduled", Reminder.remind_at <= now).order_by(Reminder.remind_at).limit(500)).all():
        task = reminder.task
        live = task.status in OPEN and (reminder.kind == "custom" or (task.due_at and task.due_at > now))
        claimed = db.execute(update(Reminder).where(Reminder.id == reminder.id, Reminder.state == "scheduled").values(
            state="fired" if live else "cancelled", fired_at=now if live else None))
        if claimed.rowcount and live:
            user = db.get(User, reminder.user_id)
            when = describe_due(task, ZoneInfo(user.timezone), now)
            verb = "is" if task.kind == "event" else "due"
            title = f"{task.title}: {verb} {when}" if task.due_at else task.title
            notify.create(db, user, "reminder", title, task.description or task.excerpt, task=task, reminder=reminder)
            done["reminders"] += 1
        db.commit()

    late = select(ActionItem).where(ActionItem.status.in_(OPEN), ActionItem.kind != "event", ActionItem.due_at < now,
                                    ActionItem.overdue_notified.is_(False), ActionItem.needs_confirmation.is_(False)).limit(500)
    for task in db.scalars(late).all():
        claimed = db.execute(update(ActionItem).where(ActionItem.id == task.id, ActionItem.overdue_notified.is_(False)).values(overdue_notified=True))
        if claimed.rowcount and task.due_at > now - timedelta(days=14):
            user = db.get(User, task.user_id)
            notify.create(db, user, "overdue", f"Overdue: {task.title}", f"This was due {describe_due(task, ZoneInfo(user.timezone), now)}.", task=task)
            done["overdue"] += 1
        db.commit()

    from . import digest

    for user in db.scalars(select(User).where(User.digest_enabled.is_(True))).all():
        zone = ZoneInfo(user.timezone)
        local = now.astimezone(zone)
        hour, minute = map(int, user.digest_time.split(":"))
        due = local.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if local < due or user.created_at > due or (user.expires_at and user.expires_at < now):
            continue
        date = local.date().isoformat()
        if db.scalar(select(Digest.id).where(Digest.user_id == user.id, Digest.local_date == date)):
            continue
        content = digest.build(db, user, now)
        try:
            db.add(Digest(user_id=user.id, local_date=date, content=content))
            db.flush()
        except IntegrityError:
            db.rollback()
            continue
        channels = ["in_app"] + ([user.digest_channel] if user.digest_channel != "in_app" else [])
        notify.create(db, user, "digest", digest.headline(content), digest.as_text(content), channels=channels)
        db.commit()
        done["digests"] += 1

    sent, failed = notify.flush(db, now)
    done["sent"], done["failed"] = sent, failed
    done["cleaned"] = db.execute(delete(User).where(User.is_guest.is_(True), User.expires_at < now)).rowcount
    db.execute(delete(LoginSession).where(LoginSession.expires_at < now))
    db.execute(delete(PasswordReset).where(PasswordReset.expires_at < now))
    db.execute(delete(Notification).where(Notification.created_at < now - timedelta(days=180)))
    db.commit()
    return done
