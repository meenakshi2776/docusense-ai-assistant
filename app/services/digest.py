"""The daily digest and the queries behind the dashboard."""
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import case, select
from sqlalchemy.orm import Session, joinedload

from ..db import utcnow
from ..models import ActionItem, Source, User
from .reminders import OPEN, describe_due

RANK = case({"critical": 0, "high": 1, "normal": 2, "info": 3}, value=ActionItem.priority)


def open_tasks(db: Session, user: User) -> list[ActionItem]:
    return list(db.scalars(select(ActionItem).options(joinedload(ActionItem.source)).where(
        ActionItem.user_id == user.id, ActionItem.status.in_(OPEN)).order_by(ActionItem.due_at.is_(None), ActionItem.due_at, RANK)))


def buckets(db: Session, user: User, now: datetime | None = None) -> dict[str, list[ActionItem]]:
    """Sort open tasks into the groups used by the dashboard and digest. Each task lands in one group only."""
    now = now or utcnow()
    zone = ZoneInfo(user.timezone)
    today = now.astimezone(zone).date()
    out: dict[str, list[ActionItem]] = {k: [] for k in ("confirm", "overdue", "today", "soon", "events", "later", "undated")}
    for t in open_tasks(db, user):
        day = t.due_at.astimezone(zone).date() if t.due_at else None
        if t.needs_confirmation:
            out["confirm"].append(t)
        elif day is None:
            out["undated"].append(t)
        elif t.kind == "event":
            if t.due_at >= now or (not t.due_has_time and day == today):
                out["today" if day == today else "events" if day <= today + timedelta(14) else "later"].append(t)
        elif t.due_at < now:
            out["overdue"].append(t)
        elif day == today:
            out["today"].append(t)
        elif day <= today + timedelta(7):
            out["soon"].append(t)
        else:
            out["later"].append(t)
    return out


def build(db: Session, user: User, now: datetime | None = None) -> dict:
    now = now or utcnow()
    zone = ZoneInfo(user.timezone)
    groups = buckets(db, user, now)

    def brief(tasks, most=10):
        return [{"id": t.id, "title": t.title, "due": describe_due(t, zone, now) if t.due_at else "", "priority": t.priority, "source": t.source.title if t.source else ""} for t in tasks[:most]]

    remaining = groups["undated"] + groups["later"]
    unread = db.execute(select(Source.id, Source.title).where(Source.user_id == user.id, Source.is_read.is_(False), Source.status == "ready",
                                                              Source.priority.in_(["critical", "high"])).order_by(Source.priority_score.desc()).limit(5)).all()
    return {
        "date": now.astimezone(zone).date().isoformat(),
        "today": brief(groups["today"]), "soon": brief(groups["soon"]), "overdue": brief(groups["overdue"]), "events": brief(groups["events"]),
        "remaining": brief(remaining), "confirm": brief(groups["confirm"]), "unread": [{"id": i, "title": t} for i, t in unread],
        "counts": {**{k: len(v) for k, v in groups.items()}, "remaining": len(remaining)},
    }


SECTIONS = [("overdue", "Overdue"), ("today", "Needs attention today"), ("soon", "Due in the next 7 days"), ("events", "Coming up"),
            ("confirm", "Dates to confirm"), ("remaining", "Still open")]


def headline(content: dict) -> str:
    c = content["counts"]
    parts = [f"{c[k]} {word}" for k, word in (("overdue", "overdue"), ("today", "for today"), ("soon", "due this week"), ("events", "coming up")) if c.get(k)]
    return "Daily digest: " + (", ".join(parts) if parts else "nothing due")


def as_text(content: dict) -> str:
    out = []
    for key, name in SECTIONS:
        if content[key]:
            out.append(name)
            out += [f"- {i['title']}" + (f" ({i['due']})" if i["due"] else "") for i in content[key]]
            extra = content["counts"].get(key, 0) - len(content[key])
            if extra > 0:
                out.append(f"- and {extra} more")
            out.append("")
    return "\n".join(out).strip() or "Nothing is due and nothing is waiting for you."
