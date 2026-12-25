"""Text cleaning, sentence splitting and chunking. All functions keep or return character offsets."""
import re
import unicodedata
from dataclasses import dataclass

_INVISIBLE = re.compile(r"[\u200b-\u200f\u202a-\u202e\u2060-\u2069\ufeff\u00ad]")
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
BULLET = re.compile(r"^\s*(?:[-*•▪◦●‣–]|\(?\d{1,2}[.)]|\(?[a-z][.)])\s+")
_ABBREV = re.compile(
    r"(?:\b(?:mr|mrs|ms|dr|prof|sr|jr|st|no|nos|vs|etc|rs|dept|approx|fig|inc|ltd|co|e\.g|i\.e|a\.m|p\.m|"
    r"jan|feb|mar|apr|jun|jul|aug|sep|sept|oct|nov|dec)|\b[A-Z])\.$", re.I)


MAX_SENTENCE = 1500


@dataclass(frozen=True)
class Span:
    start: int
    end: int
    text: str


def clean_text(text: str) -> str:
    """Normalise unicode, strip control characters and re-join lines wrapped by PDFs."""
    text = unicodedata.normalize("NFC", text.replace("\r\n", "\n").replace("\r", "\n"))
    text = _CONTROL.sub("", _INVISIBLE.sub("", text)).replace("\u00a0", " ").replace("\u202f", " ")
    lines = [re.sub(r"[ \t]+", " ", line).strip() for line in text.split("\n")]
    out: list[str] = []
    for line in lines:
        prev = out[-1] if out else ""
        wrapped = (
            prev and line and not BULLET.match(line) and not re.search(r"[.!?:;]$", prev)
            and (line[0].islower() or (len(prev) > 60 and not re.match(r"[\w /]{2,30}:", line)))
        )
        # "Rs." at the end of a line belongs to the number that starts the next one
        wrapped = wrapped or bool(prev and re.search(r"(?:\b(?:rs\.?|inr|usd)|[₹$€£])$", prev, re.I) and line[:1].isdigit())
        if wrapped:
            out[-1] = prev[:-1] + line if re.search(r"[a-z]-$", prev) and line[0].islower() else f"{prev} {line}"
        else:
            out.append(line)
    return re.sub(r"\n{3,}", "\n\n", "\n".join(out)).strip()


def sentences(text: str, offset: int = 0) -> list[Span]:
    """Split on line breaks and sentence punctuation, leaving abbreviations and initials alone."""
    spans: list[Span] = []

    def add(start: int, end: int) -> None:
        raw = text[start:end]
        bullet = BULLET.match(raw)
        start += bullet.end() if bullet else len(raw) - len(raw.lstrip())
        while end - start > MAX_SENTENCE:  # unpunctuated runs would make later pattern matching slow
            cut = text.rfind(" ", start + 1, start + MAX_SENTENCE)
            cut = cut if cut > start else start + MAX_SENTENCE
            if re.search(r"\w", text[start:cut]):
                piece = text[start:cut].rstrip()
                spans.append(Span(offset + start, offset + start + len(piece), piece))
            start = cut + (len(text[cut:end]) - len(text[cut:end].lstrip()))
        body = text[start:end].rstrip()
        if re.search(r"\w", body):
            spans.append(Span(offset + start, offset + start + len(body), body))

    for line in re.finditer(r"[^\n]+", text):
        start = line.start()
        for stop in re.finditer(r"[.!?]+[\"')\]]*(?=\s+\S)", line.group()):
            end = line.start() + stop.end()
            following = text[end:].lstrip()[:1]
            token = text[start:end].rsplit(None, 1)[-1]
            if _ABBREV.search(token) and not (
                re.search(r"[ap]\.m\.$", token, re.I) and following.isupper()
            ):
                continue
            if following.islower() and stop.group() == ".":
                continue
            add(start, end)
            start = end
        add(start, line.end())
    return spans


def chunk(text: str, target: int = 420, overlap: int = 1) -> list[Span]:
    """Group whole sentences into passages of about `target` characters with sentence overlap."""
    parts = sentences(text)
    chunks: list[Span] = []
    i = 0
    while i < len(parts):
        j = i
        while j + 1 < len(parts) and parts[j + 1].end - parts[i].start <= target:
            j += 1
        start, end = parts[i].start, parts[j].end
        for piece in range(start, end, 1500):  # a single runaway sentence is cut
            stop = min(piece + 1500, end)
            chunks.append(Span(piece, stop, text[piece:stop]))
        if j + 1 >= len(parts):
            break
        i = max(j + 1 - overlap, i + 1)
    return chunks


def shorten(text: str, limit: int) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1].rsplit(" ", 1)[0].rstrip(",;:") + "…"
