# Database

SQLite for local use, PostgreSQL for deployment. The same models, migrations and tests run on both.

```mermaid
erDiagram
    users ||--o{ login_sessions : has
    users ||--o{ sources : owns
    users ||--o{ integration_connections : connects
    users ||--o{ digests : receives
    sources ||--o| documents : "stored as"
    sources ||--o| conversations : "is a"
    conversations ||--o{ messages : contains
    sources ||--o{ extracted_info : yields
    sources ||--o{ action_items : yields
    sources ||--o{ chunks : "searched as"
    sources ||--o{ processing_history : logs
    extracted_info |o--o{ action_items : supports
    action_items ||--o{ reminders : schedules
    reminders |o--o{ notifications : triggers
```

| Table | Holds |
| --- | --- |
| `users` | Account or guest workspace, preferences, notification channels |
| `password_resets` | Hash of a one-time reset link and its expiry |
| `login_sessions` | Hash of the session token, CSRF token, expiry |
| `sources` | One inbox entry of any kind: title, sender, text, summary, category, priority, status |
| `documents` | File name, type, size, page counts and the original bytes (optional) |
| `conversations`, `messages` | Chat participants and messages; emails also use `messages` |
| `extracted_info` | Each fact with its excerpt, character span, page, sender, method and whether it needs confirmation |
| `action_items` | Tasks, payments and events with due date, status, priority and its reasons |
| `reminders` | When to remind, and whether it is scheduled, fired or cancelled |
| `notifications` | Each message on each channel: attempts, provider reference, status, error |
| `integration_connections` | Status, scope and encrypted credentials |
| `processing_history` | Stage, duration and outcome. No content |
| `chunks` | Search passages with float32 vectors |
| `digests` | One per user per day |

Identifiers are random. Times are stored in UTC and shown in the user's time zone. A date without a time is stored as 23:59 local with `due_has_time = false`.

**Encryption.** Columns that hold user content use the types in `app/crypto.py`, which encrypt on write and decrypt on read. The database therefore can't search text, so inbox search decrypts and compares in the app. That is fast enough for the 500-item limit.

**Deletion.** Foreign keys cascade: deleting a source removes its file, facts, tasks, reminders and passages. Deleting a user removes every row they own. Tests check each table.

**Migrations.** `alembic upgrade head` applies them. After changing `app/models.py`, run `alembic revision --autogenerate -m "what changed"` and review the result.
