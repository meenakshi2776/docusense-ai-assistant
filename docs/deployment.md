# Deployment

DocuSense needs a host that runs containers (for Tesseract), a database that outlives restarts, and something to trigger reminders. Limits below were checked in December 2026.

| Need | Free choice | Why |
| --- | --- | --- |
| Web app | [Render](https://render.com) free web service | Runs the `Dockerfile`. 512 MB of memory. Sleeps after 15 minutes without visits and takes about a minute to wake |
| Database | [Neon](https://neon.com) free PostgreSQL | 1 GB, no expiry. Render's own free database is deleted after 30 days, and its disk is wiped on each restart |
| Reminders | GitHub Actions schedule | A sleeping app can't remind anyone, so `.github/workflows/reminders.yml` calls it every 15 minutes |
| Email | [Brevo](https://www.brevo.com) HTTP API | Render's free plan blocks SMTP ports |

## Steps

1. **Neon:** create a project (choose the Singapore region) and copy the connection string.
2. **Render:** *New > Blueprint*, choose this repository, and paste the connection string as `DATABASE_URL`. `SECRET_KEY` and `JOBS_TOKEN` are generated. The first build takes a few minutes.
   - If Render doesn't ask for `DATABASE_URL`, the first deploy fails with "unable to open database file". Add the variable under *Environment* and save with a redeploy.
   - Copy the string with Neon's connection pooling turned **off**.
   - If pushes don't deploy automatically, connect your GitHub account in Render, or use *Manual Deploy*.
   - Save a copy of the generated `SECRET_KEY` in a password manager. It encrypts all stored content, and without it the database can't be read.
3. **Check it:** `python scripts/smoke.py https://YOUR-APP.onrender.com`
4. **Reminders:** in Render, copy `JOBS_TOKEN` from *Environment*. In GitHub, under *Settings > Secrets and variables > Actions*, add it as a **secret** named `JOBS_TOKEN` and add a **variable** `APP_URL` with the app's address. Run the *Reminders* workflow once by hand.
5. **Optional:** add email, Gmail or WhatsApp settings from [integrations.md](integrations.md) in Render's *Environment*.

## What to expect

- Scheduled workflows are not punctual. Reminders usually arrive within 15 to 30 minutes of their time, sometimes later. GitHub also pauses schedules in public repositories after 60 days without activity; you'll get an email and can switch it back on.
- Calling the app every 15 minutes keeps it mostly awake. One free service fits in Render's 750 monthly hours, two would not.
- The database sleeps between calls. `SCHEDULER_ENABLED=false` and the `/livez` health check, which doesn't touch the database, keep it that way so Neon's free compute hours last.
- The free CPU is slow. A text notice takes seconds; OCR of a photo can take a minute.

For punctual reminders, use an always-on instance and set `SCHEDULER_ENABLED=true`. Nothing else changes.

## Other hosts

Any container host works: set `ENVIRONMENT=production`, `SECRET_KEY`, `DATABASE_URL` and `BASE_URL`, and run **one** instance. With SQLite, `DATABASE_URL` must point to a mounted persistent disk, such as `sqlite:////data/app.db`. `docker-compose.yml` runs the app with PostgreSQL on your own machine.
