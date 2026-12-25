"""Parser for WhatsApp's own "Export chat" text files (Android and iOS layouts)."""
import re
from dataclasses import dataclass, field
from datetime import datetime
from zoneinfo import ZoneInfo

from . import ImportProblem

_HEAD = re.compile(
    r"^\[?(?P<date>\d{1,4}[/.\-]\d{1,2}[/.\-]\d{1,4}),?\s+"
    r"(?P<time>\d{1,2}[:.]\d{2}(?:[:.]\d{2})?(?:\s*[ap]\.?\s?m\.?)?)\s*(?:\]|\s-|-)\s*(?P<rest>.*)$", re.I)
_MEDIA = re.compile(
    r"^<?(?:media|image|video|audio|sticker|gif|document|contact card)\s+omitted>?$|^<attached: .*>$"
    r"|^this message was deleted\.?$|^you deleted this message\.?$|^null$", re.I)
_INVISIBLE = re.compile(r"[\u200b-\u200f\u202a-\u202e\u2066-\u2069\ufeff]")


@dataclass
class ChatMessage:
    sender: str
    sent_at: datetime
    body: str


@dataclass
class Chat:
    messages: list[ChatMessage]
    participants: list[str]
    system_count: int = 0
    media_count: int = 0
    notes: list[str] = field(default_factory=list)


def looks_like_export(text: str) -> bool:
    lines = [_INVISIBLE.sub("", line) for line in text.splitlines()[:40]]
    return sum(bool(_HEAD.match(line)) for line in lines) >= 2


def _date_order(parts: list[tuple[int, int, int]], preferred: str) -> tuple[str, bool]:
    """Work out day/month order from the whole file. Returns (order, certain)."""
    if any(p[0] > 31 for p in parts):
        return "YMD", True
    if any(p[0] > 12 for p in parts):
        return "DMY", True
    if any(p[1] > 12 for p in parts):
        return "MDY", True

    def disorder(day: int, month: int) -> int:
        keys = [(p[2], p[month], p[day]) for p in parts]
        return sum(a > b for a, b in zip(keys, keys[1:], strict=False))

    dmy, mdy = disorder(0, 1), disorder(1, 0)
    if dmy != mdy:
        return ("DMY" if dmy < mdy else "MDY"), True
    return preferred if preferred in ("DMY", "MDY") else "DMY", False


def parse(text: str, tz: str = "Asia/Kolkata", date_order: str = "DMY") -> Chat:
    raw: list[tuple[str, str, list[str]]] = []
    for line in text.replace("\r\n", "\n").split("\n"):
        line = _INVISIBLE.sub("", line).replace("\u202f", " ").replace("\u00a0", " ")
        head = _HEAD.match(line)
        if head:
            raw.append((head["date"], head["time"], [head["rest"]]))
        elif raw:
            raw[-1][2].append(line)
    if not raw:
        raise ImportProblem(
            "This doesn't look like a WhatsApp export. In WhatsApp, open the chat, choose More, then "
            "Export chat, then Without media, and upload the .txt file it creates.")

    parts = [tuple(int(x) for x in re.split(r"[/.\-]", d)) for d, _, _ in raw]
    order, certain = _date_order(parts, date_order)
    zone = ZoneInfo(tz)
    chat = Chat(messages=[], participants=[])
    seen: dict[str, int] = {}
    bad = 0
    for (a, b, c), (_, clock, lines) in zip(parts, raw, strict=True):
        year, month, day = {"YMD": (a, b, c), "DMY": (c, b, a), "MDY": (c, a, b)}[order]
        nums = [int(n) for n in re.findall(r"\d+", clock)]
        hour, minute = nums[0], nums[1]
        meridiem = re.search(r"([ap])\.?\s?m", clock, re.I)
        if meridiem:
            hour = hour % 12 + (12 if meridiem[1].lower() == "p" else 0)
        try:
            sent = datetime(year + 2000 if year < 100 else year, month, day, hour, minute, tzinfo=zone)
        except ValueError:
            bad += 1
            continue
        sender, sep, body = lines[0].partition(": ")
        if not sep and lines[0].endswith(":"):
            sender, sep, body = lines[0][:-1], ":", ""
        if not sep or len(sender) > 80:
            chat.system_count += 1
            continue
        body = "\n".join([body, *lines[1:]]).strip()
        body = re.sub(r"\s*<This message was edited>$", "", body)
        if _MEDIA.match(body) or not body:
            chat.media_count += 1
            continue
        sender = sender.strip().lstrip("~ ")
        chat.messages.append(ChatMessage(sender, sent, body))
        seen[sender] = seen.get(sender, 0) + 1
    if not chat.messages:
        raise ImportProblem("The export contains no text messages, only media or system notices.")
    chat.participants = sorted(seen, key=lambda s: -seen[s])
    if not certain:
        shown = "day/month" if order == "DMY" else "month/day"
        chat.notes.append(f"Message dates could be read two ways; {shown} order was used, from your settings.")
    if chat.media_count:
        chat.notes.append(f"{chat.media_count} media or deleted messages have no text and were skipped.")
    if bad:
        chat.notes.append(f"{bad} messages had unreadable dates and were skipped.")
    return chat
