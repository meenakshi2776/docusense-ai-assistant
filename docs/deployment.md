# Deployment

DocuSense needs a host that runs containers (for Tesseract), a database that outlives restarts, and something to trigger reminders. Limits below were checked in December 2026.

| Need | Free choice | Why |
| --- | --- | --- |
| Web app | [Render](https://render.com) free web service | Runs the `Dockerfile`. 512 MB of memory. Sleeps after 15 minutes without visits and takes about a minute to wake |
| Database | [Neon](https://neon.com) free PostgreSQL | 1 GB, no expiry. Render's own free database is deleted after 30 days, and its disk is wiped on each restart |
| Reminders | The app's own scheduler, plus a free uptime monitor that keeps the app awake | A sleeping app can't remind anyone. `.github/workflows/reminders.yml` is a backup |
| Email | [Brevo](https://www.brevo.com) HTTP API | Render's free plan blocks SMTP ports |

## Steps

1. **Neon:** create a project (choose the Singapore region) and copy the connection string.
2. **Render:** *New > Blueprint*, choose this repository, and paste the connection string as `DATABASE_URL`. `SECRET_KEY` and `JOBS_TOKEN` are generated. The first build takes a few minutes.
   - If Render doesn't ask for `DATABASE_URL`, the first deploy fails with "unable to open database file". Add the variable under *Environment* and save with a redeploy.
   - Copy the string with Neon's connection pooling turned **off**.
   - If pushes don't deploy automatically, connect your GitHub account in Render, or use *Manual Deploy*.
   - Save a copy of the generated `SECRET_KEY` in a password manager. It encrypts all stored content, and without it the database can't be read.
3. **Check it:** `python scripts/smoke.py https://YOUR-APP.onrender.com`
4. **Reminders:** create a free monitor at [cron-job.org](https://cron-job.org) or [UptimeRobot](https://uptimerobot.com) that opens `https://YOUR-APP.onrender.com/livez` every 10 minutes. It needs no password or token. The app then stays awake and checks for due reminders every 15 minutes.
   - Backup: copy `JOBS_TOKEN` from Render's *Environment* into a GitHub Actions **secret** of the same name, and add a **variable** `APP_URL` with the app's address.
5. **Optional:** add email, Gmail or WhatsApp settings from [integrations.md](integrations.md) in Render's *Environment*.

## What to expect

- With the monitor, reminders arrive within about 15 minutes. **Without it they can be hours late**: in the first two days GitHub started an hourly-or-faster schedule only every 3 to 7 hours, and most of those runs gave up before the app had woken. The workflow now waits up to five minutes, but it can't fix the gaps.
- GitHub pauses schedules in public repositories after 60 days without activity.
- An app that is always awake uses nearly all of Render's 750 free monthly hours, so there is no room for a second free service.
- The 15-minute interval (`SCHEDULER_INTERVAL_SECONDS=900`) and the `/livez` check, which doesn't touch the database, let Neon's database sleep in between so its free compute hours last. Check usage in Neon now and then.
- The free CPU is slow. A text notice takes seconds; OCR of a photo can take a minute.

For reminders to the minute, use an always-on instance and set `SCHEDULER_INTERVAL_SECONDS=60`.

## Other hosts

Any container host works: set `ENVIRONMENT=production`, `SECRET_KEY`, `DATABASE_URL` and `BASE_URL`, and run **one** instance. With SQLite, `DATABASE_URL` must point to a mounted persistent disk, such as `sqlite:////data/app.db`. `docker-compose.yml` runs the app with PostgreSQL on your own machine.
