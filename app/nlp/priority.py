"""Transparent additive priority score (0-100). Each factor is stored and shown to the user."""
import re
from dataclasses import dataclass, field
from datetime import datetime

THRESHOLDS = [(62, "critical"), (42, "high"), (16, "normal"), (0, "info")]
_URGENT = re.compile(r"\burgent(?:ly)?\b|\basap\b|\bimmediate(?:ly)?\b|\bright away\b|\btop priority\b|\bfinal (?:reminder|notice|call)\b|\blast chance\b|\btime[- ]sensitive\b", re.I)
_CONSEQUENCE = re.compile(
    r"\blate fee\b|\bpenalty\b|\bfine of\b|\bdisconnect|\bcancel(?:led|lation)?\b|\bdebarred\b|\brejected\b|\bforfeit|\bfailing which\b|"
    r"\bwill not be (?:accepted|considered|entertained|allowed|permitted)\b|\bno (?:further )?extension|\bsuspend|\bnot be able to\b|\blegal action\b|\bexpire", re.I)
_MONEY = re.compile(r"₹|\brs\.?\s?\d|\binr\b|\$\s?\d|€|£|\bfees?\b|\bpayment\b|\bbill\b|\bpremium\b|\bemi\b|\brent\b|\binvoice\b|\bfine\b", re.I)
_MANDATORY = re.compile(r"\bmandatory\b|\bcompulsory\b|\bmust\b|\brequired to\b|\bstrictly\b", re.I)
EVENT_POINTS = {"interview": 22, "exam": 20, "meeting": 10, "event": 2}


@dataclass
class Priority:
    level: str
    score: int
    reasons: list[str] = field(default_factory=list)
    factors: dict[str, int] = field(default_factory=dict)


def level_for(score: int) -> str:
    return next(name for limit, name in THRESHOLDS if score >= limit)


def proximity(due: datetime | None, now: datetime, has_time: bool) -> tuple[int, str]:
    if due is None:
        return 0, ""
    hours = (due - now).total_seconds() / 3600
    days = (due.date() - now.astimezone(due.tzinfo).date()).days
    if hours < 0:
        return (38, "Overdue") if hours > -24 * 14 else (0, "")
    when = "today" if days == 0 else "tomorrow" if days == 1 else f"in {days} days"
    points = 40 if days == 0 else 37 if days == 1 else 34 if days <= 3 else 26 if days <= 7 else 16 if days <= 14 else 10 if days <= 30 else 6
    return points, f"Due {when}"


def score(
    text: str, now: datetime, *, due: datetime | None = None, has_time: bool = False, kind: str = "",
    event_type: str = "", needs_confirmation: bool = False, action: bool = True,
) -> Priority:
    """`due` must be in the user's timezone so that "today" means the user's today."""
    factors: dict[str, int] = {}
    reasons: list[str] = []

    def add(name: str, points: int, reason: str) -> None:
        if points:
            factors[name] = points
            reasons.append(f"{reason} (+{points})")

    points, reason = proximity(due, now, has_time)
    if kind == "event" and reason.startswith("Due"):
        reason = "Happens" + reason[3:]
    if kind == "event" and reason == "Overdue":
        points = 0  # an event that has happened needs nothing
    add("deadline", points, reason)
    add("event", EVENT_POINTS.get(event_type, 0), {"interview": "Interview", "exam": "Exam or assessment", "meeting": "Meeting"}.get(event_type, "Event"))
    if kind == "payment":
        add("financial", 10, "Payment required")
    elif action and _MONEY.search(text):
        add("financial", 4, "Money is involved")
    if action:
        add("action", 16 if kind in ("task", "payment") else 8 if event_type != "event" else 4, "Needs you to do something")
    if _CONSEQUENCE.search(text):
        add("consequence", 8, "The text states a consequence for missing it")
    if _URGENT.search(text):
        add("urgency", 8, "Urgent wording")
    if _MANDATORY.search(text):
        add("mandatory", 5, "Described as mandatory")
    total = min(100, sum(factors.values()))
    level = level_for(total)
    # Urgent wording on its own, with no date, money or consequence behind it, cannot reach "high".
    if level in ("critical", "high") and not factors.get("deadline") and not factors.get("consequence"):
        level = "normal"
        reasons.append("Held at normal: no date or consequence was found")
    if needs_confirmation:
        reasons.append("The date still needs your confirmation")
    return Priority(level, total, reasons or ["No deadline, action or consequence found"], factors)


def keyword_baseline(text: str) -> str:
    """The naive approach this project is compared against."""
    if _URGENT.search(text):
        return "critical"
    if re.search(r"\bdeadline\b|\bimportant\b|\blast date\b|\bmandatory\b|\bdue\b", text, re.I):
        return "high"
    return "normal" if re.search(r"\bplease\b|\bsubmit\b|\bmeeting\b", text, re.I) else "info"
