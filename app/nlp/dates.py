"""Context-aware date and time finding.

Every hit keeps its character span. Anything that could be read more than one way is returned with
`needs_confirmation=True` and a plain-language note instead of being silently resolved.
"""
import re
from calendar import monthrange
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta

MONTHS = {m: i for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}
DAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
MON = (r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sept?(?:ember)?|"
       r"oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\b\.?")
WD = r"(?:mon(?:day)?|tue(?:s(?:day)?)?|wed(?:nesday)?|thu(?:rs?(?:day)?)?|fri(?:day)?|sat(?:urday)?|sun(?:day)?)\b\.?"
WD_FULL = r"(?:monday|tuesday|wednesday|thursday|friday|saturday|sunday)"
ORD = r"(?:st|nd|rd|th)?"
NUM = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "ten": 10, "a": 1, "an": 1}

_PATTERNS = [(name, re.compile(rx, re.I)) for name, rx in [
    ("iso", r"\b(?P<y>20\d\d)-(?P<m>\d{1,2})-(?P<d>\d{1,2})\b"),
    ("range", rf"\b(?P<d>\d{{1,2}}){ORD}\s*(?:-|–|to|and|&)\s*(?P<d2>\d{{1,2}}){ORD}\s+(?:of\s+)?(?P<mon>{MON})(?:,?\s*(?P<y>20\d\d))?"),
    ("dmy", rf"(?:\b(?P<wd>{WD}),?\s*(?:the\s+)?)?\b(?P<d>\d{{1,2}}){ORD}[\s\-]+(?:of\s+)?(?P<mon>{MON})(?:,?[\s\-]*(?P<y>20\d\d)|[\s\-]*(?P<y2>'?\d\d(?![\d:.]|\s*(?:[ap]\.?m|noon|midnight|hrs|hours|o'clock|-|–|to\b))))?(?:\s*\(?(?P<wd2>{WD_FULL})\)?)?"),
    ("mdy", rf"(?:\b(?P<wd>{WD}),?\s*)?\b(?P<mon>{MON})\s+(?P<d>\d{{1,2}}){ORD}(?![\d:]|\s*[ap]\.?m)(?:,?\s*(?P<y>20\d\d))?(?:\s*\(?(?P<wd2>{WD_FULL})\)?)?"),
    ("numeric", r"(?<![\d/.\-])(?P<a>\d{1,2})(?P<sep>[/.\-])(?P<b>\d{1,2})(?P=sep)(?P<y>20\d\d|\d\d)(?![\d/\-])"),
    ("numeric_short", r"(?:(?<=\bon )|(?<=\bby )|(?<=\bbefore )|(?<=\btill )|(?<=\buntil ))(?P<a>\d{1,2})/(?P<b>\d{1,2})(?![\d/])"),
    ("day_after", r"\bday after tomorrow\b"),
    ("simple", r"\b(?P<word>today|tonight|tomorrow|tmrw)(?:\s+(?:morning|afternoon|evening|night))?\b"),
    ("eod", r"\b(?:EOD|end of (?:the )?day)\b"),
    ("month_end", r"\b(?:the )?end of (?:the|this) month\b|\bmonth[- ]end\b"),
    ("weekday", rf"\b(?:(?P<mod>this|next|coming)\s+)?(?P<wd>{WD_FULL})\b"),
    ("within", r"\b(?:within|in)\s+(?:the next\s+)?(?P<n>\d{1,3}|one|two|three|four|five|six|seven|ten|an?)\s+(?:(?P<work>working|business)\s+)?(?P<unit>hour|day|week|month)s?\b"),
    ("next_week", r"\bnext (?P<unit>week|month)\b"),
    ("day_only", r"(?<=\bthe )(?P<d>\d{1,2})(?:st|nd|rd|th)\b(?!\s+(?:floor|semester|year|standard|grade|edition|century|batch|round|of|anniversary|class|street|block|main|cross))"),
]]
BLOCK = 4000
_AP = r"[ap]\.?\s?m\b\.?"
_TIME = re.compile(
    rf"\b(?P<h1>\d{{1,2}})(?:[:.](?P<m1>[0-5]\d))?\s*(?P<ap1>{_AP})?\s*(?:-|–|to|until|till)\s*(?P<h2>\d{{1,2}})(?:[:.](?P<m2>[0-5]\d))?\s*(?P<ap2>{_AP})"
    rf"|\b(?P<h>\d{{1,2}})(?:[:.](?P<mi>[0-5]\d))?\s*(?P<ap>{_AP})"
    r"|(?<![\d:/])(?P<h24>[01]?\d|2[0-3]):(?P<mi24>[0-5]\d)(?!\d)(?:\s*(?:hrs|hours|h)\b)?"
    r"|\b(?P<word>noon|midnight)\b", re.I)


@dataclass
class TimeHit:
    start: int
    end: int
    text: str
    value: time


@dataclass
class DateHit:
    start: int
    end: int
    text: str
    day: date
    clock: time | None = None
    end_day: date | None = None
    needs_confirmation: bool = False
    note: str | None = None
    kind: str = ""

    def at(self, zone) -> datetime:
        """Date-only values are pinned to the end of that local day."""
        return datetime.combine(self.day, self.clock or time(23, 59), tzinfo=zone)


def _hm(hour: str, minute: str | None, ap: str | None) -> time | None:
    h, m = int(hour), int(minute or 0)
    if ap:
        if not 1 <= h <= 12:
            return None
        h = h % 12 + (12 if ap.lower().startswith("p") else 0)
    return time(h, m) if h < 24 else None


def find_times(text: str, blocked: list[tuple[int, int]] = ()) -> list[TimeHit]:
    hits = []
    for m in _TIME.finditer(text):
        if any(m.start() < e and s < m.end() for s, e in blocked):
            continue
        if m["ap2"]:
            value = _hm(m["h1"], m["m1"], m["ap1"] or m["ap2"])
            end = _hm(m["h2"], m["m2"], m["ap2"])
            if value and end and not m["ap1"] and value > end:  # "10 to 12 PM", "11-1 PM"
                value = _hm(m["h1"], m["m1"], "am")
            elif value and not m["ap1"] and m["h2"] == "12" and m["ap2"].lower().startswith("p"):
                value = _hm(m["h1"], m["m1"], "am")
        elif m["ap"]:
            value = _hm(m["h"], m["mi"], m["ap"])
        elif m["h24"]:
            value = _hm(m["h24"], m["mi24"], None)
        else:
            value = time(12) if m["word"].lower() == "noon" else time(23, 59)
        if value:
            hits.append(TimeHit(m.start(), m.end(), m.group().strip(), value))
    return hits


def _safe(y: int, m: int, d: int) -> date | None:
    try:
        return date(y, m, d)
    except ValueError:
        return None


def _infer_year(month: int, day: int, ref: date) -> tuple[date | None, bool, str | None]:
    this_year = _safe(ref.year, month, day) or _safe(ref.year + 1, month, day)
    if this_year is None:
        return None, False, None
    gap = (this_year - ref).days
    if gap < -180:
        nxt = _safe(ref.year + 1, month, day)
        return nxt, False, f"Year not stated; {ref.year + 1} assumed as the next occurrence."
    if gap < 0:
        return this_year, True, f"Year not stated, and this date had already passed. Is it {this_year.year} or {this_year.year + 1}?"
    if gap > 300:
        return this_year, True, f"Year not stated. Is it {this_year.year - 1} or {this_year.year}?"
    return this_year, False, f"Year not stated; {this_year.year} assumed as the next occurrence."


def find_dates(text: str, ref: datetime, *, order: str = "DMY", ref_known: bool = True) -> list[DateHit]:
    """Find dates in `text`. `ref` is when the text was written; `ref_known` is False if that is a guess."""
    if len(text) > BLOCK:  # work in blocks so that the cost grows with length, not with its square
        out, start = [], 0
        while start < len(text):
            end = min(start + BLOCK, len(text))
            if end < len(text):
                end = max(text.rfind("\n", start + BLOCK // 2, end), text.rfind(". ", start + BLOCK // 2, end), text.rfind(" ", start, end) if end - start == BLOCK else 0) + 1 or end
                end = end if end > start else min(start + BLOCK, len(text))
            for hit in find_dates(text[start:end], ref, order=order, ref_known=ref_known):
                hit.start, hit.end = hit.start + start, hit.end + start
                out.append(hit)
            start = end
        return out
    hits: list[DateHit] = []
    taken: list[tuple[int, int]] = []
    today = ref.date()

    def relative(m, day: date, note: str | None = None, confirm: bool = False) -> DateHit:
        if not ref_known:
            confirm, note = True, "Relative date in a document with no date of its own; counted from the import date."
        return DateHit(m.start(), m.end(), m.group(), day, needs_confirmation=confirm, note=note)

    for kind, pattern in _PATTERNS:
        for m in pattern.finditer(text):
            if any(m.start() < e and s < m.end() for s, e in taken):
                continue
            g = m.groupdict()
            if g.get("y2"):
                g["y"] = g["y2"]
            hit: DateHit | None = None
            if kind == "iso":
                day = _safe(int(g["y"]), int(g["m"]), int(g["d"]))
                hit = day and DateHit(m.start(), m.end(), m.group(), day)
            elif kind in ("dmy", "mdy", "range"):
                month, dnum = MONTHS[g["mon"][:3].lower()], int(g["d"])
                confirm, note = False, None
                if kind == "mdy" and g["mon"] == "may":  # the verb, as in "you may 3 times"
                    continue
                if g.get("y"):
                    year = int(g["y"].lstrip("'"))
                    day = _safe(year + 2000 if year < 100 else year, month, dnum)
                else:
                    day, confirm, note = _infer_year(month, dnum, today)
                if day:
                    hit = DateHit(m.start(), m.end(), m.group(), day, needs_confirmation=confirm, note=note)
                    if kind == "range":
                        hit.end_day = _safe(day.year, month, int(g["d2"]))
                    named = g.get("wd") or g.get("wd2")
                    if named and DAYS.index(named[:3].lower()) != day.weekday():
                        hit.needs_confirmation = True
                        hit.note = f"The text says {named.strip('.').capitalize()}, but {day:%d %B %Y} is a {day:%A}."
            elif kind in ("numeric", "numeric_short"):
                a, b = int(g["a"]), int(g["b"])
                dnum, month = (a, b) if order == "DMY" else (b, a)
                unsure = a <= 12 and b <= 12 and a != b
                if month > 12:
                    dnum, month = month, dnum
                note, confirm = None, False
                if kind == "numeric":
                    year = int(g["y"])
                    day = _safe(year + 2000 if year < 100 else year, month, dnum) if month else None
                else:
                    day, confirm, note = _infer_year(month, dnum, today) if 0 < month <= 12 else (None, False, None)
                if day:
                    if unsure:
                        other = _safe(day.year, dnum, month)
                        confirm, note = True, f"Could be {day:%d %B %Y} or {other:%d %B %Y}."
                    hit = DateHit(m.start(), m.end(), m.group(), day, needs_confirmation=confirm, note=note)
            elif kind == "day_after":
                hit = relative(m, today + timedelta(2))
            elif kind == "simple":
                hit = relative(m, today + timedelta(1 if g["word"].lower() in ("tomorrow", "tmrw") else 0))
            elif kind == "eod":
                hit = relative(m, today)
            elif kind == "month_end":
                hit = relative(m, today.replace(day=monthrange(today.year, today.month)[1]))
            elif kind == "weekday":
                if re.search(r"\b(?:last|past|previous|from|since)\s+$", text[:m.start()], re.I):
                    continue  # "notes from Monday's call" looks back
                ahead = (DAYS.index(g["wd"][:3].lower()) - today.weekday()) % 7
                if (g["mod"] or "").lower() == "next":
                    near = today + timedelta(ahead or 7)
                    hit = relative(m, near, f"“{m.group()}” could be {near:%d %B} or {near + timedelta(7):%d %B}.", True)
                else:
                    unsure = ahead == 0 and not g["mod"]
                    hit = relative(m, today + timedelta(ahead or 7),
                                   f"Written on a {today:%A}; this could mean the same day." if unsure else None, unsure)
            elif kind == "within":
                n = int(g["n"]) if g["n"].isdigit() else NUM[g["n"].lower()]
                unit = g["unit"].lower()
                if unit == "hour":
                    target = ref + timedelta(hours=n)
                    hit = relative(m, target.date())
                    hit.clock = target.time().replace(second=0, microsecond=0)
                elif g["work"]:
                    day, left = today, n
                    while left:
                        day += timedelta(1)
                        left -= day.weekday() < 5
                    hit = relative(m, day, "Counted in weekdays; holidays are not considered.")
                else:
                    hit = relative(m, today + timedelta(n * {"day": 1, "week": 7, "month": 30}[unit]))
                    if unit == "month":
                        hit.needs_confirmation, hit.note = True, "Approximate: a month was counted as 30 days."
            elif kind == "next_week":
                if g["unit"].lower() == "week":
                    day = today + timedelta(7 - today.weekday())
                else:
                    day = (today.replace(day=1) + timedelta(32)).replace(day=1)
                hit = relative(m, day, f"Only “{m.group()}” was stated, not an exact day.", True)
            elif kind == "day_only":
                dnum = int(g["d"])
                day = _safe(today.year, today.month, dnum) if dnum >= today.day else None
                if day is None:
                    following = (today.replace(day=1) + timedelta(32)).replace(day=1)
                    day = _safe(following.year, following.month, dnum)
                hit = day and relative(m, day, f"Only the day was stated; {day:%B} assumed.", True)
            if hit and kind == "numeric" and len(g["y"]) == 2 and abs(hit.day.year - today.year) > 5:
                continue  # version numbers and codes such as 3.10.12
            if hit:
                hit.kind = kind
                hit.text = hit.text.rstrip(". ")
                hit.end = hit.start + len(hit.text)
                hits.append(hit)
                taken.append((m.start(), m.end()))
    hits.sort(key=lambda h: h.start)
    # "end of day Wednesday": the named day wins over "end of day" on its own
    hits = [h for h in hits if h.kind != "eod" or not any(
        o is not h and (0 <= o.start - h.end < 12 or 0 <= h.start - o.end < 8) for o in hits)]
    _offsets(text, hits)
    _attach_times(text, hits)
    return hits


_OFFSET = re.compile(r"\b(?P<n>\d{1,3})\s+days\s+(?:from|of|after)\s+(?:the\s+)?(?:\w+\s+){0,2}(?:date\s+)?(?:of\s+|on\s+)?$", re.I)


def _offsets(text: str, hits: list[DateHit]) -> None:
    """Resolve "30 days from the invoice date of 8 November 2026" by counting from the stated date."""
    for hit in hits:
        m = _OFFSET.search(text[:hit.start])
        if m:
            base = hit.day
            hit.start, hit.day, hit.kind = m.start(), base + timedelta(int(m["n"])), "offset"
            hit.text = text[hit.start:hit.end]
            hit.note = f"Counted as {m['n']} days after {base:%d %B %Y}."
    for hit in [h for h in hits if h.kind == "within"]:
        if any(o.kind == "offset" and o.start < hit.end and hit.start < o.end for o in hits):
            hits.remove(hit)


def _attach_times(text: str, hits: list[DateHit]) -> None:
    """Give each date the closest unused time in the same sentence, or on a following 'Time:' line."""
    from .preprocess import sentences

    times = find_times(text, [(h.start, h.end) for h in hits])
    spans = sentences(text)

    def home(position: int) -> int:
        return next((i for i, s in enumerate(spans) if s.start <= position < s.end), -1)

    used: set[int] = set()
    for hit in hits:
        if hit.clock:
            continue
        here = home(hit.start)
        options = []
        for i, t in enumerate(times):
            if i in used or home(t.start) != here:
                continue
            gap = t.start - hit.end if t.start >= hit.end else (hit.start - t.end) + 15
            blocked = any(o is not hit and min(hit.start, t.start) < o.start < max(hit.start, t.start) for o in hits)
            if gap <= 70 and not blocked:
                options.append((gap, i))
        if not options:
            for i, t in enumerate(times):
                spot = home(t.start)
                if i not in used and here < spot <= here + 5 and re.match(
                        r"(?:reporting |start |exam )?tim(?:e|ing|ings)\s*(?::|-|is\b)", spans[spot].text, re.I):
                    options.append((spot, i))
        if options:
            _, chosen = min(options)
            used.add(chosen)
            hit.clock = times[chosen].value
