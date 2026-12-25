"""Chat-specific analysis: who a request is for, commitments, decisions and unanswered questions."""
import re
from dataclasses import dataclass
from datetime import datetime, timedelta

import numpy as np

from .embeddings import embed
from .extract import _CUT, VERBS, Fact, Result, Task, extract_segment
from .preprocess import shorten

_COMMIT = re.compile(rf"\b(?:i'?ll|i will|i can|let me|i am going to|i'm going to|will do it|i'?ve got this|we'?ll|we will)\b\s*(?P<v>(?:(?:also|just)\s+)?(?:{VERBS}|get|take|handle|work|do|make|come|look|try|talk|ask)\b.*)", re.I)
_DECISION = re.compile(r"\b(?:we(?:'ve| have)? (?:decided|agreed|finali[sz]ed)|(?:it'?s |it is |that'?s )?(?:decided|finali[sz]ed|agreed)\b|let'?s (?:go with|finali[sz]e|do it|use|keep)|we(?:'re| are) going with|final decision|(?:has|have) been (?:postponed|rescheduled|cancelled|shifted|moved|finali[sz]ed|approved)|is (?:postponed|cancelled|rescheduled))", re.I)
_EVERYONE = re.compile(r"\b(?:everyone|everybody|all of you|all students|students|team|guys|folks|all the|dear all|hi all|hello all|all)\b|@everyone|@all", re.I)
_NOT_A_NAME = re.compile(r"(?:also|and|but|then|next|now|today|tomorrow|someone|anyone|students|sir|madam|note|reminder|okay|yes|sorry|thanks|friends|bro|dear|hey|hello|urgent|important|please)$", re.I)
_REPLYISH = re.compile(r"^(?:yes|yeah|yep|no|nope|ok(?:ay)?|sure|done|will do|i will|i'll|it'?s|at |in |on |by |around|tomorrow|today|\d|correct|right|👍|not yet|maybe|already)\b|^👍", re.I)
_TRIVIAL_Q = re.compile(r"^(?:right|ok|okay|really|what|seriously|how are you|how r u|what'?s up|sup|hello|hi|you there|anyone there|huh|isn'?t it)\s*\?+$", re.I)


@dataclass
class ChatLine:
    sender: str
    sent_at: datetime
    body: str
    offset: int


def _same(a: str, b: str) -> bool:
    a, b = a.lower().strip(), b.lower().strip()
    return bool(a and b) and (a == b or a.split()[0] == b.split()[0])


def addressee(body: str, sender: str, names: list[str]) -> str | None:
    """Name of a participant this message is clearly directed at, if any."""
    for name in names:
        first = re.escape(name.split()[0])
        if name == sender or len(name.split()[0]) < 3:
            continue
        if re.search(rf"(?:^|\s)@{first}\b|^(?:hi |hey |hello )?{first}\s*[,:]|^(?:hey |hi )?{first}\s+(?:please|pls|can you|could you|will you|kindly)\b|"
                     rf"\b(?:please|pls),?\s+{first}\b|\?\s*{first}\W*$|[,]\s*{first}\W*$", body, re.I):
            return name
    # Someone who is in the group but never spoke in the export
    other = re.match(r"^(?:hi |hey |hello )?@?(?P<n>[A-Z][a-z]{2,})(?:\s[A-Z][a-z]+)?\s*,?\s+(?:please|pls|can you|could you|will you|kindly)\b", body)
    if other and not _EVERYONE.search(other["n"]) and not _NOT_A_NAME.match(other["n"]):
        return other["n"]
    return None


def analyse(lines: list[ChatLine], my_names: list[str], *, order: str = "DMY") -> Result:
    out = Result()
    people = list(dict.fromkeys(line.sender for line in lines))

    def mine(name: str) -> bool:
        return any(_same(name, me) for me in my_names)

    for index, line in enumerate(lines):
        target = addressee(line.body, line.sender, [*people, *my_names])
        for_other = target is not None and not mine(target)
        r = extract_segment(line.body, line.sent_at, offset=line.offset, order=order, sender=line.sender,
                            message=index, entities=len(line.body) > 60)
        out.facts += r.facts
        direct = target is not None and mine(target)
        to_group = bool(_EVERYONE.search(line.body)) or len(line.body) > 90
        for task in r.tasks:
            if task.kind == "event":
                out.tasks.append(task)
                continue
            if mine(line.sender):  # the user asking others
                continue
            if for_other:
                out.facts.append(Fact("commitment", task.title, line.offset, line.offset + len(line.body), shorten(line.body, 400),
                                      label=f"Asked of {target}", when=task.due, has_time=task.has_time,
                                      needs_confirmation=task.needs_confirmation, sender=line.sender, message=index))
                continue
            if direct or to_group or len(people) <= 2 or task.due:
                if not direct and not to_group and len(people) > 2:
                    task.note = " ".join(filter(None, [task.note, "It isn't clear from the chat who this is for."]))
                out.tasks.append(task)
        commit = _COMMIT.search(line.body)
        if commit and not line.body.rstrip().endswith("?"):
            what = shorten(re.split(r"[.!\n]", commit["v"], maxsplit=1)[0], 90)
            dated = next((f for f in r.facts if f.when), None)
            if dated:  # the date is shown on its own, so "by tomorrow" would only confuse later
                what = _CUT.sub("", what) or what
            out.facts.append(Fact("commitment", what[:1].upper() + what[1:], line.offset, line.offset + len(line.body),
                                  shorten(line.body, 400), label=f"{line.sender} said they would", when=dated and dated.when,
                                  has_time=bool(dated and dated.has_time), needs_confirmation=bool(dated and dated.needs_confirmation),
                                  sender=line.sender, message=index))
            if mine(line.sender) and len(what.split()) >= 2 and not any(t.fact in r.facts for t in out.tasks if t.fact):
                out.tasks.append(Task(what[:1].upper() + what[1:], "task", shorten(line.body, 400), "You said you would do this.",
                                      due=dated and dated.when, has_time=bool(dated and dated.has_time),
                                      needs_confirmation=bool(dated and dated.needs_confirmation), note=dated and dated.note))
        if _DECISION.search(line.body):
            out.facts.append(Fact("decision", shorten(line.body, 200), line.offset, line.offset + len(line.body),
                                  shorten(line.body, 400), sender=line.sender, message=index))
    out.facts += _open_questions(lines)
    seen, tasks = set(), []
    for task in out.tasks:
        key = (task.title.lower(), task.due)
        if key not in seen:
            seen.add(key)
            tasks.append(task)
    out.tasks = tasks
    return out


def _open_questions(lines: list[ChatLine]) -> list[Fact]:
    """Questions no one else appears to answer in the following messages. Shown as "possibly unanswered"."""
    asked = [i for i, m in enumerate(lines) if "?" in m.body and len(m.body.split()) >= 3
             and not _TRIVIAL_Q.match(m.body.strip()) and "http" not in m.body]
    asked = asked[-60:]
    if not asked:
        return []
    windows = {i: [j for j in range(i + 1, min(i + 9, len(lines))) if lines[j].sender != lines[i].sender
                   and lines[j].sent_at - lines[i].sent_at < timedelta(days=2)] for i in asked}
    needed = sorted({*asked, *(j for js in windows.values() for j in js)})
    vectors = dict(zip(needed, embed([lines[i].body[:400] for i in needed]), strict=True))
    out = []
    for i in asked:
        answered = False
        for rank, j in enumerate(windows[i]):
            reply = lines[j].body.strip()
            close = float(np.dot(vectors[i], vectors[j]))
            # A short "yes" or "at 5" answers the question just before it, not an older one.
            nearest = not any(i < k < j for k in asked)
            if (rank < 2 and nearest and _REPLYISH.match(reply)) or (close > 0.40 and not reply.endswith("?")):
                answered = True
                break
        if not answered:
            m = lines[i]
            out.append(Fact("question", shorten(m.body, 200), m.offset, m.offset + len(m.body), shorten(m.body, 400),
                            label="Possibly unanswered", sender=m.sender, message=i))
    return out


def summarise_chat(lines: list[ChatLine], result: Result) -> str:
    """Short digest built from the extracted facts, with the speaker named."""
    def day(f: Fact) -> str:
        if not f.when:
            return ""
        return f" ({f.when.day} {f.when:%b}{', ' + f.when.strftime('%I:%M %p').lstrip('0') if f.has_time else ''})"

    parts, used, told = [], set(), set()
    picks = [("event", 2, lambda f: f"{f.value}{day(f)}."), ("deadline", 2, lambda f: f"{f.value} by {f.when.day} {f.when:%b}."),
             ("decision", 2, lambda f: f"{f.sender}: “{shorten(f.value, 110)}”."),
             ("commitment", 2, lambda f: f"{f.label} {f.value[0].lower() + f.value[1:]}{day(f)}.")]
    for kind, most, render in picks:
        count = 0
        for f in reversed([f for f in result.facts if f.kind == kind]):
            text = render(f)
            if count < most and text not in used and not (kind in ("decision", "commitment") and f.message in told):
                used.add(text)
                told.add(f.message)
                parts.append(text)
                count += 1
    if parts:
        return " ".join(parts)
    from .summarize import summarize

    names = list(dict.fromkeys(line.sender for line in lines))
    who = ", ".join(names[:3]) + (f" and {len(names) - 3} others" if len(names) > 3 else "")
    return f"Conversation between {who}. " + summarize("\n".join(line.body for line in lines), 2, limit=300)
