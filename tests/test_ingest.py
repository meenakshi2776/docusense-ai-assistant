import zipfile
from io import BytesIO

import pytest

from app.ingest import ImportProblem, documents, email_import, whatsapp
from app.nlp.preprocess import clean_text, sentences

from . import files


def read(name, data):
    ext = documents.validate(name, data, documents.DOCUMENT_TYPES)
    return documents.extract(ext, data)


@pytest.mark.parametrize("name,data", [
    ("a.pdf", files.pdf()), ("a.docx", files.docx()), ("a.txt", files.NOTICE.encode()), ("utf16.txt", files.NOTICE.encode("utf-16")),
])
def test_text_formats(name, data):
    result = read(name, data)
    assert "15 March 2031" in result.text and "1,250" in result.text
    assert result.ocr_pages == 0


def test_ocr_reads_images_and_scanned_pdfs():
    image, scan = read("a.png", files.png()), read("scan.pdf", files.scanned_pdf())
    assert "15 March 2031" in image.text and image.notes
    assert "15 March 2031" in scan.text and scan.ocr_pages == 1


def test_docx_tables_keep_label_and_value():
    assert "Fee: Rs. 500" in read("t.docx", files.docx("Exam details below", table=[["Fee", "Rs. 500"], ["Room", "204"]])).text


def test_pages_are_tracked():
    result = read("a.pdf", files.pdf(pages=3))
    assert result.page_count == 3
    assert result.page_at(result.text.index("Page number 3")) == 3


@pytest.mark.parametrize("name,data,message", [
    ("a.exe", b"MZ", "isn't supported"), ("a.pdf", b"", "empty"), ("a.pdf", b"not a pdf at all", "doesn't match"),
    ("a.png", files.pdf(), "doesn't match"), ("a.pdf", b"%PDF-1.7 broken", "can't be opened|no pages"),
    ("a.pdf", files.pdf(password="x"), "password"), ("a.docx", b"PK\x03\x04garbage", "damaged"),
    ("a.png", files.png()[:300], "damaged"), ("a.pdf", files.pdf(text=" "), "No readable text"),
])
def test_bad_files_explain_themselves(name, data, message):
    with pytest.raises(ImportProblem, match=message):
        read(name, data)


def test_oversized_file(cfg):
    cfg(max_upload_mb=1)
    with pytest.raises(ImportProblem, match="1 MB limit"):
        documents.validate("big.txt", b"a" * (1024 * 1024 + 1), documents.DOCUMENT_TYPES)


def test_docx_zip_bomb(monkeypatch):
    monkeypatch.setattr(documents, "MAX_UNZIPPED", 1000)
    out = BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("word/document.xml", "0" * 100_000)
    with pytest.raises(ImportProblem, match="unsafe size"):
        documents.extract(".docx", out.getvalue())


def test_filenames_lose_paths():
    assert documents.safe_filename("../../etc/passwd") == "passwd"
    assert documents.safe_filename("C:\\x\\a<b>.pdf") == "a_b_.pdf"


ANDROID = "25/12/26, 9:05 am - Messages are end-to-end encrypted.\n25/12/26, 9:06 am - Asha: Hello\nsecond line\n26/12/26, 10:15 pm - Ravi K: See: page 4\n26/12/26, 10:16 pm - Ravi K: <Media omitted>"
IOS = "[25/12/26, 9:05:11 AM] Asha: Hello\n\u200e[25/12/26, 9:06:02\u202fPM] Ravi K: \u200eimage omitted\n[26/12/26, 9:07:00 PM] Ravi K: Ok"


def test_whatsapp_android():
    chat = whatsapp.parse(ANDROID)
    assert [m.sender for m in chat.messages] == ["Asha", "Ravi K"]
    assert chat.messages[0].body == "Hello\nsecond line"
    assert chat.messages[1].body == "See: page 4"
    assert chat.messages[1].sent_at.isoformat() == "2026-12-26T22:15:00+05:30"
    assert (chat.system_count, chat.media_count) == (1, 1)


def test_whatsapp_ios():
    chat = whatsapp.parse(IOS)
    assert len(chat.messages) == 2 and chat.media_count == 1
    assert chat.messages[1].sent_at.hour == 21


def test_whatsapp_month_first_is_detected():
    chat = whatsapp.parse("12/25/26, 21:05 - Asha: Hi\n12/26/26, 21:06 - Ravi: Yo")
    assert chat.messages[0].sent_at.month == 12 and chat.messages[0].sent_at.day == 25


def test_whatsapp_ambiguous_order_is_reported():
    assert any("two ways" in n for n in whatsapp.parse("05/06/26, 21:05 - Asha: Hi there").notes)


def test_whatsapp_rejects_other_text():
    with pytest.raises(ImportProblem, match="Export chat"):
        whatsapp.parse("Just a normal text file.\nNothing here.")


def test_email_plain_and_html():
    plain = email_import.parse_eml(files.eml("Send the form by tomorrow."))
    assert plain.subject == "Hello" and plain.sent_at.day == 3 and "tomorrow" in plain.body
    html = email_import.parse_eml(files.eml("<style>x{}</style><p>Pay <b>Rs. 50</b></p><script>steal()</script><ul><li>One</li></ul>", html=True))
    assert "Pay Rs. 50" in html.body and "steal" not in html.body and "x{}" not in html.body


def test_email_drops_quoted_history():
    mail = email_import.parse_eml(files.eml("Here is the new plan for our meeting next week.\n\nOn Mon, 1 Mar 2031 at 10:00, Ravi wrote:\n> old deadline 2 March"))
    assert "old deadline" not in mail.body and mail.notes


def test_pasted_email_headers():
    mail = email_import.parse_pasted("From: Ravi <r@x.example>\nSubject: Fees\nDate: 3 March 2031 10:00\n\nPlease pay the fees soon.")
    assert (mail.subject, mail.sender) == ("Fees", "Ravi <r@x.example>") and mail.sent_at.year == 2031 and mail.body.startswith("Please")


def test_email_without_headers_is_rejected():
    with pytest.raises(ImportProblem):
        email_import.parse_eml(b"\x00\x01 nonsense")


def test_wrapped_lines_rejoin_and_offsets_hold():
    text = clean_text("The last date to submit the completed application form at the\ndepartment office is Friday.\n- One\n- Two")
    assert "at the department office" in text
    for span in sentences(text):
        assert text[span.start:span.end] == span.text


def test_abbreviations_do_not_split():
    assert len(sentences("Meet Dr. Rao at 10 a.m. on Monday. Pay Rs. 500.")) == 2
