# Architecture

One Python process serves the pages, the JSON API, background processing and (optionally) the scheduler.

```mermaid
sequenceDiagram
    actor U as User
    participant W as FastAPI
    participant P as Processing thread
    participant D as Database
    participant S as Scheduler
    U->>W: Upload a file
    W->>W: Check type, size, signature, duplicates
    W->>D: Store file, status "queued"
    W-->>U: Accepted
    P->>D: Claim the item
    P->>P: Extract text, analyse, embed
    P->>D: Facts, tasks, reminders, passages, status "ready"
    U->>W: Page asks for status, then reloads
    S->>D: Claim due reminders
    S->>S: Send by email or WhatsApp if enabled
    S->>D: Record what the provider confirmed
```

| Folder | Responsibility |
| --- | --- |
| `app/ingest` | Untrusted input to clean text: documents, chats, email |
| `app/nlp` | Pure functions: dates, extraction, priority, categories, summaries, embeddings, question answering. No database or network access |
| `app/services` | Pipeline, reminders, delivery, digest, Gmail, calendar, ask |
| `app/web` | JSON API, pages, templates, styles, script |
| `app/jobs.py` | One scheduler pass from the command line |
| `migrations` | Alembic schema history |
| `scripts` | Training, evaluation, deployment check |

## Decisions

- **Server-rendered pages instead of Streamlit.** Streamlit reruns a script per session and offers little control over cookies, headers and file responses. Private documents behind accounts need those.
- **ONNX Runtime instead of PyTorch.** The same MiniLM weights in int8 form load in under a second. The whole app peaked at about 390 MB in testing, which fits a 512 MB host. PyTorch alone would not.
- **Files and vectors in the database.** Free hosts wipe their disks. Keeping everything in PostgreSQL gives one thing to back up and makes deletion complete. FAISS indexes are rebuilt in memory from stored vectors.
- **Processing in a single background thread.** Models are shared and memory stays predictable. Items cut off by a restart are marked failed with a Retry button, so a bad file can't crash the app in a loop.
- **Claim before acting.** Reminders and messages are claimed with a conditional `UPDATE`, so the built-in and external schedulers can overlap without sending twice.
- **One web worker.** The queue and rate limits live in memory. Growing past one worker means moving both to a shared store such as Redis.
