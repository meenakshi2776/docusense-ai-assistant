# Privacy and security

The user-facing notice is served at `/privacy`.

## What leaves the server

By default, nothing. ONNX Runtime can report library usage to Microsoft; the app turns that off. OCR, extraction, summaries, embeddings and answers run locally. Data goes elsewhere only through features a user switches on: notifications (email provider or Meta), the calendar link, and the external language model.

## Controls

| Risk | Measure |
| --- | --- |
| One user seeing another's data | Every query filters by owner; someone else's item gives the same 404 as a missing one. Tested on 14 routes and every page |
| Malicious files | Extension, signature and size checks; limits on pages, pixels, text and unzipped size; only PNG and JPEG decoders are enabled; PDFs are shown as server-rendered images; originals download as attachments |
| Instructions hidden in documents | Text is data: nothing in it can trigger an action. The optional model has no tools, and its output is checked and shown as plain text |
| Script injection | Automatic escaping and a content security policy without inline scripts or styles |
| Request forgery | A CSRF token on every change, SameSite cookies, a required header on sign-in |
| Stolen passwords or sessions | Argon2id hashes; only hashes of session tokens are stored; HttpOnly and Secure cookies; changing the password signs out other devices; rate limits |
| Sending mail to strangers | Addresses are confirmed with a code before use |
| Someone copies the database | Documents, text, facts, tasks, notifications, search passages and vectors are sealed with AES-256-GCM. The key stays in the server's environment, never in the database. Each value is tied to its column, and file fingerprints are keyed |
| Password reset abuse | Links work once, for 30 minutes; only a hash is stored; the reply is the same whether or not the account exists; all devices are signed out afterwards |
| Leaked credentials | Secrets come from the environment; Gmail tokens are encrypted; production refuses to start with a weak `SECRET_KEY` |
| Logs | Identifiers and error types only, never content |

## Retention

Guest workspaces: 24 hours. Account content: until deleted. Notifications: 180 days. Originals can be left out entirely. Settings has *Download everything*, *Delete all content* and *Delete account*.

## Known gaps

- **This is encryption at rest, not end to end.** Extraction, OCR, search and reminders run on the server, so it must hold the key. Someone who controls the server could read content. True end-to-end encryption would mean moving all of that onto the user's device, and a forgotten password would then lose the data.
- Email addresses, names, settings, dates, priorities, categories and file sizes are not encrypted.
- Rate limits are in memory, reset on restart, and trust the proxy's client address.
- No two-factor sign-in or email verification at sign-up.
- PDF, image and Word parsing runs in the web process, not in a sandbox.
- No independent security review has been done. Please don't put sensitive documents on a public demo.

**Keep the key safe.** Content is encrypted with `DATA_KEY`, or `SECRET_KEY` if that is empty. Changing or losing it makes all stored content permanently unreadable. Keep a copy in a password manager. Changing `SECRET_KEY` also makes stored Gmail tokens unreadable.
