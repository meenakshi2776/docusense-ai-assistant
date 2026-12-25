import time
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import numpy as np
import pytest

from app.nlp import chat, classify, extract, priority, qa, summarize
from app.nlp.dates import find_dates
from app.nlp.embeddings import embed
from app.nlp.preprocess import clean_text

TZ = ZoneInfo("Asia/Kolkata")
REF = datetime(2026, 12, 25, 9, 0, tzinfo=TZ)  # a Friday


def one(text, **kw):
    found = find_dates(text, REF, **kw)
    assert len(found) == 1, found
    return found[0]


@pytest.mark.parametrize("text,day,clock", [
    ("on 28 December at 10 AM", date(2026, 12, 28), "10:00"), ("Jan 5th, 2027, 2 to 4 PM", date(2027, 1, 5), "14:00"),
    ("26th January 2027 (Tuesday)", date(2027, 1, 26), None), ("on 2027-02-03 at 14:30", date(2027, 2, 3), "14:30"),
    ("by 31/12/2026", date(2026, 12, 31), None), ("tomorrow at noon", date(2026, 12, 26), "12:00"),
    ("day after tomorrow", date(2026, 12, 27), None), ("within 48 hours", date(2026, 12, 27), "09:00"),
    ("in 3 working days", date(2026, 12, 30), None), ("this Monday, 11-1 PM", date(2026, 12, 28), "11:00"),
    ("by end of day Monday", date(2026, 12, 28), None), ("30 days from the invoice date of 1 December 2026", date(2026, 12, 31), None),
])
def test_clear_dates(text, day, clock):
    hit = one(text)
    assert hit.day == day and (hit.clock.strftime("%H:%M") if hit.clock else None) == clock
    assert not hit.needs_confirmation


@pytest.mark.parametrize("text,reason", [
    ("due 05/06/2027", "Could be"), ("next Monday", "could be"), ("on Tuesday, 28 December 2026", "is a Monday"),
    ("by the 28th", "Only the day"), ("on 15 December", "already passed"), ("sometime next week", "not an exact day"), ("by Friday", "same day"),
])
def test_ambiguous_dates_ask(text, reason):
    hit = one(text)
    assert hit.needs_confirmation and reason in hit.note


def test_relative_date_without_reference_asks():
    assert one("submit by tomorrow", ref_known=False).needs_confirmation


def test_month_first_setting():
    assert one("due 05/06/2027", order="MDY").day == date(2027, 5, 6)


@pytest.mark.parametrize("text", ["you may 3 times", "version 3.10.12", "call 98765 43210", "Room 12/3", "30 February 2027", ""])
def test_things_that_are_not_dates(text):
    assert find_dates(text, REF) == []


def facts(result, kind):
    return [f for f in result.facts if f.kind == kind]


def test_example_from_the_brief():
    r = extract.extract_segment(
        "Dear students, the technical assessment is scheduled for 28 December at 10 AM. Registration closes on 26 December. "
        "Bring your updated resume and college ID.", REF)
    event, deadline = facts(r, "event")[0], facts(r, "deadline")[0]
    assert (event.value, event.when.isoformat()) == ("Technical assessment", "2026-12-28T10:00:00+05:30")
    assert deadline.when.date() == date(2026, 12, 26)
    assert [f.value for f in facts(r, "required_document")] == ["Updated resume", "College ID"]
    assert {t.title for t in r.tasks} == {"Attend technical assessment", "Complete registration"}


def test_every_fact_points_at_its_source():
    text = "Header line\nThe fee is ₹1,500. Apply by 5 January 2027 at https://x.example/apply or write to a@b.example."
    for f in extract.extract_segment(text, REF, offset=100).facts:
        assert 100 <= f.start < f.end <= 100 + len(text)
        if f.kind in ("amount", "contact"):
            assert text[f.start - 100:f.end - 100].startswith(f.value)


def test_past_events_and_receipts_create_no_tasks():
    for text in ("The exam was held on 12 December 2026.", "Thank you for your payment of Rs. 500 on 20 December 2026.", "The river is long and calm."):
        assert extract.extract_segment(text, REF).tasks == []


def test_postponed_event_uses_the_new_date():
    r = extract.extract_segment("The viva planned for 28 December stands postponed. The new date is 4 January 2027.", REF)
    assert [f.when.date() for f in facts(r, "event")] == [date(2027, 1, 4)]


def test_amount_split_over_two_lines():
    r = extract.extract_segment(clean_text("ELECTRICITY BILL Amount payable: Rs.\n2,340.\nPlease keep this copy.\nDue date: 15 March 2031."), REF)
    assert [(t.title, t.description) for t in r.tasks if t.due] == [("Pay the electricity bill", "Amount: Rs. 2,340")]


def test_compound_event_names_stay_whole():
    r = extract.extract_segment("The review meeting is on 28 December at 3 PM.", REF)
    assert [t.title for t in r.tasks] == ["Attend review meeting"]


def test_window_closes_on_second_date():
    r = extract.extract_segment("Students must report to the office between 28 December and 30 December 2026.", REF)
    assert [f.when.date() for f in facts(r, "deadline")] == [date(2026, 12, 30)]


def test_conditional_sentences_are_not_tasks():
    assert extract.extract_segment("If you have questions, please contact the desk.", REF).tasks == []


def test_people_and_organisations():
    r = extract.extract_segment("Dear Priya Sharma,\nWelcome to Quillstack Technologies in Hyderabad.\nRegards,\nAnita Rao", REF)
    assert "Priya Sharma" in {f.value for f in facts(r, "person")}
    assert "Quillstack Technologies" in {f.value for f in facts(r, "organisation")}


def test_priority_explains_itself():
    now = REF
    soon = priority.score("Pay the bill or supply will be disconnected", now, due=now + timedelta(days=1), kind="payment")
    late = priority.score("Pay the bill", now, due=now + timedelta(days=40), kind="payment")
    assert soon.level == "critical" and late.level in ("normal", "info") and soon.score > late.score
    assert soon.score == sum(soon.factors.values()) and any("consequence" in r for r in soon.reasons)


def test_urgent_word_alone_is_not_high():
    assert priority.score("URGENT!!! urgent mandatory rs. 5 please read", REF).level in ("normal", "info")


def test_passed_event_is_not_overdue():
    assert "deadline" not in priority.score("Interview", REF, due=REF - timedelta(hours=3), kind="event", event_type="interview").factors


def test_embeddings_are_normalised_and_meaningful():
    v = embed(["The deadline is Friday", "Submit it by Friday", "The cat sat in the sun"])
    assert v.shape == (3, 384) and np.allclose(np.linalg.norm(v, axis=1), 1, atol=1e-4)
    assert v[0] @ v[1] > v[0] @ v[2] + 0.2


def test_classifier():
    assert classify.classify("Your electricity bill of Rs. 900 is due. Pay online to avoid a late fee.")[0] == "payment"
    assert classify.classify("You are shortlisted for the interview for the software engineer role.")[0] == "job"


def test_summary_is_copied_from_the_text_and_keeps_the_deadline():
    filler = " ".join(f"The garden near gate {n} was tidied by volunteers during the spring." for n in range(12))
    text = f"{filler} The last date to pay the fee of Rs. 900 is 5 January 2027. {filler}"
    dates = [(h.start, h.end) for h in find_dates(text, REF)]
    summary = summarize.summarize(text, dates=dates)
    assert "5 January 2027" in summary and len(summary) < 530
    assert all(part.strip(" .…") in text for part in summary.split(". "))


def lines(*rows):
    return [chat.ChatLine(s, REF + timedelta(minutes=i), body, i * 200) for i, (s, body) in enumerate(rows)]


def test_chat_assigns_work_to_the_right_person():
    r = chat.analyse(lines(("Rahul", "Asha, please send the test results by tomorrow"), ("Rahul", "Sara, please book the seminar hall by tomorrow"),
                           ("Asha Rao", "I'll upload the slides on Sunday")), ["Asha Rao"])
    titles = {t.title for t in r.tasks}
    assert "Send test results" in titles and "Upload the slides" in titles
    assert not any("seminar hall" in t for t in titles)
    assert any(f.label == "Asked of Sara" for f in r.facts)


def test_chat_decisions_and_open_questions():
    r = chat.analyse(lines(("A One", "We decided to use the blue theme"), ("B Two", "Does the report need a printed copy?"),
                           ("A One", "Lunch was great today"), ("B Two", "What time is the meeting tomorrow?"), ("A One", "at 5 pm")), [])
    assert [f.value for f in r.facts if f.kind == "decision"] == ["We decided to use the blue theme"]
    assert [f.value for f in r.facts if f.kind == "question"] == ["Does the report need a printed copy?"]


@pytest.fixture(scope="module")
def retriever():
    texts = {
        "scholarship": "The Lakeside scholarship is open to students with a CGPA above 8. The last date to apply is 6 January 2027. Selected students receive Rs. 40,000.",
        "interview": "Your interview with Zenlytics is on 29 December 2026 at 11 AM. Bring your resume and a photo ID.",
        "garden": "The garden behind the library opens at sunrise. Roses bloom in winter.",
    }
    return qa.Retriever([qa.Passage(t, k, k) for k, t in texts.items()])


@pytest.mark.parametrize("question,source,expected", [
    ("What is the last date to apply for the scholarship?", "scholarship", "6 January 2027"), ("How much do scholarship students receive?", "scholarship", "40,000"),
    ("What should I bring to the interview?", "interview", "resume"), ("When is the Zenlytics interview?", "interview", "29 December"),
])
def test_answers_are_grounded(retriever, question, source, expected):
    a = qa.answer(question, retriever)
    assert a.found and expected in a.text and a.evidence[0].passage.source_id == source
    assert all(e.text in e.passage.text for e in a.evidence)


@pytest.mark.parametrize("question", ["What is the wifi password?", "What is the salary at Zenlytics?", "When is the Brindle deadline?", "What is the phone number for the scholarship?"])
def test_missing_answers_are_refused(retriever, question):
    assert not qa.answer(question, retriever).found


@pytest.mark.parametrize("method", ["bm25", "dense", "hybrid"])
def test_retrieval_methods(retriever, method):
    assert retriever.search("scholarship amount for students", 1, method)[0][0].source_id == "scholarship"


@pytest.mark.parametrize("text", ["(" * 60_000, "5 Jan " * 10_000, "1 " * 50_000, "please bring " + "id, " * 20_000, "A" * 150_000, "The fee is due on 5 January 2027. " * 5_000])
def test_hostile_or_huge_text_stays_fast(text):
    started = time.perf_counter()
    extract.extract_segment(text, REF)
    summarize.summarize(text)
    assert time.perf_counter() - started < 15


def test_long_documents_keep_exact_offsets():
    text = "\n".join(f"Paragraph {n} is ordinary." for n in range(600)) + "\nThe deadline is 5 January 2027."
    [f] = facts(extract.extract_segment(text, REF), "deadline")
    assert text[f.start:f.end] == "5 January 2027"
