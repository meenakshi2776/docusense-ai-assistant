"""Rule-based and spaCy extraction of facts, events, deadlines and tasks.

Output facts carry the exact span they came from. Nothing is emitted that is not in the text.
"""
import re
from bisect import bisect_left
from dataclasses import dataclass, field
from datetime import datetime
from functools import lru_cache

from .dates import find_dates, find_times
from .preprocess import BULLET, Span, sentences, shorten


@dataclass
class Fact:
    kind: str  # deadline event date time person organisation location amount contact requirement
    #            required_document instruction commitment decision question
    value: str
    start: int
    end: int
    excerpt: str
    label: str = ""
    when: datetime | None = None
    has_time: bool = False
    needs_confirmation: bool = False
    note: str | None = None
    method: str = "rule"
    sender: str | None = None
    message: int | None = None


@dataclass
class Task:
    title: str
    kind: str  # task | event | payment
    excerpt: str
    description: str = ""
    due: datetime | None = None
    has_time: bool = False
    needs_confirmation: bool = False
    note: str | None = None
    fact: Fact | None = None
    event_type: str = ""


@dataclass
class Result:
    facts: list[Fact] = field(default_factory=list)
    tasks: list[Task] = field(default_factory=list)


@lru_cache(maxsize=1)
def nlp():
    import spacy

    return spacy.load("en_core_web_sm", exclude=["tok2vec", "tagger", "parser", "attribute_ruler", "lemmatizer"])


# --- vocabulary -----------------------------------------------------------------------------------
EVENTS = [
    ("interview", r"interviews?|HR round|technical round|telephonic round"),
    ("exam", r"exam(?:ination)?s?|(?:technical |online |aptitude )?(?:assessment|test)s?|viva(?: voce)?|quiz(?:zes)?|practicals?"),
    ("meeting", r"meetings?|meets(?= on| at)|meet|calls?|stand-?up|sync|review|discussion|catch-?up|appointment|one-on-one"),
    ("event", r"workshops?|seminars?|webinars?|sessions?|orientation|lectures?|class(?:es)?|ceremony|hackathon|"
              r"conference|fest|pre-placement talk|placement drive|drive|competition|contest|training|inauguration|"
              r"celebration|(?:\w+ )?camp|marathon|joining date|date of joining|fair|exhibition|expo|concert|show|tournament|party|trip|visit|presentation|demo|launch"),
]
_EVENT = [(k, re.compile(rf"\b(?:{rx})\b", re.I)) for k, rx in EVENTS]
_SCHEDULE = re.compile(
    r"\b(?:scheduled|held|takes? place|taking place|conducted|commences?|starts?|begins?|opens|planned|organi[sz]ed|"
    r"organi[sz]ing|invited?|attend|join|report|rescheduled|postponed|moved|shifted|fixed|confirmed|let'?s meet|see you)\b", re.I)
_DEADLINE_LEFT = re.compile(
    r"\b(?:deadline|last (?:date|day)|due(?: date| on| by)?|closes?|closing|on or before|no later than|not later than|"
    r"latest by|expir(?:es?|ing|y)|cut-?off|ends?|valid (?:till|until|up ?to)|"
    r"open (?:till|until)|extended to|submit(?:ted)?|pay(?:able)?)\b[^.]*$", re.I)
_DEADLINE_RIGHT = re.compile(r"^[\s,)]*(?:\([^)]*\)\s*)?(?:is|was|being|will be|as)\s+(?:the\s+)?(?:last|final|closing|deadline|due|cut-?off)", re.I)
_DIRECT_BY = re.compile(r"\b(?:by|before|until|till|within|latest by|on or before|(?:no|not) later than)\s+(?:the\s+|\d{1,2}(?:[:.]\d\d)?\s*[ap]\.?m\.?\s*(?:on|of|,)?\s*|EOD\s*|end of (?:the )?day\s*(?:on)?\s*)?$", re.I)
_OTHER_LEFT = re.compile(
    r"(?:\b(?:dated|issued|posted|published|generated|bill date|statement date|invoice date|issue date|sent|was held|"
    r"were held|since|as of|effective|w\.?e\.?f\.?|born|established|billing period|from the date|last updated|"
    r"received on|applied on|order(?:ed)? on|joined on)\b[^.]{0,25}$)|(?:^|\n)\s*(?:date|ref\w*[^\n]{0,30})\s*[:\-]?\s*$", re.I)
_CLOSED = re.compile(r"\b(?:was|were|had been)\s+(?:held|conducted|completed|submitted|paid|received|closed)\b|\bthank you for (?:attending|your payment|paying)\b|\bwe have received your\b|\bhas been (?:received|paid|credited|debited|completed)\b", re.I)
_MOVED = re.compile(r"\b(?:(?:is|are|stands?|stand|been|now) (?:postponed|cancelled|called off)|(?:earlier|originally|previously|initially)\s+(?:planned|scheduled|fixed))\b", re.I)
_MOVED_TO = re.compile(r"\b(?:to|new date(?: is)?|now(?: on)?|instead(?: on)?|will (?:now )?be held on)\s*:?\s*(?:the\s+)?$", re.I)
_CLAUSE = re.compile(r";\s*|,\s+(?:and|but|while|whereas)\s+|\s+and\s+(?=(?:the\s+)?(?:\w+\s+){1,3}(?:closes?|ends?|is|will|must|should)\b)|\s+but\s+", re.I)

VERBS = ("submit|complete|pay|register|upload|attend|reply|respond|confirm|bring|carry|fill|send|share|sign|book|renew|review|"
         "prepare|download|apply|collect|update|schedule|join|report|verify|return|email|mail|provide|ensure|finish|finali[sz]e|"
         "deposit|clear|enrol|enroll|print|check|call|inform|arrange|install|create|write|read|deliver|fix|test|deploy|"
         "approve|order|buy|cancel|reset|activate|link|attach|enclose|present|contact|choose|select|vote|rsvp|log in|scan|settle|"
         "forward|circulate|draft|set up|post|add|remove|hand over|drop|pick up|follow up")
_IMPERATIVE = re.compile(
    rf"^(?:(?:hi|hello|hey|dear)\b[^,]*,\s*)?(?:(?:also|then|next|note|reminder|important|urgent|action required|todo|to-do|and)\s*[:,]?\s+)?"
    rf"(?:@?[A-Z][\w ]{{1,25}},\s+)?(?:(?:please|pls|plz|kindly|do|just|also)\s+)*(?P<verb>{VERBS})\b(?!\s*(?::|is\b|are\b|was\b|will\b|has\b|-))", re.I)
_MODAL = re.compile(
    rf"\b(?:must|should|need(?:s)? to|have to|has to|(?:are|is) (?:required|requested|advised|asked|expected|instructed) to|"
    rf"request(?:s)? (?:you|all|everyone|all students) to|remember to|make sure (?:to|you)|don'?t forget to|(?:can|could|would|will) (?:you|someone|everyone)(?: all)?(?: please)?|"
    rf"please|pls|plz|kindly|to|you may)\s+(?:(?:also|please|kindly|then|all)\s+)*(?P<verb>{VERBS})\b", re.I)
_STRONG_MODAL = re.compile(r"^(?:to|you may)\b", re.I)
_CONDITIONAL = re.compile(r"^(?:if|in case|for (?:any )?(?:quer|question|help|support|assistance|further|more)|should you|unless|to (?:unsubscribe|opt))\b", re.I)
_CARRY = re.compile(r"\b(?:return (?:the|your)(?= signed)|bring|carry|attach|enclose|upload|submit|produce|furnish|along with|copies of|required (?:documents|items)|documents required|with (?:you|your|original|all original|the following)|(?:e-?mail|mail|send|share|forward) (?:us |me )?(?:your|the|a copy of)|(?:you|you'll|will) need|have (?:a|an|your)(?= [\w ]{2,40}\bready)|keep (?:a|an|your|the)(?= (?:(?! and )[\w ,]){2,40}\b(?:ready|with you|handy))|needs?)\b\s*:?", re.I)
_DOC_NOUN = re.compile(
    r"\b(?:resumes?|cvs?|curriculum vitae|cover letter|(?:college |photo |government |govt |student |employee )?id(?:entity)?(?:[ -]?(?:cards?|proof))?|"
    r"aadha?ar(?: card)?|pan(?: card)?|passport|licen[cs]e|mark ?sheets?|certificates?|photo(?:graph)?s?|hall ticket|admit card|"
    r"transcripts?|offer letter|appointment letter|relieving letter|noc|no objection certificate|receipts?|(?:address |income |bank )?proof|"
    r"pay ?slips?|salary slips?|bank statements?|cheque|degree|portfolio|laptop|calculator|charger|bonafide|affidavit|"
    r"lab record|record book|application form|consent form|acknowledg?ement|printout|stationery|pens?|medical report|insurance card)\b", re.I)
_DOC_HEAD = re.compile(r"\b(?:documents?|items?|things|materials?)\s+(?:required|needed|to (?:be )?(?:brought|bring|carry|carried|submitted?|upload(?:ed)?))\b|\brequired (?:documents|items)\b|\bchecklist\b", re.I)
_ELIGIBLE = re.compile(
    r"\beligib|\bminimum\b[^.]{0,40}(?:cgpa|gpa|%|per ?cent|marks|years?|age|attendance)|\b(?:cgpa|gpa)\b[^.]{0,20}(?:above|of|at least|\d)|"
    r"\bno (?:active |standing |pending )?backlogs?\b|\bopen (?:only )?(?:to|for) (?:all |final|students|candidates|graduates|employees)|"
    r"\b(?:years?|yrs?)\s+(?:of\s+)?experience\b|\bmust (?:have|be|possess|hold)\b|\bqualifications?\s*:|\bage limit\b", re.I)
_INSTRUCTION = re.compile(
    r"\bmandatory\b|\bcompulsor|\bstrictly\b|\bdo not\b|\bdon'?t\b|\bnot (?:be )?(?:allowed|permitted|accepted|entertained|considered)\b|"
    r"\bmust\b|\bno entry\b|\bplease note\b|\bnote that\b|\bfailing which\b|\bfailure to\b|\bwill (?:be )?(?:attract|charged|disconnected|cancelled|rejected|debarred)\b|\bprohibited\b|\bwithout fail\b", re.I)
_AMOUNT = re.compile(
    r"(?:₹|\brs\.?|\binr|\busd|\$|€|£)\s?\d[\d,]*(?:\.\d{1,2})?(?:\s?(?:lakhs?|crores?|lpa|k|million)\b)?(?:/-)?"
    r"|\b\d[\d,]*(?:\.\d{1,2})?\s?(?:rupees|inr|usd|dollars|euros|lpa|lakhs?(?: per annum)?)\b|\b\d[\d,]*/-", re.I)
_AMOUNT_LABEL = re.compile(
    r"late fee|fine|penalty|registration fee|exam(?:ination)? fee|tuition fee|application fee|processing fee|convenience fee|hostel fee|\w+ fees?|fees?|total amount(?: due)?|"
    r"amount (?:due|payable)|minimum (?:amount )?due|outstanding|balance|bill|rent|premium|emi|instal?ment|deposit|stipend|salary|ctc|package|"
    r"prize|scholarship|refund|discount|price|cost|budget|payment|amount|total|invoice|contribution", re.I)
_EMAIL = re.compile(r"\b[\w.+-]+@[\w-]+\.[\w.-]*\w\b")
_URL = re.compile(r"\bhttps?://[^\s<>\")]+|\bwww\.[^\s<>\")]+|\b(?:meet\.google\.com|zoom\.us|forms\.gle|bit\.ly)/[^\s<>\")]+", re.I)
_PHONE = re.compile(r"(?<![\d\w])(?:\+?\d{1,3}[\s-]?)?(?:\(?\d{3,5}\)?[\s-]?)\d{3,4}[\s-]?\d{3,4}(?![\d\w])")
_VENUE = re.compile(r"^(?:venue|location|place|where)\s*[:\-–]\s*(?P<v>.{3,100})$", re.I)
_PLACE = re.compile(
    r"\b(?:in|at|to)\s+(?:the\s+)?(?P<v>(?:[A-Z][\w.&'-]*\s+){0,4}(?:Hall|Room|Auditorium|Block|Lab|Laboratory|Office|Centre|Center|"
    r"Campus|Building|Tower|Library|Ground|Stadium|Hotel|Hospital|Plaza|Mall|Park|Atrium|Terrace|Arena|Theatre|Cafeteria|Clubhouse)(?:\s+(?:[A-Z]?\d[\w-]*|[A-Z]))?)\b")
_NOISE_ENTITY = re.compile(
    r"\d|https?|@|[|:/]|^(?:dear|hi|hello|regards|thanks|venue|date|time|subject|mode|note|please|kindly|students?|candidates?|team|"
    r"sir|madam|resume|cv|cgpa|aadhaar|pan|id|college id|b\.?tech|m\.?tech|mba|upi|otp|pdf|hr|faq|rsvp|eod|am|pm|ist|inr|lpa|ctc|"
    r"monday|tuesday|wednesday|thursday|friday|saturday|sunday|registration|interview|assessment|semester|github|google meet|zoom|"
    r"microsoft teams|data|analyst|engineer|developer|intern|python|java|sql|excel|merit scholarship|deadline|portal|link|venue|fee|exam|reminder|urgent)$", re.I)
_ORG_HINT = re.compile(
    r"\b(?:[A-Z][\w&.'-]*\s+){0,5}(?:University|College|Institute(?: of [A-Z]\w+(?: and [A-Z]\w+)?)?|Technologies|Solutions|Systems|Labs|Bank|Limited|Ltd|Pvt|"
    r"Corporation|Foundation|Department|School|Society|Association|Council|Services|Consultancy|Insurance|Electricity Board)\b")

EXTRA_TASK_STOP = re.compile(r"^(?:check|read|contact|call|test|add|post|select|choose|link|order|present|report|review|meet|update|join|visit)$", re.I)


def _cap(text: str) -> str:
    text = text.strip(" ,;:-–.\n")
    return text[:1].upper() + text[1:]


def _event_in(text: str) -> tuple[str, re.Match] | None:
    best = None
    for kind, rx in _EVENT:
        for m in rx.finditer(text):
            if re.match(r"\s*(?:letter|results?|link|fee|form|hall ticket|report|code)\b", text[m.end():], re.I):
                continue
            if m.group().lower() in ("review", "visit", "calls", "call", "demo", "show", "fair", "meet", "drive", "class", "classes") and not (
                re.search(r"\b(?:a|the|our|your|quick|short|client|team|design|code|weekly|project|zoom|video|phone|extra|online|placement|campus|recruitment|book|trade|job|career|talent)\s+$",
                          text[:m.start()], re.I)):
                continue
            rank = {"interview": 0, "exam": 1, "meeting": 2, "event": 3}[kind]
            if best is None or rank < best[2]:
                best = (kind, m, rank)
    return best[:2] if best else None


_EVENT_LEAD = re.compile(
    r"^(?:the|a|an|your|our|this|that|is|are|was|for|of|to|on|at|in|and|we|you|have|has|had|been|be|will|invited?|attend|join|"
    r"dear|students|please|all|about|regarding|re|subject|hi|hello|everyone|team|quick|next|upcoming|reminder|scheduled|there|"
    r"with|as|from|shortlisted|selected|first|today|tomorrow|tomorrow's|today's|participate|i|it|let|let's)$", re.I)


def _event_title(sentence: str, m: re.Match) -> str:
    words = re.findall(r"[\w.&'/-]+|[,:;!?()]", sentence[: m.start()])[-4:]
    keep: list[str] = []
    for word in reversed(words):
        if _EVENT_LEAD.match(word) or re.match(r"[,:;!?()]|\d", word) or word.endswith("."):
            break
        keep.insert(0, word)
    # "review" in "review meeting" is only the first half of the name
    rest = re.match(r"\s+(?:meeting|session|call|round|test|exam|examination|presentation|discussion|drive|ceremony|workshop)s?\b", sentence[m.end():], re.I)
    return _cap(" ".join([*keep, m.group() + (rest.group() if rest else "")]))


_CUT = re.compile(r"\s*(?:,\s*)?(?:\b(?:on or before|no later than|not later than|latest by|by|before|until|till|within|on|at|from|through|via|using|"
                  r"failing which|otherwise|to avoid|so that|as|because|if|when|without fail)\b.*|\b(?:today|tonight|tomorrow|EOD)\b.*)$", re.I)


def _verb_phrase(sentence: str, start: int, dates: list[Span]) -> str:
    """Take the verb phrase and drop trailing time, place and reason clauses."""
    phrase = re.split(r"[.!?;](?:\s|$)|\n", sentence[start:], maxsplit=1)[0]
    phrase = _URL.sub("", phrase)
    for d in dates:
        index = phrase.lower().find(d.text.lower())
        if index > 0:
            phrase = phrase[:index]
    phrase = re.sub(r"\s*\((?:[^)]*)$", "", phrase)
    head, tail = phrase[:12], phrase[12:]
    phrase = head + _CUT.sub("", " " + tail).removeprefix(" ") if tail else head
    phrase = re.sub(r"\b(?:by|before|on|at|until|till|within|the|and|or|for|to|of|latest|or before|,)\s*$", "", phrase.strip(" ,:-")).strip(" ,:-")
    phrase = re.sub(r"\b(?:on|by)\s*(?:or)?\s*$", "", phrase).strip()
    phrase = re.sub(r"^(\w+)\s+(?:your|the|a|an)\s+", r"\1 ", phrase)
    return shorten(_cap(phrase), 90)


_NOUN_TITLES = [
    (re.compile(r"\bregist(?:ration|er)\b|\benrol(?:l)?ment\b|\bsign-?ups?\b", re.I), "Complete registration", "task"),
    (re.compile(r"\b(?:fee|fees|payment|bill|amount|invoice|rent|premium|emi|dues|outstanding|instal?ment)\b", re.I), None, "payment"),
    (re.compile(r"\bapplications?\b|\bapply\b|\bnominations?\b", re.I), "Submit application", "task"),
    (re.compile(r"\brsvp\b|\bconfirm", re.I), "Confirm attendance", "task"),
    (re.compile(r"\boffer\b", re.I), "Respond to the offer", "task"),
]
_SUBMITTABLE = re.compile(
    r"\b((?:[\w-]+\s+){0,2}(?:assignment|report|project|abstract|thesis|synopsis|proposal|form|record|documents?|timesheet|"
    r"submissions?|feedback|draft|paper|entries|bids?|survey))\b", re.I)


def _deadline_title(sentence: str, dates: list[Span], context: str) -> tuple[str, str]:
    found = _find_action(sentence)
    if found:
        verb, start = found
        if verb.lower() not in ("ensure", "check", "contact", "call"):
            kind = "payment" if re.match(r"pay|deposit|clear|settle", verb, re.I) else "task"
            return _verb_phrase(sentence, start, dates), kind
    for scope in (sentence, context):
        thing = _SUBMITTABLE.search(scope)
        if thing and not _NOUN_TITLES[1][0].search(scope):  # "the contract form is due" is not a payment
            noun = re.sub(r"^(?:(?:the|your|a|of|for|all|last|date|this|is|final)\s+)+", "", thing[1], flags=re.I)
            if not re.match(r"submission", noun, re.I) and not _NOUN_TITLES[0][0].search(scope):
                return f"Submit {noun.lower()}", "task"
        for rx, title, kind in _NOUN_TITLES:
            if rx.search(scope):
                if kind == "payment":
                    label = _AMOUNT_LABEL.search(scope)
                    noun = label.group().lower() if label else "bill"
                    noun = "bill" if re.match(r"(?:total |minimum )?amount|payment|total|outstanding|balance|minimum due", noun) else noun
                    noun = re.sub(r"^(?:the|your|of|a|this|for|and|is|total)\s+", "", noun)
                    return ("Make the payment" if noun in ("due", "outstanding") else f"Pay the {noun}"), kind
                return title, kind
        thing = _SUBMITTABLE.search(scope)
        if thing:
            noun = re.sub(r"^(?:(?:the|your|a|of|for|all|last|date|this|is|final)\s+)+", "", thing[1], flags=re.I)
            return (f"Submit {noun.lower()}" if not re.match(r"submission", noun, re.I) else "Make the submission"), "task"
    return shorten("Deadline: " + sentence, 90), "task"


_HAPPENS = re.compile(r"\b(?:takes? place|taking place|(?:be|being|is) held|scheduled|commences?|starts?|begins?|will begin|opens|will open|kick-?off|"
                      r"will (?:close|reopen|start)|is planned for|appointment|rescheduled|moved to|shifted to|booked)\b", re.I)


def _name_event(sentence: str, clause: str, doc_event, scope: str) -> tuple[str, str]:
    """Best available name for an appointment: its own subject, else the event the text is about."""
    subject = re.match(
        r"^(?:.*?\b(?:that|reminder|note)\s+)?(?:the|our|your|a|an)\s+(?P<s>[\w' -]{3,60}?)\s+(?:will|takes?|is|are|has|have|begins?|starts?|opens|commences?)\b", sentence, re.I)
    if subject and _HAPPENS.search(sentence):
        return "event", _cap(shorten(subject["s"], 80))
    if doc_event:
        return doc_event[0], _event_title(scope, doc_event[1])
    if subject:
        return "event", _cap(shorten(subject["s"], 80))
    return "date", shorten(_cap(sentence), 80)


def _attend(name: str) -> str:
    if re.match(r"(?:joining date|date of joining)", name, re.I):
        return "Report for joining"
    name = re.sub(r"\s+meets$", " meeting", name)
    return f"Attend {name if name[:2].isupper() else name[0].lower() + name[1:]}"


def _find_action(sentence: str) -> tuple[str, int] | None:
    if _CONDITIONAL.match(sentence):
        return None
    m = _IMPERATIVE.match(sentence)
    if m:
        return m["verb"], m.start("verb")
    for m in _MODAL.finditer(sentence):
        if _STRONG_MODAL.match(m.group()):
            continue
        before = sentence[: m.start()]
        if re.search(r"\b(?:if|in case)\b[^,]*$", before, re.I):
            continue
        # "We will/they must …" is someone else's action
        if re.search(r"\b(?:we|they|he|she|i|it|hr|our team|the company)\s*$", before, re.I):
            continue
        return m["verb"], m.start("verb")
    return None


def _required_items(sentence: str, following: list[Span], line_gap) -> list[str]:
    items: list[str] = []
    if _DOC_HEAD.search(sentence) and (sentence.rstrip().endswith(":") or len(sentence) < 45):
        for span in following[:12]:
            if len(span.text) > 90 or not (line_gap(span) or _DOC_NOUN.search(span.text)):
                break
            items.append(span.text)
    m = _DOC_HEAD.search(sentence) or next((c for c in _CARRY.finditer(sentence) if _DOC_NOUN.search(sentence[c.end():])), None)
    if m and not items:
        tail = re.split(r"[.;](?:\s|$)", sentence[m.end():], maxsplit=1)[0]
        tail = re.split(r"\b(?:by|before|to the (?:venue|exam|interview|office)|on or before|at the|for (?:verification|the))\b", tail, maxsplit=1, flags=re.I)[0]
        items = re.split(r",|\band\b|\balong with\b|&|\bplus\b|/", tail)
    out = []
    for item in items:
        match = _DOC_NOUN.search(item)
        if not match or re.search(r"%|\bper ?cent\b|\bdegree (?:in|with|from)\b", item):  # a qualification, not a paper to bring
            continue
        item = re.sub(r"^[\s:\-]*(?:(?:have|keep|your|the|a|an|one|all|their|his|her|its|with|of|also|valid|please|recent)\s+)*", "", item.strip(), flags=re.I)
        item = re.sub(r"\s+(?:with you|along|ready|handy)$", "", item, flags=re.I)
        out.append(_cap(shorten(item, 80)))
    return list(dict.fromkeys(out))


def extract_segment(
    text: str, ref: datetime, *, offset: int = 0, order: str = "DMY", ref_known: bool = True, title: str = "",
    sender: str | None = None, message: int | None = None, entities: bool = True, make_tasks: bool = True,
) -> Result:
    """Extract from one document, email body or chat message. `offset` maps spans back to the source text."""
    out = Result()
    spans = sentences(text)
    hits = find_dates(text, ref, order=order, ref_known=ref_known)
    zone = ref.tzinfo
    past = bool(_CLOSED.search(text))
    doc_event = _event_in(title) or next((e for s in spans[:12] if (e := _event_in(s.text))), None)
    doc_event_scope = title if title and _event_in(title) else next((s.text for s in spans[:12] if _event_in(s.text)), "")

    def fact(kind, value, start, end, sent, **kw) -> Fact:
        f = Fact(kind, value, offset + start, offset + end, shorten(sent, 400), sender=sender, message=message, **kw)
        out.facts.append(f)
        return f

    # --- dates: decide what each one means -----------------------------------------------------
    with_deadline: set[int] = set()
    starts = [h.start for h in hits]
    for index, sent in enumerate(spans):
        if len(out.tasks) > 200:
            make_tasks = False
        here = hits[bisect_left(starts, sent.start):bisect_left(starts, sent.end)]
        prev_end = sent.start
        for n, hit in enumerate(here):
            nxt = here[n + 1].start if n + 1 < len(here) else sent.end
            left_all, right = text[prev_end:hit.start], text[hit.end:nxt]
            left = _CLAUSE.split(left_all)[-1]
            clause_right = _CLAUSE.split(right)[0]
            clause = f"{left}{hit.text}{clause_right}"
            when, has_time = hit.at(zone), hit.clock is not None
            common = dict(when=when, has_time=has_time, needs_confirmation=hit.needs_confirmation, note=hit.note)
            if hit.end_day:
                common["note"] = " ".join(filter(None, [hit.note, f"Runs until {hit.end_day:%d %B}."]))
            event = _event_in(clause)
            direct = _DIRECT_BY.search(left_all)
            other = _OTHER_LEFT.search(left) and not direct
            left_cue = _DEADLINE_LEFT.search(left)
            # "interview ... on 28 December" beats a weak "submit"/"by" earlier in the clause
            weak = left_cue and not direct and re.match(r"submit|pay|ends?|due", left_cue.group(), re.I)
            # "report between 13 and 15 November": the window closes on the second date
            window = bool(re.search(r"^\s*(?:and|to|-|–|till|until)\s*$", left_all)) and n > 0 and bool(
                re.search(r"\b(?:between|from)\s+(?:the\s+)?$", text[sent.start:here[n - 1].start], re.I))
            opens_window = n + 1 < len(here) and bool(re.search(r"\b(?:between|from)\s+(?:the\s+)?$", left_all, re.I)) and bool(
                re.search(r"^\s*(?:and|to|-|–|till|until)\s*$", right))
            if window:
                direct = None
            acts = _find_action(sent.text) is not None
            if (window and acts) or (hit.kind == "offset" and re.search(r"\bpay|\bdue\b|\bterms\b|\bsubmit|\breturn|\breply", sent.text, re.I)):
                direct, other = True, None
            if hit.kind == "within" and (acts or re.search(r"\botherwise\b|\bfailing which\b|\bmust\b", sent.text, re.I)):
                direct = True
            if opens_window and acts:
                other, direct, left_cue = True, None, None
            moved = False
            if (opens_window or window) and re.search(r"\b(?:rescheduled|moved|shifted|postponed|changed|preponed)\b", sent.text, re.I):
                other = opens_window or None
                moved = window
                direct = left_cue = None
                acts = window = False
            # "share the draft with me tonight", "pick it up on Friday": an action with a day is due that day
            act = _find_action(clause)
            if act and act[1] < len(left) and not event and not other and hit.kind != "next_week" and not re.match(
                    r"attend|join|report|bring|carry|present|contact|call|check", act[0], re.I):
                direct = True
            if _MOVED.search(clause) and not _MOVED_TO.search(left_all):
                other, direct, left_cue, event = True, None, None, None
            if hit.kind == "next_week" and not direct:
                other, event = True, None  # too vague to be an appointment
            is_deadline = not other and bool(
                direct or _DEADLINE_RIGHT.match(right) or (left_cue and not (weak and event and _SCHEDULE.search(clause))))
            if hit.kind == "within" and re.search(r"\b(?:results?|we will|respond to you|get back|refund|be (?:announced|contacted|shared|credited))\b", sent.text, re.I):
                is_deadline, event, other = False, None, True
            label_line = re.match(r"^(?:(?:the\s+)?(?:new|revised) date (?:is|:)|(?:date|when|date (?:and|&) time|day)\s*[:\-–])", sent.text, re.I)
            if is_deadline and not past:
                near = [Span(h.start, h.end, h.text) for h in here]
                title_text, kind = _deadline_title(clause if _find_action(clause) else sent.text[: hit.end - sent.start]
                                                   if _find_action(sent.text[: hit.end - sent.start]) else clause, near,
                                                   f"{' '.join(s.text for s in spans[max(0, index - 3):index])} {title}")
                f = fact("deadline", title_text, hit.start, hit.end, sent.text, label=hit.text, **common)
                with_deadline.add(index)
                if make_tasks:
                    out.tasks.append(Task(title_text, kind, f.excerpt, due=when, has_time=has_time,
                                          needs_confirmation=hit.needs_confirmation, note=common["note"], fact=f))
            elif (event or (label_line and doc_event)) and (label_line or not other) and not past:
                kind, m = event or doc_event
                name = _event_title(clause if event else doc_event_scope, m)
                f = fact("event", name, hit.start, hit.end, sent.text, label=kind, **common)
                if make_tasks:
                    out.tasks.append(Task(_attend(name), "event", f.excerpt,
                                          due=when, has_time=has_time, needs_confirmation=hit.needs_confirmation,
                                          note=common["note"], fact=f, event_type=kind))
            elif not other and not past and hit.day >= ref.date() and hit.kind != "next_week" and (
                    has_time or moved or _HAPPENS.search(clause)):
                # No known event word next to the date, but a future date with a clock time (or "takes place",
                # "opens" and so on) is still an appointment. Name it from the text around it.
                kind, name = _name_event(sent.text, clause, doc_event, doc_event_scope)
                f = fact("event", name, hit.start, hit.end, sent.text, label=kind, **common)
                if make_tasks:
                    out.tasks.append(Task(_attend(name) if kind != "date" else name, "event", f.excerpt, due=when, has_time=has_time,
                                          needs_confirmation=hit.needs_confirmation, note=common["note"], fact=f,
                                          event_type="event" if kind == "date" else kind))
            else:
                fact("date", hit.text, hit.start, hit.end, sent.text, **common)
            prev_end = hit.end

    # --- sentence-level facts ------------------------------------------------------------------
    for index, sent in enumerate(spans):
        body = sent.text
        near = hits[bisect_left(starts, sent.start):bisect_left(starts, sent.end)]
        if len(out.tasks) > 200:
            make_tasks = False
        for t in find_times(body, [(h.start - sent.start, h.end - sent.start) for h in near]):
            fact("time", t.text.rstrip("."), sent.start + t.start, sent.start + t.end, body)
        for m in _AMOUNT.finditer(body):
            around = [(abs(l.end() - m.start()) + (20 if l.start() > m.end() else 0), l.group())
                      for l in _AMOUNT_LABEL.finditer(body) if l.end() <= m.start() or l.start() >= m.end()]
            label = min(around)[1] if around and min(around)[0] < 60 else ""
            fact("amount", m.group().strip(), sent.start + m.start(), sent.start + m.end(), body, label=_cap(label) if label else "")
        blocked = []
        for rx, label in ((_EMAIL, "Email"), (_URL, "Link"), (_PHONE, "Phone")):
            for m in rx.finditer(body):
                if any(m.start() < e and s < m.end() for s, e in blocked):
                    continue
                digits = re.sub(r"\D", "", m.group())
                if label == "Phone" and not (10 <= len(digits) <= 13 and not re.search(r"(?:₹|rs\.?|a/c|account|order|ref\w*|id|no)\W*$", body[:m.start()], re.I)):
                    continue
                blocked.append(m.span())
                fact("contact", m.group().rstrip(".,;"), sent.start + m.start(), sent.start + m.end(), body, label=label)
        venue = _VENUE.match(body)
        if venue:
            fact("location", venue["v"].strip(" ."), sent.start + venue.start("v"), sent.end, body, label="Venue")
        else:
            for m in _PLACE.finditer(body):
                fact("location", m["v"], sent.start + m.start("v"), sent.start + m.end("v"), body, label="Place")

        def on_new_line(span: Span) -> bool:
            line_start = text.rfind("\n", 0, span.start) + 1
            return bool(BULLET.match(text[line_start:span.start + 1])) or span.start == line_start

        items = _required_items(body, spans[index + 1:], on_new_line)
        for item in items:
            fact("required_document", item, sent.start, sent.end, body)
        if _ELIGIBLE.search(body) and not items:
            fact("requirement", shorten(body, 240), sent.start, sent.end, body)
        elif _INSTRUCTION.search(body) and index not in with_deadline:
            fact("instruction", shorten(body, 240), sent.start, sent.end, body)

        # Undated actions
        if make_tasks and index not in with_deadline and not past:
            found = _find_action(body)
            if found and not body.rstrip().endswith("?") or (found and re.search(r"\b(?:can|could|would|will) (?:you|someone|everyone)\b", body, re.I)):
                verb, start = found
                explicit = bool(_IMPERATIVE.match(body)) or bool(_MODAL.search(body))
                carries = verb.lower() in ("bring", "carry")
                has_event = any(t.kind == "event" for t in out.tasks)
                phrase = _verb_phrase(body, start, [Span(h.start, h.end, h.text) for h in near])
                generic = EXTRA_TASK_STOP.match(verb) and not re.search(r"\b(?:must|need to|have to|has to|please|kindly|required to)\b", body, re.I)
                attends = re.match(r"attend|join|report|be present", verb, re.I) and has_event
                if explicit and len(phrase.split()) >= 2 and not (carries and has_event) and not generic and not attends:
                    kind = "payment" if re.match(r"pay|deposit|clear|settle", verb, re.I) else "task"
                    out.tasks.append(Task(phrase, kind, shorten(body, 400)))

    # --- named entities (pretrained spaCy model) -------------------------------------------------
    if entities:
        _entities(text[:20_000], spans, fact)
    _tidy(out, text)
    return out


def _entities(text: str, spans: list[Span], fact) -> None:
    labels = {"PERSON": "person", "ORG": "organisation", "GPE": "location", "FAC": "location"}
    organisations = [(m.start(), m.end(), m.group()) for m in _ORG_HINT.finditer(text) if len(m.group().split()) > 1]
    for start, end, value in organisations:
        sent = next((s.text for s in spans if s.start <= start < s.end), value)
        if "\n" not in value:
            fact("organisation", re.sub(r"^(?:The|At|In|Dear|From)\s+", "", value), start, end, sent)
    # Greetings confuse the model ("Dear Priya Sharma" becomes an organisation), so name them by rule.
    for m in re.finditer(r"^(?:Dear|Hi|Hello)\s+(?P<v>(?:(?:Mr|Ms|Mrs|Dr|Prof)\.?\s+)?[A-Z][a-z]+(?:\s+[A-Z][a-z]+){0,2})\s*,", text, re.M):
        if not _NOISE_ENTITY.search(m["v"]) and not re.search(r"\b(?:Students?|Candidates?|Customers?|Applicants?|Members?|Parents?|Residents?|Colleagues|Everyone|User|Team|Subscribers?|Participants?|Employees?|Guests?|Sir|Tenants?)\b", m["v"]):
            fact("person", m["v"], m.start("v"), m.end("v"), m.group())
    masked = re.sub(r"(?m)^(?:Dear|Hi|Hello)\b[^,\n]*", lambda m: " " * len(m.group()), text)
    # Long runs of symbols or unbroken characters make the tokenizer quadratic; blank them out, keeping offsets.
    masked = re.sub(r"[^\w\s]{8,}|\S{120,}", lambda m: " " * len(m.group()), masked)
    for ent in nlp()(masked).ents:
        kind = labels.get(ent.label_)
        value = ent.text.strip(" .,'\"-\n").removesuffix("'s")
        if not kind or "\n" in value or len(value) < 3 or not value[0].isupper() or _NOISE_ENTITY.search(value) or _DOC_NOUN.search(value):
            continue
        if any(s < ent.end_char and ent.start_char < e for s, e, _ in organisations):
            continue
        if kind == "person" and (value.isupper() or re.match(rf"(?:{VERBS})\b", value, re.I)):
            continue
        sent = next((s.text for s in spans if s.start <= ent.start_char < s.end), value)
        fact(kind, value, ent.start_char, ent.end_char, sent, method="spacy")


def _key(text: str) -> set[str]:
    return {w[:6] for w in re.findall(r"[a-z]{3,}", text.lower())} - {"the", "your", "for", "and", "please", "attend"}


_BILL = re.compile(r"\b(electricity|power|water|gas|internet|broadband|mobile|phone|telephone|credit card|hospital|hotel)\s+bill\b", re.I)


def _tidy(out: Result, text: str = "") -> None:
    """Remove repeats and give events their required items, place and link."""
    seen, facts = set(), []
    for f in out.facts:
        key = (f.kind, f.value.lower(), f.when) if f.kind not in ("deadline", "event") else (f.kind, f.when, f.start)
        if key not in seen:
            seen.add(key)
            facts.append(f)
    places = {f.value.lower() for f in facts if f.kind == "location" and f.method == "rule"}
    out.facts = [f for f in facts if not (f.kind == "location" and f.method == "spacy" and any(f.value.lower() in p for p in places))]

    tasks: list[Task] = []
    for t in sorted(out.tasks, key=lambda t: t.due is None):
        words = _key(t.title)
        twin = next((u for u in tasks if u.title.lower() == t.title.lower() and (t.due is None or u.due == t.due)
                     or (u.kind == t.kind or t.due is None) and u.kind != "event" and (t.due is None or u.due == t.due)
                     and words and len(words & _key(u.title)) / min(len(words), max(len(_key(u.title)), 1)) >= 0.6), None)
        if twin is None and t.kind == "payment" and t.due is None and re.match(r"(?:pay|make payment)\s*(?:online|now|here|via|using|through)?$", t.title, re.I):
            twin = next((u for u in tasks if u.kind == "payment"), None)
        if t.kind == "event" and twin is None:
            twin = next((u for u in tasks if u.kind == "event" and u.event_type == t.event_type
                         and u.due.date() == t.due.date()), None)
            if twin and t.has_time and not twin.has_time:
                twin.due, twin.has_time = t.due, True
        if twin is None:
            tasks.append(t)
    items = list(dict.fromkeys(f.value for f in out.facts if f.kind == "required_document"))
    place = next((f.value for f in out.facts if f.kind == "location" and f.label), None)
    link = next((f.value for f in out.facts if f.kind == "contact" and f.label == "Link"
                 and re.search(r"meet|zoom|teams|webex", f.value, re.I)), None)
    for t in tasks:
        if t.title == "Pay the bill":
            named = _BILL.search(" ".join(f.excerpt for f in out.facts) + " " + (text or ""))
            if named:
                t.title = f"Pay the {named[1].lower()} bill"
                if t.fact:
                    t.fact.value = t.title
        if t.kind == "event":
            t.description = "\n".join(filter(None, [
                place and f"Place: {place}", link and f"Join: {link}", items and f"Bring: {', '.join(items)}"]))
        elif t.kind == "payment":
            amount = next((f for f in out.facts if f.kind == "amount" and f.excerpt == t.excerpt), None) or \
                next((f for f in out.facts if f.kind == "amount" and not re.search("late|fine|penalty|discount", f.label, re.I)), None)
            if amount:
                t.description = f"Amount: {amount.value}"
    out.tasks = tasks[:12]
