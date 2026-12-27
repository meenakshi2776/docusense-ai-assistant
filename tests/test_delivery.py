"""Reminders, digests, notification delivery and integrations."""
import base64
import hashlib
import hmac
import json
from datetime import datetime, timedelta
from urllib.parse import parse_qs, urlparse
from zoneinfo import ZoneInfo

import httpx
import pytest
from aiosmtpd.controller import Controller
from sqlalchemy import select

from app.db import SessionLocal, utcnow
from app.models import ActionItem, IntegrationConnection, Notification, Reminder, Source, User
from app.services import ask, gmail, notify
from app.services.reminders import run_due

from . import files

IST = ZoneInfo("Asia/Kolkata")


def local(days=0, hour=10, minute=0):
    return (datetime.now(IST) + timedelta(days=days)).replace(hour=hour, minute=minute, second=0, microsecond=0)


def add(me, title="Pay rent", days=3, time="10:00", **kw):
    return me.post("/api/tasks", json={"title": title, "due_date": local(days).date().isoformat(), "due_time": time, **kw}).json()


def notes(db, **where):
    db.expire_all()
    return list(db.scalars(select(Notification).filter_by(**where).order_by(Notification.created_at)))


@pytest.fixture
def quiet(me, db):
    """Turn the digest off so reminder tests count only reminders."""
    me.patch("/api/settings", json={"digest_enabled": False})
    return me


# --- scheduling ----------------------------------------------------------------------------------
def test_reminders_follow_the_due_time(quiet, db):
    t = add(quiet)
    times = [r.remind_at for r in db.scalars(select(Reminder).order_by(Reminder.remind_at))]
    assert times == [local(2), local(3, 8)]
    quiet.patch(f"/api/tasks/{t['id']}", json={"due_date": local(5).date().isoformat(), "due_time": "10:00", "reminder_offsets": [60]})
    db.expire_all()
    assert [r.remind_at for r in db.scalars(select(Reminder))] == [local(5, 9)]


def test_day_only_deadlines_count_back_from_nine(quiet, db):
    add(quiet, time="")
    assert [r.remind_at for r in db.scalars(select(Reminder).order_by(Reminder.remind_at))] == [local(2, 9), local(3, 7)]


def test_reminder_fires_once_and_only_when_due(quiet, db):
    add(quiet)
    assert run_due(db, local(1))["reminders"] == 0
    assert run_due(db, local(2, 10, 1))["reminders"] == 1
    assert run_due(db, local(2, 10, 2))["reminders"] == 0
    [n] = notes(db)
    assert (n.channel, n.status, n.kind) == ("in_app", "delivered", "reminder") and n.title == "Pay rent: due tomorrow at 10:00 AM"


def test_two_workers_do_not_send_twice(quiet, db):
    add(quiet)
    with SessionLocal() as second:
        pending = second.scalars(select(Reminder)).all()  # the second worker has already read the rows
        assert pending
        run_due(db, local(2, 11))
        run_due(second, local(2, 11))
    assert len(notes(db)) == 1


def test_completed_task_is_silent(quiet, db):
    t = add(quiet)
    quiet.patch(f"/api/tasks/{t['id']}", json={"status": "completed"})
    assert run_due(db, local(4))["reminders"] == 0 and notes(db) == []


def test_overdue_alert_is_sent_once_and_not_for_events(quiet, db):
    add(quiet)
    db.add(ActionItem(user_id=quiet.user_id, title="Attend fair", kind="event", due_at=local(3), due_has_time=True))
    db.commit()
    run_due(db, local(3, 11))
    run_due(db, local(3, 12))
    assert [n.title for n in notes(db, kind="overdue")] == ["Overdue: Pay rent"]


def test_late_import_still_reminds(quiet, db):
    soon = datetime.now(IST) + timedelta(minutes=50)
    quiet.post("/api/tasks", json={"title": "Call back", "due_date": soon.date().isoformat(), "due_time": soon.strftime("%H:%M")})
    assert run_due(db, utcnow() + timedelta(seconds=5))["reminders"] == 1


def test_custom_reminder(quiet, db):
    t = add(quiet, days=30)
    day = local(4)
    assert quiet.post("/api/reminders", json={"task_id": t["id"], "date": day.date().isoformat(), "time": "18:30"}).status_code == 201
    assert quiet.post("/api/reminders", json={"task_id": t["id"], "date": "2020-01-01", "time": "18:30"}).status_code == 422
    quiet.patch(f"/api/tasks/{t['id']}", json={"title": "Pay the rent"})  # editing keeps custom reminders
    assert run_due(db, local(4, 18, 31))["reminders"] == 1


# --- digest -----------------------------------------------------------------------------------------
def test_digest_once_a_day_at_the_chosen_time(me, db):
    me.patch("/api/settings", json={"digest_time": "07:30"})
    add(me, "Submit report", days=1)
    add(me, "Old thing", days=2)
    assert run_due(db, local(1, 7, 29))["digests"] == 0
    assert run_due(db, local(1, 7, 31))["digests"] == 1
    assert run_due(db, local(1, 9))["digests"] == 0
    [n] = notes(db, kind="digest")
    assert "1 for today" in n.title and "Submit report" in n.body
    assert run_due(db, local(2, 11))["digests"] == 1
    assert "Overdue" in notes(db, kind="digest")[1].body


def test_digest_groups(me):
    add(me, "Today thing", days=0, time="23:58")
    add(me, "Soon thing", days=3)
    add(me, "Far thing", days=40)
    d = me.get("/api/digest").json()
    assert [d[k][0]["title"] for k in ("today", "soon", "remaining")] == ["Today thing", "Soon thing", "Far thing"]


# --- email -----------------------------------------------------------------------------------------------
class Inbox:
    def __init__(self):
        self.messages, self.reply = [], "250 OK"

    async def handle_DATA(self, server, session, envelope):
        if self.reply.startswith("250"):
            self.messages.append((envelope.rcpt_tos, envelope.content.decode()))
        return self.reply


@pytest.fixture
def smtp(cfg):
    """A real SMTP server on localhost."""
    box = Inbox()
    server = Controller(box, hostname="127.0.0.1", port=0)
    server.port = 18025
    server.start()
    cfg(email_provider="smtp", email_from="bot@docusense.example", smtp_host="127.0.0.1", smtp_port=18025, smtp_tls="none")
    yield box
    server.stop()


def verify(me, box, address="asha@inbox.example"):
    assert me.post("/api/settings/email", json={"email": address}).status_code == 200
    code = box.messages[-1][1].split("code is ")[1][:6]
    return me.post("/api/settings/email/confirm", json={"code": code})


def test_email_reminder_reaches_the_server(quiet, db, smtp):
    assert verify(quiet, smtp).status_code == 200
    add(quiet)
    assert run_due(db, local(2, 11))["sent"] == 1
    to, content = smtp.messages[-1]
    assert to == ["asha@inbox.example"] and "Pay rent: due tomorrow" in content
    [n] = notes(db, channel="email")
    assert n.status == "accepted" and n.provider_ref in content and n.confirmed_at


def test_address_must_be_verified(quiet, db, smtp):
    quiet.post("/api/settings/email", json={"email": "victim@inbox.example"})
    assert quiet.post("/api/settings/email/confirm", json={"code": "000000"}).status_code in (422, 200)
    db.expire_all()
    if not db.get(User, quiet.user_id).notify_email_verified:
        assert quiet.patch("/api/settings", json={"reminder_channels": ["email"]}).status_code == 409
        add(quiet)
        assert run_due(db, local(2, 11))["sent"] == 0 and len(smtp.messages) == 1


def test_failed_email_is_retried_then_reported(quiet, db, smtp):
    verify(quiet, smtp)
    add(quiet)
    smtp.reply = "451 busy"
    start = local(2, 11)
    run_due(db, start)
    [n] = notes(db, channel="email")
    assert (n.status, n.attempts) == ("queued", 1) and n.error and n.confirmed_at is None
    run_due(db, start + timedelta(minutes=1))
    assert notes(db, channel="email")[0].attempts == 1  # waits before trying again
    run_due(db, start + timedelta(minutes=6))
    run_due(db, start + timedelta(minutes=40))
    [n] = notes(db, channel="email")
    assert (n.status, n.attempts) == ("failed", 3) and n.confirmed_at is None


def test_retry_succeeds(quiet, db, smtp):
    verify(quiet, smtp)
    add(quiet)
    smtp.reply = "451 busy"
    run_due(db, local(2, 11))
    smtp.reply = "250 OK"
    run_due(db, local(2, 11, 10))
    assert notes(db, channel="email")[0].status == "accepted"


def test_unreachable_mail_server(quiet, cfg):
    cfg(email_provider="smtp", email_from="bot@docusense.example", smtp_host="127.0.0.1", smtp_port=1, smtp_tls="none")
    assert quiet.post("/api/settings/email", json={"email": "a@b.example"}).status_code == 502


def test_no_provider_means_no_email(me):
    assert me.post("/api/settings/email", json={"email": "a@b.example"}).status_code == 409
    assert me.post("/api/notifications/test-email").status_code == 409


def test_unknown_outcome_is_not_called_success(quiet, db):
    db.add(Notification(user_id=quiet.user_id, kind="test", channel="email", title="x", status="sending", next_attempt_at=utcnow() - timedelta(hours=1)))
    db.commit()
    run_due(db)
    assert notes(db)[0].status == "failed" and "isn't known" in notes(db)[0].error


def test_brevo(cfg):
    cfg(email_provider="brevo", email_from="a@b.example", brevo_api_key="k")
    seen = {}

    def handler(request):
        seen.update(json.loads(request.content), key=request.headers["api-key"])
        return httpx.Response(201, json={"messageId": "<1@brevo>"})
    assert notify.send_email("x@y.example", "Hi", "Body", httpx.MockTransport(handler)) == "<1@brevo>"
    assert seen["to"] == [{"email": "x@y.example"}] and seen["key"] == "k"
    with pytest.raises(notify.DeliveryError) as e:
        notify.send_email("x@y.example", "Hi", "Body", httpx.MockTransport(lambda r: httpx.Response(401, json={})))
    assert e.value.permanent


# --- WhatsApp Business (mocked: no live account) ------------------------------------------------------------
def test_whatsapp_request_and_webhook(me, db, cfg):
    assert me.post("/api/integrations/whatsapp", json={"number": "+919876543210", "consent": True}).status_code == 409
    cfg(whatsapp_token="t", whatsapp_phone_number_id="55", whatsapp_template="reminder", whatsapp_app_secret="s3cret", whatsapp_verify_token="v")
    assert me.post("/api/integrations/whatsapp", json={"number": "+919876543210", "consent": False}).status_code == 422
    assert me.post("/api/integrations/whatsapp", json={"number": "+919876543210", "consent": True}).status_code == 200
    seen = {}

    def handler(request):
        seen.update(json.loads(request.content), url=str(request.url))
        return httpx.Response(200, json={"messages": [{"id": "wamid.1"}]})
    assert notify.send_whatsapp("+919876543210", "Pay rent", httpx.MockTransport(handler)) == "wamid.1"
    assert seen["type"] == "template" and seen["to"] == "919876543210" and "/55/messages" in seen["url"]
    with pytest.raises(notify.DeliveryError, match="code 131"):
        notify.send_whatsapp("+91", "x", httpx.MockTransport(lambda r: httpx.Response(400, json={"error": {"code": 131}})))

    db.add(Notification(user_id=me.user_id, kind="reminder", channel="whatsapp", title="x", status="accepted", provider_ref="wamid.1"))
    db.commit()
    body = json.dumps({"entry": [{"changes": [{"value": {"statuses": [{"id": "wamid.1", "status": "delivered"}]}}]}]}).encode()
    assert me.post("/webhooks/whatsapp", content=body, headers={"X-Hub-Signature-256": "sha256=bad"}).status_code == 403
    assert notes(db)[0].status == "accepted"
    signature = "sha256=" + hmac.new(b"s3cret", body, hashlib.sha256).hexdigest()
    assert me.post("/webhooks/whatsapp", content=body, headers={"X-Hub-Signature-256": signature}).json() == {"updated": 1}
    assert notes(db)[0].status == "delivered"
    assert me.get("/webhooks/whatsapp?hub.verify_token=v&hub.challenge=42").text == "42"
    assert me.get("/webhooks/whatsapp?hub.verify_token=no&hub.challenge=42").status_code == 403


# --- Gmail (mocked Google: the code path runs, the live service has not been used) ----------------------------
class Google:
    def __init__(self):
        self.expires_in, self.refresh_ok, self.revoked, self.calls = 3600, True, False, []

    def __call__(self, request):
        path, form = request.url.path, parse_qs(request.content.decode()) if request.method == "POST" else {}
        self.calls.append((request.method, path))
        if path == "/token":
            if form["grant_type"] == ["refresh_token"] and not self.refresh_ok:
                return httpx.Response(400, json={"error": "invalid_grant"})
            return httpx.Response(200, json={"access_token": "at", "refresh_token": "rt", "expires_in": self.expires_in, "scope": gmail.SCOPE})
        if path == "/revoke":
            self.revoked = True
            return httpx.Response(200)
        if path.endswith("/profile"):
            return httpx.Response(200, json={"emailAddress": "asha@gmail.example"})
        if path.endswith("/messages"):
            return httpx.Response(200, json={"messages": [{"id": "m1"}]})
        raw = base64.urlsafe_b64encode(files.eml("Your interview is on 9 March 2031 at 10 AM.", "Interview")).decode()
        return httpx.Response(200, json={"raw": raw, "internalDate": "1930000000000"})


@pytest.fixture
def google(cfg, monkeypatch):
    cfg(google_client_id="id", google_client_secret="secret")
    fake = Google()
    monkeypatch.setattr(gmail, "transport", httpx.MockTransport(fake))
    return fake


def connect(me):
    r = me.http.post("/integrations/gmail/connect", data={"csrf": me.http.headers["X-CSRF-Token"]}, follow_redirects=False)
    query = parse_qs(urlparse(r.headers["location"]).query)
    return query, me.http.get(f"/integrations/gmail/callback?code=c&state={query['state'][0]}", follow_redirects=False)


def test_gmail_flow(me, db, google):
    query, done = connect(me)
    assert query["scope"] == ["https://www.googleapis.com/auth/gmail.readonly"] and query["code_challenge_method"] == ["S256"]
    assert done.headers["location"].endswith("connected")
    row = db.scalar(select(IntegrationConnection))
    assert row.account == "asha@gmail.example" and "rt" not in row.credentials.split() and not row.credentials.startswith("{")
    assert me.post("/api/integrations/gmail/sync", json={}).json()["imported"] == 1
    assert me.post("/api/integrations/gmail/sync", json={}).json()["imported"] == 0
    source = db.scalar(select(Source))
    assert (source.origin, source.title, source.status) == ("gmail", "Interview", "ready")
    assert me.delete("/api/integrations/gmail?delete_imported=true").status_code == 200
    db.expire_all()
    assert google.revoked and db.scalar(select(IntegrationConnection)) is None and db.scalar(select(Source)) is None


def test_gmail_rejects_forged_state(me, db, google):
    connect_url = me.http.post("/integrations/gmail/connect", data={"csrf": me.http.headers["X-CSRF-Token"]}, follow_redirects=False)
    assert connect_url.status_code == 303
    r = me.http.get("/integrations/gmail/callback?code=c&state=forged", follow_redirects=False)
    assert r.headers["location"].endswith("failed") and db.scalar(select(IntegrationConnection)) is None
    assert me.http.post("/integrations/gmail/connect", data={"csrf": "x"}, follow_redirects=False).status_code == 403


def test_gmail_expired_access(me, db, google):
    google.expires_in, google.refresh_ok = 0, False
    connect(me)
    r = me.post("/api/integrations/gmail/sync", json={})
    assert r.status_code == 502 and "Connect Gmail again" in r.json()["detail"]
    assert db.scalar(select(IntegrationConnection.status)) == "expired" and "Access expired" in me.get("/integrations").text


# --- calendar, LLM option, external scheduler ---------------------------------------------------------------------
def test_calendar_feed(me, db):
    add(me, "Attend, meet; greet")
    url = me.post("/api/integrations/calendar").json()["url"]
    path = urlparse(url).path
    text = me.http.__class__(me.http.app).get(path).text  # calendar apps have no cookie
    assert "BEGIN:VEVENT" in text and "Due: Attend\\, meet\\; greet" in text and "\r\n" in text
    assert all(len(line.encode()) <= 75 for line in text.split("\r\n"))
    me.delete("/api/integrations/calendar")
    assert me.get(path).status_code == 404


def test_llm_is_opt_in_and_checked(me, db, cfg, monkeypatch):
    cfg(llm_base_url="https://llm.example/v1", llm_model="m", llm_api_key="k")
    me.paste("The electricity bill of Rs. 2,340 is due on 15 March 2031.")
    calls, reply = [], ["You owe Rs. 2,340 [1]."]

    def handler(request):
        calls.append(json.loads(request.content))
        return httpx.Response(200, json={"choices": [{"message": {"content": reply[0]}}]})
    monkeypatch.setattr(ask, "transport", httpx.MockTransport(handler))
    q = {"question": "How much is the electricity bill?"}
    assert me.post("/api/ask", json=q).json()["mode"] == "extractive" and not calls  # off by default
    me.patch("/api/settings", json={"allow_llm": True})
    assert me.post("/api/ask", json=q).json()["mode"] == "llm" and len(calls) == 1
    reply[0] = "You owe Rs. 9,999 [1]."  # a number that is not in the source
    assert me.post("/api/ask", json=q).json()["mode"] == "extractive"
    reply[0] = "Probably a lot."  # no citation
    assert me.post("/api/ask", json=q).json()["mode"] == "extractive"
    reply[0] = "NOT_FOUND"
    assert me.post("/api/ask", json=q).json()["found"] is False


def test_llm_outage_falls_back(me, cfg, monkeypatch):
    cfg(llm_base_url="https://llm.example/v1", llm_model="m")
    me.patch("/api/settings", json={"allow_llm": True})
    me.paste("The electricity bill of Rs. 2,340 is due on 15 March 2031.")
    monkeypatch.setattr(ask, "transport", httpx.MockTransport(lambda r: httpx.Response(500)))
    assert "2,340" in me.post("/api/ask", json={"question": "How much is the electricity bill?"}).json()["answer"]


def test_external_scheduler_needs_the_token(me, cfg):
    assert me.post("/api/jobs/tick").status_code == 403
    cfg(jobs_token="t" * 32)
    assert me.post("/api/jobs/tick", headers={"Authorization": "Bearer nope"}).status_code == 403
    assert "reminders" in me.post("/api/jobs/tick", headers={"Authorization": f"Bearer {'t' * 32}"}).json()


def test_scheduler_catches_up_as_soon_as_the_app_wakes(cfg, monkeypatch):
    import threading

    from fastapi.testclient import TestClient

    from app import main

    ran = threading.Event()
    monkeypatch.setattr(main, "tick", ran.set)
    cfg(scheduler_enabled=True, scheduler_interval_seconds=900)
    with TestClient(main.app):
        assert ran.wait(12)


def test_email_settings_forgive_capitals_and_spaces(monkeypatch):
    from app.config import Settings

    for name, value in (("EMAIL_PROVIDER", " Brevo "), ("EMAIL_FROM", " a@b.example "), ("BREVO_API_KEY", '"key" ')):
        monkeypatch.setenv(name, value)
    settings = Settings()
    assert settings.email_ready and (settings.email_from, settings.brevo_api_key) == ("a@b.example", "key")
