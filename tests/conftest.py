"""Shared fixtures. Set TEST_DATABASE_URL to run the same suite against PostgreSQL."""
import os
import tempfile

_dir = tempfile.mkdtemp(prefix="docusense-tests-")
os.environ.update({
    "DATABASE_URL": os.environ.get("TEST_DATABASE_URL") or f"sqlite:///{_dir}/test.db", "PROCESS_INLINE": "true", "SCHEDULER_ENABLED": "false",
    "ENVIRONMENT": "test", "SECRET_KEY": "test-secret-key-that-is-long-enough-000", "BASE_URL": "http://testserver",
})
for name in ("EMAIL_PROVIDER", "GOOGLE_CLIENT_ID", "WHATSAPP_TOKEN", "LLM_BASE_URL"):
    os.environ[name] = ""

import pytest  # noqa: E402
from alembic import command  # noqa: E402
from alembic.config import Config  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app import models  # noqa: E402
from app.config import ROOT, get_settings  # noqa: E402
from app.db import Base, SessionLocal, engine  # noqa: E402
from app.main import app  # noqa: E402
from app.security import limiter  # noqa: E402


@pytest.fixture(scope="session", autouse=True)
def schema():
    """Built by the real migrations, so a missing migration fails the suite."""
    Base.metadata.drop_all(engine)
    config = Config(str(ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(ROOT / "migrations"))
    with engine.begin() as conn:
        conn.exec_driver_sql("drop table if exists alembic_version")
    command.upgrade(config, "head")


@pytest.fixture(autouse=True)
def clean():
    limiter.reset()
    yield
    with engine.begin() as conn:
        for table in reversed(Base.metadata.sorted_tables):
            conn.execute(table.delete())


@pytest.fixture
def db():
    with SessionLocal() as session:
        yield session


@pytest.fixture
def cfg(monkeypatch):
    """Change settings for one test: cfg(email_provider="smtp")."""
    settings = get_settings()

    def change(**values):
        for key, value in values.items():
            monkeypatch.setattr(settings, key, value)
        return settings
    return change


class Browser:
    """A signed-in client that sends the CSRF header the way the page script does."""

    def __init__(self, email: str | None) -> None:
        self.http = TestClient(app)
        self.http.headers["X-Requested-With"] = "docusense"
        if email:
            r = self.http.post("/api/auth/signup", json={"email": email, "password": "a-long-password", "name": "Asha Rao", "timezone": "Asia/Kolkata"})
        else:
            r = self.http.post("/api/auth/guest", json={"timezone": "Asia/Kolkata"})
        assert r.status_code == 200, r.text
        with SessionLocal() as s:
            row = s.query(models.LoginSession).order_by(models.LoginSession.created_at.desc()).first()
            self.user_id = row.user_id
            self.http.headers["X-CSRF-Token"] = row.csrf_token

    def __getattr__(self, name):
        return getattr(self.http, name)

    def paste(self, text: str, kind: str = "text") -> dict:
        r = self.http.post("/api/import-text", json={"text": text, "kind": kind})
        assert r.status_code == 200, r.text
        return self.http.get(f"/api/sources/{r.json()['results'][0]['id']}").json()

    def upload(self, name: str, data: bytes, kind: str = "document") -> dict:
        r = self.http.post(f"/api/import/{kind}", files=[("files", (name, data))])
        assert r.status_code == 200, r.text
        return r.json()["results"][0]


@pytest.fixture
def me():
    return Browser("asha@example.com")


@pytest.fixture
def other():
    return Browser("ravi@example.com")


@pytest.fixture
def guest():
    return Browser(None)
