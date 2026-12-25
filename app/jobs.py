"""Run one scheduler pass and exit:  python -m app.jobs

Use this from cron or a scheduled GitHub Actions workflow when the web host sleeps between visits.
"""
import json
import logging

from .db import SessionLocal
from .services import pipeline, reminders


def tick() -> dict:
    with SessionLocal() as db:
        rescored = pipeline.refresh_priorities(db)
        return {**reminders.run_due(db), "rescored": rescored}


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    print(json.dumps(tick()))
