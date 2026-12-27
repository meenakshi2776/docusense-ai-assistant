# DocuSense AI

**Never miss important information.** An assistant that reads documents, WhatsApp chat exports and emails, works out what matters, and turns it into tasks and timely reminders. Every fact is shown next to the sentence it came from.

[![Tests](https://github.com/meenakshi2776/docusense-ai-assistant/actions/workflows/tests.yml/badge.svg)](https://github.com/meenakshi2776/docusense-ai-assistant/actions/workflows/tests.yml)

**Live application:** https://docusense-ai-ezgv.onrender.com (choose *Open a guest workspace*, no sign-up needed). It runs on a free host that sleeps when unused, so the first visit can take about a minute. Please don't upload sensitive documents to it.

![Dashboard with a two-week strip, today's tasks and a date waiting for confirmation](docs/screenshots/dashboard.png)

*Screenshots use fictional example files.*

## The problem

A deadline can arrive as line 14 of a PDF, message 212 of a group chat or a photo of a noticeboard. People skim, and miss it. DocuSense answers seven questions about anything you give it: what is important, what do I need to do, by when, is a deadline close, what must I not miss, when should I be reminded, and where did this come from?

**Example.** From this notice:

> Dear students, the technical assessment is scheduled for 28 December at 10 AM. Registration closes on 26 December. Bring your updated resume and college ID.

it produces *Complete registration* (due 26 December) and *Attend technical assessment* (28 December, 10:00 AM; bring: updated resume, college ID), with reminders before each.

It is meant for students following college notices, job seekers tracking interviews, professionals pulling actions out of long threads, and anyone who would rather photograph a bill than remember it.

## What it does

| Area | Details |
| --- | --- |
| Documents | PDF, DOCX, TXT, PNG, JPG and scanned PDFs (OCR). Several at once, previews, exact and near-duplicate detection, clear errors for damaged, encrypted, oversized or renamed files |
| WhatsApp | Reads the `.txt` from WhatsApp's own *Export chat* (Android and iPhone). Finds participants, events, decisions, promises, requests and possibly unanswered questions, and separates your tasks from other people's |
| Email | `.eml` files and pasted text; optional read-only Gmail import |
| Extraction | Dates, times, deadlines, people, organisations, places, amounts, requirements, documents to bring, contacts and instructions, each with its source position |
| Ambiguity | "05/06/2027", "next Monday" or a weekday that doesn't match its date is **shown for confirmation**. No reminder is set on a guess |
| Priority | A 0 to 100 score built from named factors and explained on screen; you can override it |
| Tasks and reminders | Edit, complete, dismiss, custom reminders, overdue alerts, a daily digest, notification history |
| Ask your documents | Hybrid retrieval with quoted answers and links to the source. Says so when the answer isn't there. Works without any API key |
| Privacy | Content encrypted in the database (AES-256-GCM), accounts isolated from each other, password reset by email, guest workspaces that expire, export, delete everything |

<table><tr>
<td><img src="docs/screenshots/item.png" alt="An imported interview letter with its tasks and priority explanation"></td>
<td><img src="docs/screenshots/information.png" alt="Deadlines listed with the highlighted phrase each came from"></td></tr>
<tr><td><img src="docs/screenshots/ask.png" alt="Questions answered from documents, and one refused"></td>
<td><img src="docs/screenshots/inbox.png" alt="Unified inbox"></td></tr></table>

## Integration status

| Integration | Status |
| --- | --- |
| Document, WhatsApp export and email file import | Working |
| In-app notifications, digest, scheduler | Working |
| Email notifications over SMTP | Working; tested against a local mail server. Needs your provider's details |
| Email notifications over Brevo's HTTP API | Implemented and tested against a simulated API; not yet used with a live account |
| Calendar link (iCalendar feed) | Implemented; output is tested, not yet subscribed to from a live calendar service |
| Gmail import (OAuth, read-only) | Implemented and tested against a simulated Google; **not yet authorised or tested with a live account** |
| WhatsApp Business notifications | Implemented and tested against a simulated API; **not yet tested with a live account** |
| External LLM for wording answers | Optional, off by default; tested against a simulated API |

Chat exports and email files are snapshots, not live connections. DocuSense cannot read a personal WhatsApp account and does not try to.

## Architecture

```mermaid
flowchart LR
    subgraph Inputs
        A[Documents and photos]
        B[WhatsApp export]
        C[Email file, text or Gmail]
    end
    A & B & C --> V[Validate and parse<br/>PyMuPDF, python-docx, Tesseract]
    V --> N[Analyse<br/>dates, facts, tasks, category,<br/>priority, summary]
    V --> E[Chunk and embed<br/>MiniLM on ONNX Runtime]
    N --> D[(SQLite or PostgreSQL)]
    E --> D
    D --> W[FastAPI<br/>pages and JSON API]
    D --> Q[FAISS + BM25<br/>grounded answers]
    Q --> W
    S[Scheduler<br/>in-process or external] --> D
    S --> M[In-app, email,<br/>WhatsApp Business]
```

**Stack:** Python 3.13, FastAPI, Pydantic, SQLAlchemy, Alembic, Jinja2 with plain CSS and JavaScript, spaCy, all-MiniLM-L6-v2 on ONNX Runtime, FAISS, Tesseract, APScheduler, pytest. The brief suggested Streamlit; a server-rendered interface was chosen instead because accounts, sessions and private file access need request-level control. More in [docs/architecture.md](docs/architecture.md).

## Results

Measured by [`scripts/evaluate.py`](scripts/evaluate.py) on 22 **synthetic** held-out texts written after tuning stopped. The sets are small and were written by the same process as the system, so treat these as evidence that the approach works and as a regression check, not as real-world accuracy. Method, earlier results and limits: [docs/nlp_pipeline.md](docs/nlp_pipeline.md).

| Task | DocuSense | Baseline |
| --- | --- | --- |
| Deadlines, precision / recall | 1.00 / 1.00 | 0.57 / 0.62 (dateparser + keywords) |
| Events, precision / recall | 1.00 / 0.92 | 0.35 / 0.75 (dateparser + keywords) |
| Amounts, precision / recall | 1.00 / 1.00 | |
| Documents to bring, precision / recall | 1.00 / 0.50 | |
| Category, accuracy / macro F1 | 0.73 / 0.73 | 0.50 / 0.45 (keywords) |
| Priority, accuracy / macro F1 | 0.95 / 0.97 | 0.23 / 0.09 (keywords) |
| Answers correct when the text has one | 17 of 22 | |
| Refused when it doesn't | 3 of 5 | |
| Key dates and amounts kept in a summary of a long notice | 78% | 0% (first four sentences) |

## Run it locally

You need Python 3.13 and Tesseract (`sudo apt install tesseract-ocr`, `brew install tesseract`, or the [Windows installer](https://github.com/UB-Mannheim/tesseract/wiki)).

```bash
git clone https://github.com/meenakshi2776/docusense-ai-assistant.git
cd docusense-ai-assistant
python -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -r requirements.txt
alembic upgrade head               # creates docusense.db
uvicorn app.main:app
```

Open http://localhost:8000. No keys are needed. To add email, Gmail or other options, copy `.env.example` to `.env`; each setting is explained there and in [docs/integrations.md](docs/integrations.md).

With Docker and PostgreSQL: `SECRET_KEY=$(openssl rand -hex 32) docker compose up --build`

### Getting your chats and emails in

- **WhatsApp:** open the chat, then *More > Export chat* on Android or tap the chat name, then *Export chat* on iPhone. Choose **Without media**. Put your WhatsApp name in Settings so your tasks can be told apart.
- **Email:** in Gmail on a computer, open the message, then the three dots, then *Download message*, and upload the `.eml`. Or paste the text with its From, Subject and Date lines.

## Tests

```bash
pip install -r requirements-dev.txt
pytest                                                        # SQLite
TEST_DATABASE_URL=postgresql://user:pass@host/db pytest       # PostgreSQL (use an empty database)
python scripts/evaluate.py test
```

181 tests cover extraction, OCR, parsing, dates, priority, tasks, retrieval, reminders, delivery, encryption, password reset, isolation between users, deletion and hostile input. Email tests send through a real SMTP server on localhost. See [docs/testing.md](docs/testing.md).

## Deployment

The repository includes a `Dockerfile`, a Render blueprint and a workflow that triggers reminders on hosts that sleep. [docs/deployment.md](docs/deployment.md) covers a free setup with persistent storage. The [live application](https://docusense-ai-ezgv.onrender.com) runs this way on Render and Neon. The *Live check* workflow tests it end to end.

## Documentation

[Architecture](docs/architecture.md) · [Data sources](docs/data_sources.md) · [NLP pipeline](docs/nlp_pipeline.md) · [Integrations](docs/integrations.md) · [Database](docs/database.md) · [Testing](docs/testing.md) · [Privacy and security](docs/privacy.md) · [Deployment](docs/deployment.md)

## Limitations

- English only. Handwriting and poor photos are unreliable.
- Extraction rules cover common phrasings; unusual ones will be missed. Check the original for anything that matters.
- Answers are quoted sentences, not written prose, unless an external model is switched on. Two of five unanswerable test questions got an irrelevant quote instead of "not found".
- Content is encrypted in the database, but not end to end: the running server has to read it, so whoever runs the server could too.
- Password reset and email reminders need an email provider to be set up.
- On the free host, reminders arrive within about 15 minutes if a monitor keeps the app awake, and can be hours late if not.

## Possible next steps

Hindi and other Indian languages, a cross-encoder to improve "not found" decisions, a real and consented evaluation set, recurring tasks, `.zip` chat exports.

## Author, licence and credits

Created and maintained by **Meenakshi Singanamala** ([@meenakshi2776](https://github.com/meenakshi2776)). AI coding tools were used in development.

The project's own code is under the [MIT License](LICENSE). It relies on [PyMuPDF](https://pymupdf.io), which is AGPL-3.0: if you offer a modified copy over a network, you must offer its source to its users too.

It uses [all-MiniLM-L6-v2](https://huggingface.co/sentence-transformers/all-MiniLM-L6-v2) by the Sentence-Transformers authors (Apache-2.0, bundled in `models/` as an int8 ONNX export), spaCy's `en_core_web_sm` (MIT), Tesseract (Apache-2.0), and the Atkinson Hyperlegible Next typeface by the Braille Institute (OFL). The category classifier in `models/category_classifier.npz` was trained for this project.
