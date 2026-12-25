"""Extractive summaries: every sentence is copied from the source, so nothing can be invented."""
import re
from collections import Counter

import numpy as np

from .embeddings import embed
from .extract import _AMOUNT, _DOC_HEAD, _find_action
from .preprocess import Span, sentences, shorten

_SKIP = re.compile(r"^(?:dear|hi|hello|hey|regards|thanks|thank you|sincerely|warm regards|best|yours|from|to|cc|subject|sent|ref)\b.{0,60}$|^page \d+", re.I)
_SALIENT = re.compile(
    r"\bdeadline\b|\blast date\b|\bdue\b|\bscheduled\b|\binterview\b|\bexam|\bmeeting\b|\beligib|\bmandatory\b|\brequired\b|\bvenue\b|"
    r"\bcloses?\b|\bpostponed\b|\brescheduled\b|\bcancelled\b|\bdecided\b|\bmust\b|\bfee\b", re.I)
_WORDS = re.compile(r"[a-z][a-z'-]{2,}")
_STOP = set(
    "the and for are was were with this that from have has had you your our will can all any not but its his her their they them been being "
    "which who what when where how about into than then there here also may must should would could please kindly dear regards thanks thank "
    "hello students student candidates sir madam per via etc more other only such these those each both during before after above below out "
    "use using one two new get got let see know need like just now today tomorrow yes okay well make made www scheduled date time january february march april june july august september october november december monday tuesday wednesday thursday friday saturday sunday venue http https com".split())


def lead(text: str, count: int = 3) -> str:
    """Baseline: the first few sentences."""
    return " ".join(s.text for s in sentences(text)[:count])


def summarize(text: str, max_sentences: int | None = None, dates: list[tuple[int, int]] = (), limit: int = 520) -> str:
    """Pick central, information-bearing and non-repeating sentences, then show them in source order."""
    spans = [s for s in sentences(text)[:220] if len(s.text.split()) >= 4 and not _SKIP.match(s.text)]
    max_sentences = max_sentences or (4 if len(text) > 1000 else 3)
    if not spans:
        return shorten(text, limit)
    if len(spans) <= max_sentences and sum(len(s.text) for s in spans) <= limit:
        return _join(spans)
    vectors = embed([s.text[:500] for s in spans])
    centre = vectors.mean(axis=0)
    centre /= max(float(np.linalg.norm(centre)), 1e-9)
    scores = 0.45 * (vectors @ centre)
    for i, s in enumerate(spans):
        scores[i] += 0.30 * any(s.start <= a < s.end for a, _ in dates)
        scores[i] += 0.12 * bool(_SALIENT.search(s.text)) + 0.10 * bool(_AMOUNT.search(s.text))
        scores[i] += 0.10 * bool(_find_action(s.text)) + 0.08 * bool(_DOC_HEAD.search(s.text)) + 0.10 / (1 + i)
        scores[i] -= 0.15 * (len(s.text) > 320)
    chosen: list[int] = []
    while len(chosen) < max_sentences:
        best, best_value = None, -9.0
        for i in range(len(spans)):
            if i in chosen:
                continue
            repeat = max((float(vectors[i] @ vectors[j]) for j in chosen), default=0.0)
            value = float(scores[i]) - 0.35 * max(repeat, 0.0)
            if value > best_value:
                best, best_value = i, value
        if best is None:
            break
        chosen.append(best)
    return shorten(_join([spans[i] for i in sorted(chosen)]), limit)


def _join(spans: list[Span]) -> str:
    return " ".join(s.text if re.search(r"[.!?…]$", s.text) else s.text.rstrip(":;,") + "." for s in spans)


def keywords(text: str, count: int = 6) -> list[str]:
    """Frequent terms, preferring two-word phrases that repeat."""
    words = _WORDS.findall(text.lower())
    singles = Counter(w for w in words if w not in _STOP)
    pairs = Counter(f"{a} {b}" for a, b in zip(words, words[1:], strict=False) if a not in _STOP and b not in _STOP)
    picked: list[str] = []
    for phrase, n in pairs.most_common(12):
        if n >= 2 and len(picked) < 3 and not any(set(phrase.split()) & set(p.split()) for p in picked):
            picked.append(phrase)
    for word, _ in singles.most_common(30):
        if len(picked) >= count:
            break
        if not any(word in p.split() for p in picked):
            picked.append(word)
    return picked
