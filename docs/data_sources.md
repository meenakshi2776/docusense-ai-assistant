# Data sources

DocuSense only sees what a user gives it. Imports are snapshots unless stated otherwise.

| Source | How it arrives | What is read | Live? |
| --- | --- | --- | --- |
| Documents | Upload (PDF, DOCX, TXT, PNG, JPG) | Text, tables, page numbers; OCR for images and pages without a text layer | No |
| WhatsApp | `.txt` from *Export chat* | Time, sender and text of each message. Media is skipped and counted | No |
| Email | `.eml` upload or pasted text | From, To, Subject, Date and body. HTML is reduced to text; quoted history is dropped. Attachments are listed but not opened | No |
| Gmail | OAuth, read-only | Up to 25 messages per import that match a search the user types | On request only; no background sync |
| Pasted text | Text box | The text | No |

## Limits

10 MB per file, 10 files per upload, 60 PDF pages, 10 pages of OCR, 200,000 characters, the latest 3,000 chat messages. Reaching a limit is reported on the item. Most limits are settings in `app/config.py`.

## What dates are measured from

"Tomorrow" only means something if you know when it was written:

- Chat message: the message's own time.
- Email: its Date header.
- Document: a "Date:" line in its first lines, if there is one. Otherwise relative dates are marked for confirmation.
- Pasted text: the moment of import.

WhatsApp writes dates in the phone's local format. The parser works out day/month order from the whole file and says so when it can't.

## Evaluation data

All synthetic. See [data/README.md](../data/README.md). No user content is used for training.
