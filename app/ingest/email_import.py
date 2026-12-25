"""Parsing .eml files and pasted email text."""
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from email import message_from_bytes, policy
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser

from ..nlp.preprocess import clean_text
from . import ImportProblem

_QUOTE = re.compile(
    r"^(?:On .{5,120} wrote:|-{2,} ?(?:Original|Forwarded) Message ?-{2,}|_{10,})\s*$", re.M | re.I)


@dataclass
class ParsedEmail:
    subject: str
    sender: str
    recipients: str
    sent_at: datetime | None
    body: str
    message_id: str | None = None
    attachments: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


class _HtmlText(HTMLParser):
    BLOCKS = {"p", "div", "br", "tr", "li", "h1", "h2", "h3", "h4", "table", "ul", "ol", "blockquote"}
    SKIP = {"script", "style", "head", "title", "template"}

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.skipping = 0

    def handle_starttag(self, tag, attrs):
        if tag in self.SKIP:
            self.skipping += 1
        elif tag in self.BLOCKS:
            self.parts.append("\n- " if tag == "li" else "\n")
        elif tag == "td":
            self.parts.append(" ")

    def handle_endtag(self, tag):
        if tag in self.SKIP:
            self.skipping = max(0, self.skipping - 1)
        elif tag in self.BLOCKS and tag != "br":
            self.parts.append("\n")

    def handle_data(self, data):
        if not self.skipping:
            self.parts.append(re.sub(r"\s+", " ", data))


def html_to_text(html: str) -> str:
    parser = _HtmlText()
    parser.feed(html)
    parser.close()
    return "".join(parser.parts)


def _trim_quoted(body: str, notes: list[str]) -> str:
    match = _QUOTE.search(body)
    if match and len(body[: match.start()].strip()) > 40:
        notes.append("Earlier messages quoted below the newest one were left out.")
        return body[: match.start()].strip()
    return body


def _sent_at(value) -> datetime | None:
    try:
        parsed = parsedate_to_datetime(str(value))
    except (TypeError, ValueError, IndexError):
        return None
    return parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed


def parse_eml(data: bytes) -> ParsedEmail:
    try:
        msg = message_from_bytes(data, policy=policy.default)
        subject = str(msg["subject"] or "").strip()
        sender = str(msg["from"] or "").strip()
        recipients = str(msg["to"] or "").strip()
        part = msg.get_body(preferencelist=("plain", "html"))
        body = ""
        if part is not None:
            body = part.get_content()
            if part.get_content_type() == "text/html":
                body = html_to_text(body)
        attachments = [a.get_filename() or "unnamed" for a in msg.iter_attachments()]
    except Exception as exc:
        raise ImportProblem("This email file is damaged and can't be read.") from exc
    if not (subject or sender):
        raise ImportProblem("This file has no email headers. Save the message as .eml and try again.")
    notes: list[str] = []
    if attachments:
        shown = ", ".join(attachments[:5])
        notes.append(f"Attachments are not read from email files. Upload them as documents: {shown}.")
    body = _trim_quoted(clean_text(body), notes)
    if not body and not subject:
        raise ImportProblem("This email has no text.")
    return ParsedEmail(subject or "(no subject)", sender, recipients, _sent_at(msg["date"]) if msg["date"] else None,
                       body, str(msg["message-id"] or "") or None, attachments, notes)


def parse_pasted(text: str) -> ParsedEmail:
    """Read From/To/Subject/Date lines when they lead the pasted text; otherwise treat it all as body."""
    text = text.replace("\r\n", "\n").strip()
    headers: dict[str, str] = {}
    lines = text.split("\n")
    used = 0
    for index, line in enumerate(lines[:12]):
        match = re.match(r"^\s*\*?(from|to|cc|subject|date|sent)\*?\s*:\s*(.+)$", line, re.I)
        if match:
            headers[match[1].lower()] = match[2].strip()
            used = index + 1
        elif line.strip() and headers:
            break
        elif line.strip():
            break
    body = clean_text("\n".join(lines[used:]) if headers else text)
    if len(body) < 10:
        raise ImportProblem("Paste the full text of the email, including its body.")
    notes: list[str] = []
    sent = None
    if raw_date := headers.get("date") or headers.get("sent"):
        import dateparser

        sent = _sent_at(raw_date) or dateparser.parse(
            re.sub(r"\bat\b", "", raw_date), settings={"DATE_ORDER": "DMY", "RETURN_AS_TIMEZONE_AWARE": True})
        if sent is None:
            notes.append("The email's date line couldn't be read.")
    return ParsedEmail(headers.get("subject", ""), headers.get("from", ""), headers.get("to", ""), sent,
                       _trim_quoted(body, notes), notes=notes)
