# Testing

`pytest` runs 180 tests in about 15 seconds. The schema is built by the real migrations, so a forgotten migration fails the suite. CI runs it on SQLite and PostgreSQL, then builds the Docker image, starts it with 512 MB of memory and runs `scripts/smoke.py` against it.

| File | Covers |
| --- | --- |
| `test_ingest.py` | PDF, DOCX, TXT, OCR, page tracking, 9 kinds of bad file, zip bombs, WhatsApp layouts and date orders, email headers, HTML and quoting |
| `test_nlp.py` | Clear and ambiguous dates, the brief's example, source offsets, tasks, priority, classifier, summaries, chat roles, retrieval, refusals, hostile and very large text |
| `test_app.py` | Upload to task, duplicates, filters, task editing, confirmation, isolation between two users on 14 routes, CSRF, login limits, deletion, export, every page |
| `test_delivery.py` | Reminder timing, no double sending, overdue alerts, digest, SMTP, retries, unknown outcomes, Gmail, WhatsApp, calendar, external model |
| `test_security.py` | No readable content in any table, tampering and wrong keys, migration of old data, the whole password reset flow |

What is real and what is simulated:

- **Real:** databases, files, OCR, models, and SMTP (a server on localhost).
- **Simulated:** Google, Meta, Brevo and the language model answer through a fake HTTP transport. Those tests prove the app's side of the conversation, not that a live account is set up correctly.

Bugs these checks caught during development include requests to someone else being filed as the user's tasks, a quadratic scan that took a minute on a 200,000-character document, and "review meeting" being cut to "review".

After deploying, run `python scripts/smoke.py https://YOUR-ADDRESS`, or start the *Live check* workflow on GitHub. It imports fictional samples, including a scan, into a guest workspace and deletes it.
