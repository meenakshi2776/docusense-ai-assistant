"""Hybrid retrieval (FAISS + BM25) and grounded answers without needing an LLM."""
import math
import re
from collections import Counter
from dataclasses import dataclass, field

import faiss
import numpy as np

from .embeddings import DIM, embed
from .extract import _AMOUNT, _DOC_NOUN, _EMAIL, _PHONE, _PLACE, _URL, _VENUE
from .preprocess import sentences, shorten

_STOP = set(
    "a an the is are was were be been do does did of for to in on at by with from and or what when where which who whom how why my me i you your "
    "should must can could will would need have has had it its this that these those there any all much many long about tell give show "
    "get please mentioned mention say says said listed take happen happens".split())
_DATEISH = re.compile(
    r"\b\d{1,2}(?:st|nd|rd|th)?\s+(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)|\b(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?\s+\d{1,2}|"
    r"\b\d{1,2}[/.-]\d{1,2}[/.-]\d{2,4}|\b20\d\d-\d\d-\d\d|\b(?:today|tomorrow|tonight|monday|tuesday|wednesday|thursday|friday|saturday|sunday)\b|"
    r"\bwithin \d+|\bin \d+ days\b|\b\d{1,2}(?::\d\d)?\s*[ap]\.?m\b|\bnext week\b|\bthe \d{1,2}(?:st|nd|rd|th)\b", re.I)
SYNONYMS = {
    "pay": "payment", "payable": "payment", "paid": "payment", "cost": "fee", "costs": "fee", "price": "fee", "charge": "fee", "charges": "fee", "salary": "ctc", "package": "ctc",
    "stipend": "ctc", "owe": "due", "dues": "due", "unpaid": "due", "bring": "carry", "last": "deadline", "closes": "deadline", "close": "deadline",
    "requirement": "eligible", "requirements": "eligible", "eligibility": "eligible", "criteria": "eligible", "fine": "penalty", "venue": "place",
    "location": "place", "docs": "document", "wear": "wear",
}
MIN_SCORE = 0.42  # tuned on data/eval/dev.jsonl


@dataclass
class Passage:
    text: str
    source_id: str
    title: str = ""
    page: int | None = None
    start: int = 0
    vector: np.ndarray | None = None


@dataclass
class Evidence:
    text: str
    passage: Passage
    score: float


@dataclass
class Answer:
    found: bool
    text: str
    evidence: list[Evidence] = field(default_factory=list)
    kind: str = "any"


def tokens(text: str) -> list[str]:
    out = []
    for w in re.findall(r"[a-z0-9]+(?:[.'][a-z0-9]+)*", text.lower()):
        if w in _STOP:
            continue
        w = SYNONYMS.get(w, w)
        for suffix in ("ations", "ation", "ing", "ies", "es", "ed", "s"):
            if len(w) > len(suffix) + 3 and w.endswith(suffix):
                w = w[: -len(suffix)]
                break
        out.append(w.rstrip("e") if len(w) > 4 else w)
    return out


class Retriever:
    """Exact cosine search with FAISS plus BM25, merged by reciprocal rank fusion."""

    def __init__(self, passages: list[Passage]) -> None:
        self.passages = passages
        self.index = faiss.IndexFlatIP(DIM)
        if passages:
            missing = [p for p in passages if p.vector is None]
            for p, v in zip(missing, embed([f"{p.title}. {p.text}" for p in missing]), strict=True):
                p.vector = v
            self.index.add(np.vstack([p.vector for p in passages]).astype(np.float32))
        self.docs = [Counter(tokens(f"{p.title} {p.text}")) for p in passages]
        self.lengths = [sum(d.values()) for d in self.docs]
        self.mean = max(sum(self.lengths) / max(len(self.lengths), 1), 1)
        self.df = Counter(t for d in self.docs for t in d)

    def idf(self, token: str) -> float:
        n = len(self.docs)
        return math.log(1 + (n - self.df[token] + 0.5) / (self.df[token] + 0.5))

    def bm25(self, question: str) -> list[tuple[int, float]]:
        query = set(tokens(question))
        scores = []
        for i, doc in enumerate(self.docs):
            s = sum(self.idf(t) * doc[t] * 2.2 / (doc[t] + 1.2 * (0.25 + 0.75 * self.lengths[i] / self.mean)) for t in query if t in doc)
            if s > 0:
                scores.append((i, s))
        return sorted(scores, key=lambda x: -x[1])

    def dense(self, question: str, k: int = 20) -> list[tuple[int, float]]:
        if not self.passages:
            return []
        values, ids = self.index.search(embed([question]), min(k, len(self.passages)))
        return [(int(i), float(v)) for i, v in zip(ids[0], values[0], strict=True) if i >= 0]

    def search(self, question: str, k: int = 5, method: str = "hybrid") -> list[tuple[Passage, float]]:
        if method == "bm25":
            ranked = self.bm25(question)
        elif method == "dense":
            ranked = self.dense(question)
        else:
            fused: Counter = Counter()
            for ranking in (self.bm25(question)[:20], self.dense(question)):
                for rank, (i, _) in enumerate(ranking):
                    fused[i] += 1 / (20 + rank)
            ranked = fused.most_common()
        return [(self.passages[i], float(s)) for i, s in ranked[:k]]


def question_kind(question: str) -> str:
    q = question.lower()
    rules = [
        ("any", r"^\s*what happens\b|^\s*how (?:do|does|should|can|is|are|will)\b"),
        ("percent", r"\bpercent(?:age)?\b"),
        ("tasks", r"\b(?:what|which) (?:actions?|tasks?|things)\b.*\b(?:need|have|should|complete|do|pending)|what (?:do|should|must) i (?:need to |have to )?(?:do|complete)\b|\bto-?do\b|action items"),
        ("email", r"\be-?mail (?:address|id)\b|\bwhich e-?mail\b"),
        ("phone", r"\b(?:phone|contact|mobile|telephone|helpline) number\b|\bnumber to call\b"),
        ("documents", r"\bdocuments?\b|\b(?:bring|carry)\b|\bpapers\b|\bcertificates? (?:are|do)\b"),
        ("duration", r"\bhow long\b"),
        ("when", r"^\s*when\b|\bwhat (?:is the )?(?:date|time|day)\b|\bdeadline\b|\blast date\b|\bdue date\b|\b(?:date|time) (?:of|is|for)\b|\bdate\b"),
        ("amount", r"\bhow much\b|\bamount\b|\bfees?\b|\bsalary\b|\bctc\b|\bstipend\b|\bprice\b|\bcost\b|\bcharges?\b|\bprize\b"),
        ("where", r"^\s*where\b|\bvenue\b|\blocation\b|\baddress\b"),
        ("eligibility", r"\beligib|\bcriteria\b|\bwho can apply\b|\brequirements?\b"),
        ("count", r"\bhow many\b|\bwhat percentage\b|\bminimum\b"),
    ]
    return next((k for k, rx in rules if re.search(rx, q)), "any")


_FITS = {
    "when": lambda s: _DATEISH.search(s), "amount": lambda s: _AMOUNT.search(s) or re.search(r"\b\d{1,3}(?:,\d{2,3})+\b|\b\d+\.\d\d\b", s),
    "percent": lambda s: re.search(r"\d\s*(?:%|per ?cent)", s, re.I),
    "eligibility": lambda s: re.search(r"eligib|open to|minimum|must (?:have|be)|applicants?|enrolled|cgpa|requirements?|qualif|\babove\b|\bbelow\b|at least|between \d+ and", s, re.I),
    "where": lambda s: _VENUE.match(s) or _PLACE.search(s) or re.search(r"\b(?:floor|room|hall|online|zoom|google meet|address|campus|road|street|cafeteria|reception)\b", s, re.I),
    "email": lambda s: _EMAIL.search(s), "phone": lambda s: _PHONE.search(_EMAIL.sub("", _URL.sub("", s))),
    "count": lambda s: re.search(r"\d|\b(?:one|two|three|four|five|six|ten)\b", s, re.I),
    "duration": lambda s: re.search(r"\d+\s*-?\s*(?:min|hour|day|week|month|year)", s, re.I),
}


def answer(question: str, retriever: Retriever, k: int = 5) -> Answer:
    """Choose the sentences that answer the question, or say it isn't there."""
    kind = question_kind(question)
    found = retriever.search(question, k)
    wanted = list(dict.fromkeys(tokens(question)))
    if not found or not wanted:
        return Answer(False, "", kind=kind)
    weights = {t: max(retriever.idf(t), 0.3) for t in wanted}
    total = sum(weights.values())
    units: list[tuple[str, Passage]] = []
    for passage, _ in found:
        spans = sentences(passage.text)
        for i, span in enumerate(spans):
            text = span.text
            # A heading line such as "Documents required:" only makes sense with the lines under it.
            if text.endswith(":"):
                text = " ".join([text, ", ".join(s.text for s in spans[i + 1:i + 9])])
            units.append((text, passage))
    q_vec = embed([question])[0]
    vectors = embed([t[:500] for t, _ in units])
    fits = _FITS.get(kind)
    counted = re.search(r"\bhow many (\w+)", question, re.I) if kind == "count" else None
    if counted:  # "how many days of leave" needs a sentence about both, with a number in it
        generic = counted[1].lower() in ("people", "persons", "members", "students", "candidates")
        needed = set() if generic else set(tokens(counted[1]) + tokens(question[counted.end():])[:1])
        number = _FITS["count"]

        def fits(s):
            return number(s) and needed <= set(tokens(s))
    # Names in the question ("Brindle", "Pinecrest Labs") must appear in the passage used to answer it.
    names = {t for m in re.finditer(r"(?<=\s)[A-Z][\w&]+", question)
             if not (m.group().isupper() and len(m.group()) <= 4) for t in tokens(m.group())}
    scored = []
    for (text, passage), vector in zip(units, vectors, strict=True):
        own = set(tokens(text))
        around = set(tokens(f"{passage.title} {passage.text}"))
        if names and len(names & around) < len(names) / 2:
            continue
        local = sum(w for t, w in weights.items() if t in own) / total
        wider = sum(w for t, w in weights.items() if t in around) / total
        value = 0.40 * float(vector @ q_vec) + 0.25 * local + 0.45 * wider
        if fits:
            value += 0.18 if fits(text) else -0.25
        if kind == "documents" and re.search(r"\bcarry|bring|upload|required|documents?\b|certificate", text, re.I):
            value += 0.10 + 0.25 * bool(_DOC_NOUN.search(text))
        if kind == "where" and (_VENUE.match(text) or _PLACE.search(text)):
            value += 0.25
        if kind == "eligibility" and re.search(r"eligib|open to|minimum|must have|cgpa|requirements", text, re.I):
            value += 0.15
        scored.append((value, wider, text, passage))
    if not scored:
        return Answer(False, "", kind=kind)
    scored.sort(key=lambda x: -x[0])
    best = scored[0]
    # Every distinctive word missing from the passage is a sign that the question is about something else.
    if best[0] < MIN_SCORE or best[1] < (0.2 if names else 0.34) or (fits and not fits(best[2])):
        return Answer(False, "", kind=kind)
    picked: list[Evidence] = []
    for value, _, text, passage in scored:
        if len(picked) >= 3 or value < best[0] - (0.25 if kind == "any" else 0.12) or (fits and not fits(text)):
            break
        if passage.source_id != best[3].source_id and value < best[0] - 0.05:
            continue
        if not any(text in e.text or e.text in text for e in picked):
            picked.append(Evidence(shorten(text, 400), passage, round(value, 3)))
    if kind == "any" and len(picked) == 1:  # "how" and "what happens" answers often continue in the next sentence
        order = [t for t, p in units if p is best[3]]
        at = order.index(best[2])
        if at + 1 < len(order):
            picked.append(Evidence(shorten(order[at + 1], 400), best[3], round(best[0], 3)))
    return Answer(True, " ".join(e.text for e in picked), picked, kind)
