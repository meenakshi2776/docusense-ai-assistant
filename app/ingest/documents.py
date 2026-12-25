"""Text extraction from PDF, DOCX, TXT and images, with OCR for scanned pages."""
import io
import re
import zipfile
from dataclasses import dataclass, field
from pathlib import PurePath

import pymupdf
import pytesseract
from docx import Document as Docx
from PIL import Image, ImageOps

from ..config import get_settings
from ..nlp.preprocess import clean_text
from . import ImportProblem

Image.MAX_IMAGE_PIXELS = 50_000_000
MEDIA_TYPES = {
    ".pdf": "application/pdf",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".txt": "text/plain", ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
    ".eml": "message/rfc822",
}
DOCUMENT_TYPES = {".pdf", ".docx", ".txt", ".png", ".jpg", ".jpeg"}
MAX_UNZIPPED = 100 * 1024 * 1024


@dataclass
class Extracted:
    text: str
    page_starts: list[int] = field(default_factory=lambda: [0])
    page_count: int | None = None
    ocr_pages: int = 0
    notes: list[str] = field(default_factory=list)

    def page_at(self, position: int) -> int | None:
        if self.page_count is None:
            return None
        return max(1, sum(1 for s in self.page_starts if s <= position))


def safe_filename(name: str) -> str:
    name = PurePath((name or "").replace("\\", "/")).name
    name = re.sub(r"[\x00-\x1f<>:\"|?*]", "_", name).strip(". ")
    return name[-200:] or "untitled"


def validate(filename: str, data: bytes, allowed: set[str]) -> str:
    """Check extension, size and that the content matches the extension. Returns the extension."""
    ext = PurePath(filename).suffix.lower()
    if ext not in allowed:
        names = ", ".join(sorted(e[1:].upper() for e in allowed))
        raise ImportProblem(f"{filename}: this file type isn't supported here. Use {names}.")
    if not data:
        raise ImportProblem(f"{filename}: the file is empty.")
    limit = get_settings().max_upload_mb
    if len(data) > limit * 1024 * 1024:
        raise ImportProblem(f"{filename}: the file is larger than the {limit} MB limit.")
    signature_ok = {
        ".pdf": b"%PDF-" in data[:1024],
        ".docx": data[:4] == b"PK\x03\x04",
        ".png": data[:8] == b"\x89PNG\r\n\x1a\n",
        ".jpg": data[:3] == b"\xff\xd8\xff",
        ".jpeg": data[:3] == b"\xff\xd8\xff",
        ".txt": b"\x00" not in data[:4096] or data[:2] in (b"\xff\xfe", b"\xfe\xff"),
    }.get(ext, True)
    if not signature_ok:
        raise ImportProblem(f"{filename}: the content doesn't match a {ext[1:].upper()} file. It may be corrupted or renamed.")
    return ext


def decode_text(data: bytes) -> str:
    if data[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return data.decode("utf-16", errors="replace")
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return data.decode("cp1252", errors="replace")


def ocr(image: Image.Image) -> str:
    image = ImageOps.exif_transpose(image).convert("L")
    if image.width < 1000:  # Tesseract needs roughly 20px tall characters
        scale = min(3, 1600 / image.width)
        image = image.resize((int(image.width * scale), int(image.height * scale)), Image.LANCZOS)
    elif max(image.size) > 3500:
        image.thumbnail((3500, 3500), Image.LANCZOS)
    try:
        return pytesseract.image_to_string(ImageOps.autocontrast(image), config="--psm 6", timeout=150)
    except pytesseract.TesseractNotFoundError as exc:
        raise ImportProblem("Text recognition isn't installed on this server, so scans and images can't be read.") from exc
    except RuntimeError as exc:
        raise ImportProblem("Reading the text in this image took too long. Try a smaller or clearer image.") from exc


def _join_pages(pages: list[str], **kwargs) -> Extracted:
    text, starts = "", []
    for page in pages:
        page = clean_text(page)
        if text and page:
            text += "\n\n"
        starts.append(len(text))
        text += page
    return Extracted(text=text, page_starts=starts, page_count=len(pages), **kwargs)


def _pdf(data: bytes) -> Extracted:
    cfg = get_settings()
    try:
        doc = pymupdf.open(stream=data, filetype="pdf")
    except Exception as exc:
        raise ImportProblem("This PDF is damaged and can't be opened.") from exc
    with doc:
        if doc.needs_pass:
            raise ImportProblem("This PDF is password-protected. Remove the password and upload it again.")
        if doc.page_count == 0:
            raise ImportProblem("This PDF has no pages.")
        pages, notes, scanned, skipped = [], [], 0, 0
        for index in range(min(doc.page_count, cfg.max_pdf_pages)):
            try:
                page = doc.load_page(index)
                text = page.get_text("text", sort=True)
                if len(text.strip()) < 25 and (page.get_images() or page.get_drawings()):
                    if scanned < cfg.max_ocr_pages:
                        zoom = min(200 / 72, 3000 / max(page.rect.width, page.rect.height, 1))
                        pix = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), colorspace=pymupdf.csGRAY)
                        text = ocr(Image.frombytes("L", (pix.width, pix.height), pix.samples))
                        scanned += 1
                    else:
                        skipped += 1
            except ImportProblem:
                raise
            except Exception:
                text = ""
                notes.append(f"Page {index + 1} couldn't be read.")
            pages.append(text)
        if doc.page_count > cfg.max_pdf_pages:
            notes.append(f"Only the first {cfg.max_pdf_pages} of {doc.page_count} pages were read.")
        if skipped:
            notes.append(f"{skipped} scanned pages beyond the {cfg.max_ocr_pages}-page recognition limit were skipped.")
        if scanned:
            notes.append(f"Text on {scanned} scanned page{'s' * (scanned > 1)} was recognised from the image; check names and numbers.")
        return _join_pages(pages, ocr_pages=scanned, notes=notes)


def _docx(data: bytes) -> Extracted:
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            if sum(i.file_size for i in archive.infolist()) > MAX_UNZIPPED:
                raise ImportProblem("This Word file expands to an unsafe size and was not opened.")
        doc = Docx(io.BytesIO(data))
        lines = []
        for block in doc.iter_inner_content():
            if hasattr(block, "rows"):
                for row in block.rows:
                    cells = list(dict.fromkeys(c.text.strip() for c in row.cells if c.text.strip()))
                    lines.append(": ".join(cells) if len(cells) == 2 else " | ".join(cells))
            else:
                bullet = "- " if (block.style is not None and "List" in (block.style.name or "")) else ""
                lines.append(bullet + block.text)
    except ImportProblem:
        raise
    except Exception as exc:
        raise ImportProblem("This Word file is damaged or password-protected and can't be opened.") from exc
    return Extracted(text=clean_text("\n".join(lines)))


def _image(data: bytes) -> Extracted:
    try:
        image = Image.open(io.BytesIO(data), formats=["PNG", "JPEG"])
        image.load()
    except (Image.DecompressionBombError, Image.DecompressionBombWarning) as exc:
        raise ImportProblem("This image is too large to process safely.") from exc
    except Exception as exc:
        raise ImportProblem("This image is damaged and can't be opened.") from exc
    return Extracted(text=clean_text(ocr(image)), ocr_pages=1,
                     notes=["Text was recognised from the image; check names and numbers."])


def extract(ext: str, data: bytes) -> Extracted:
    if ext == ".pdf":
        result = _pdf(data)
    elif ext == ".docx":
        result = _docx(data)
    elif ext == ".txt":
        result = Extracted(text=clean_text(decode_text(data)))
    else:
        result = _image(data)
    if len(re.findall(r"\w", result.text)) < 10:
        raise ImportProblem("No readable text was found. If this is a photo or scan, try a sharper, straighter image.")
    limit = get_settings().max_text_chars
    if len(result.text) > limit:
        result.text = result.text[:limit]
        result.notes.append(f"Only the first {limit:,} characters were analysed.")
    return result


def render_preview(data: bytes, page: int) -> bytes:
    """Render one PDF page to PNG so the browser never opens the untrusted file itself."""
    with pymupdf.open(stream=data, filetype="pdf") as doc:
        if not 0 <= page < doc.page_count:
            raise IndexError(page)
        sheet = doc.load_page(page)
        zoom = min(1.6, 1600 / max(sheet.rect.width, sheet.rect.height, 1))
        return sheet.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom)).tobytes("png")
