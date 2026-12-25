"""Builds small real files for tests. All content is fictional."""
import io

import pymupdf
from docx import Document
from PIL import Image, ImageDraw, ImageFont

NOTICE = "Registration closes on 15 March 2031. Pay the fee of Rs. 1,250 at the office. Bring your college ID."


def pdf(text: str = NOTICE, password: str = "", pages: int = 1) -> bytes:
    doc = pymupdf.open()
    for i in range(pages):
        doc.new_page().insert_textbox((50, 50, 550, 750), text if i == 0 else f"Page number {i + 1} has other text.", fontsize=12)
    if password:
        return doc.tobytes(encryption=pymupdf.PDF_ENCRYPT_AES_256, user_pw=password, owner_pw=password)
    return doc.tobytes()


def png(text: str = NOTICE) -> bytes:
    image = Image.new("RGB", (1500, 420), "white")
    words, lines = text.split(), [""]
    for w in words:
        if len(lines[-1]) + len(w) > 48:
            lines.append("")
        lines[-1] += w + " "
    ImageDraw.Draw(image).multiline_text((50, 50), "\n".join(lines), fill="black", font=ImageFont.load_default(44), spacing=22)
    out = io.BytesIO()
    image.save(out, "PNG")
    return out.getvalue()


def scanned_pdf(text: str = NOTICE) -> bytes:
    doc = pymupdf.open()
    doc.new_page(width=600, height=200).insert_image((0, 0, 600, 168), stream=png(text))
    return doc.tobytes()


def docx(*paragraphs: str, table: list[list[str]] | None = None) -> bytes:
    doc = Document()
    for p in paragraphs or (NOTICE,):
        doc.add_paragraph(p)
    if table:
        grid = doc.add_table(rows=0, cols=len(table[0]))
        for row in table:
            for cell, value in zip(grid.add_row().cells, row, strict=True):
                cell.text = value
    out = io.BytesIO()
    doc.save(out)
    return out.getvalue()


def eml(body: str, subject: str = "Hello", date: str = "Mon, 03 Mar 2031 10:00:00 +0530", html: bool = False, message_id: str = "<a@x.example>") -> bytes:
    kind = "html" if html else "plain"
    return (f"From: Leela <leela@asterline.example>\r\nTo: asha@example.com\r\nSubject: {subject}\r\nDate: {date}\r\nMessage-ID: {message_id}\r\n"
            f"MIME-Version: 1.0\r\nContent-Type: text/{kind}; charset=utf-8\r\n\r\n{body}").encode()
