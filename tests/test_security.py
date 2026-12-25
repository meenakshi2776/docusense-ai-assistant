"""Encryption at rest, its migration, and password reset."""
import json
import os
import re
import sqlite3
import subprocess
import sys

import pytest
from cryptography.exceptions import InvalidTag
from sqlalchemy import select, text

from app import crypto
from app.config import ROOT, get_settings
from app.db import SessionLocal, utcnow
from app.models import LoginSession, PasswordReset, Source, User

from . import files
from .test_delivery import smtp  # noqa: F401  (fixture)

CONTENT = "The Falconridge electricity bill of Rs. 2,340 is due on 15 March 2031. Contact billing@falconridge.example."
TABLES = ["sources", "documents", "conversations", "messages", "extracted_info", "action_items", "notifications", "chunks", "digests"]


def test_database_holds_no_readable_content(me, db):
    me.upload("Falconridge secret.pdf", files.pdf(CONTENT))
    me.paste(f"From: Leela <leela@falconridge.example>\nSubject: Falconridge review\nDate: 3 March 2031\n\n{CONTENT}", "email")
    me.upload("chat.txt", b"01/03/31, 9:05 am - Falconridge Rahul: Hello there\n01/03/31, 9:06 am - Sara: Falconridge is fine", "whatsapp")
    seen = 0
    for table in TABLES:
        for row in db.execute(text(f"select * from {table}")):
            seen += 1
            for value in row:
                raw = bytes(value) if isinstance(value, (bytes, memoryview)) else str(value).encode()
                assert b"falconridge" not in raw.lower() and b"2,340" not in raw and b"%PDF" not in raw, table
    assert seen > 20
    assert "Falconridge" in json.dumps(me.get("/api/sources").json())
    assert len(me.get("/api/sources?q=falconRIDGE rahul").json()) == 1  # search still works


def test_ciphertext_is_random_authenticated_and_tied_to_its_column():
    a, b = crypto.seal_text("same", "sources.title"), crypto.seal_text("same", "sources.title")
    assert a != b and crypto.unseal_text(a, "sources.title") == "same"
    with pytest.raises(InvalidTag):
        crypto.unseal_text(a, "sources.summary")
    damaged = bytearray(crypto.seal(b"hello", "x"))
    damaged[-1] ^= 1
    with pytest.raises(InvalidTag):
        crypto.unseal(bytes(damaged), "x")


def test_a_different_key_cannot_read(cfg):
    sealed = crypto.seal_text("private", "x")
    cfg(data_key="another-key-altogether-0000000000000")
    with pytest.raises(InvalidTag):
        crypto.unseal_text(sealed, "x")


def test_migration_encrypts_existing_rows(tmp_path):
    path = tmp_path / "old.db"
    env = {**os.environ, "DATABASE_URL": f"sqlite:///{path}"}
    run = lambda *a: subprocess.run([sys.executable, *a], cwd=ROOT, env=env, check=True, capture_output=True, text=True)  # noqa: E731
    run("-m", "alembic", "upgrade", "0001")
    db = sqlite3.connect(path)
    now = "2026-12-25 00:00:00"
    db.execute("insert into users (id,email,display_name,is_guest,created_at,timezone,date_order,chat_names,reminder_offsets,keep_originals,allow_llm,notify_email_verified,"
               "verify_attempts,reminder_channels,digest_enabled,digest_time,digest_channel) values ('u1','a@b.example','A',0,?,'Asia/Kolkata','DMY','[]','[]',1,0,0,0,'[]',1,'08:00','in_app')", (now,))
    db.execute("insert into sources (id,user_id,kind,origin,title,imported_at,sha256,text_sha256,text,summary,keywords,priority,priority_score,priority_reasons,priority_manual,status,notes,is_read)"
               " values ('s1','u1','document','upload','Old title ₹',?,'abc','def','Old text','Old summary','[\"one\"]','info',0,'[]',0,'ready','[]',0)", (now,))
    db.execute("insert into documents (id,user_id,source_id,filename,media_type,size_bytes,ocr_pages,content) values ('d1','u1','s1','old.pdf','application/pdf',4,0,?)", (b"%PDF",))
    db.commit()
    run("-m", "alembic", "upgrade", "head")
    raw = db.execute("select title, text, keywords, sha256 from sources").fetchone()
    assert not any("Old" in v or "one" in v for v in raw) and raw[3] != "abc"
    out = run("-c", "from app.db import SessionLocal; from app.models import Source\n"
              "with SessionLocal() as d:\n s=d.get(Source,'s1'); print(ascii([s.title,s.text,s.keywords,s.document.filename,s.document.content]))")
    assert out.stdout.strip() == ascii(["Old title ₹", "Old text", ["one"], "old.pdf", b"%PDF"])


# --- password reset ---------------------------------------------------------------------------------------------
def ask_reset(me, email="asha@example.com"):
    return me.post("/api/auth/forgot", json={"email": email})


def token_from(box):
    return re.search(r"/reset#([\w-]+)", box.messages[-1][1].replace("=\n", "").replace("=\r\n", ""))[1]


def test_reset_flow(me, db, smtp):  # noqa: F811
    me.paste(CONTENT)
    assert ask_reset(me).status_code == 200
    assert smtp.messages[-1][0] == ["asha@example.com"]
    token = token_from(smtp)
    assert db.scalar(select(PasswordReset.token_hash)) != token
    fresh = me.http.__class__(me.http.app)
    fresh.headers["X-Requested-With"] = "docusense"
    assert fresh.post("/api/auth/reset", json={"token": token, "password": "short"}).status_code == 422
    assert fresh.post("/api/auth/reset", json={"token": token, "password": "brand-new-password"}).status_code == 200
    assert len(fresh.get("/api/sources").json()) == 1  # signed in, content kept
    assert me.get("/api/sources").status_code == 401  # old session ended
    assert fresh.post("/api/auth/reset", json={"token": token, "password": "brand-new-password"}).status_code == 410  # one use
    assert fresh.post("/api/auth/login", json={"email": "asha@example.com", "password": "a-long-password"}).status_code == 401
    assert fresh.post("/api/auth/login", json={"email": "asha@example.com", "password": "brand-new-password"}).status_code == 200


def test_reset_link_expires_and_a_new_one_replaces_the_old(me, db, smtp):  # noqa: F811
    ask_reset(me)
    first = token_from(smtp)
    ask_reset(me)
    second = token_from(smtp)
    assert me.post("/api/auth/reset", json={"token": first, "password": "brand-new-password"}).status_code == 410
    db.scalar(select(PasswordReset)).expires_at = utcnow()
    db.commit()
    assert me.post("/api/auth/reset", json={"token": second, "password": "brand-new-password"}).status_code == 410


def test_reset_does_not_reveal_accounts(me, smtp):  # noqa: F811
    known, unknown = ask_reset(me), ask_reset(me, "nobody@example.com")
    assert (known.status_code, known.json()) == (unknown.status_code, unknown.json())
    assert len(smtp.messages) == 1
    assert [ask_reset(me).status_code for _ in range(3)][-1] == 429


def test_reset_without_email_says_so(me):
    assert ask_reset(me).status_code == 409
    assert "isn't set up" in me.get("/forgot").text and me.get("/reset").status_code == 200
    with SessionLocal() as s:
        assert s.scalar(select(User.id)) and s.scalar(select(LoginSession.user_id)) and s.scalar(select(Source.id)) is None
    assert get_settings().email_ready is False
