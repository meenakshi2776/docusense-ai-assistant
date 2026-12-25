"""Optional Gmail import through Google's OAuth 2.0 flow and the Gmail API, read-only."""
import base64
import hashlib
import json
import secrets
from datetime import UTC, datetime, timedelta
from urllib.parse import urlencode

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import get_settings
from ..db import utcnow
from ..ingest import ImportProblem
from ..models import Document, IntegrationConnection, Message, User
from ..security import decrypt, encrypt
from . import pipeline

SCOPE = "https://www.googleapis.com/auth/gmail.readonly"
AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
REVOKE_URL = "https://oauth2.googleapis.com/revoke"
API = "https://gmail.googleapis.com/gmail/v1/users/me"
transport: httpx.BaseTransport | None = None  # replaced in tests


class GmailError(Exception):
    pass


def _client() -> httpx.Client:
    return httpx.Client(timeout=20, transport=transport)


def redirect_uri() -> str:
    return get_settings().base_url.rstrip("/") + "/integrations/gmail/callback"


def authorization_url() -> tuple[str, str, str]:
    """Returns (url, state, PKCE verifier)."""
    state, verifier = secrets.token_urlsafe(24), secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    query = {"client_id": get_settings().google_client_id, "redirect_uri": redirect_uri(), "response_type": "code", "scope": SCOPE,
             "access_type": "offline", "prompt": "consent", "state": state, "code_challenge": challenge, "code_challenge_method": "S256"}
    return f"{AUTH_URL}?{urlencode(query)}", state, verifier


def connection(db: Session, user: User) -> IntegrationConnection | None:
    return db.scalar(select(IntegrationConnection).where(IntegrationConnection.user_id == user.id, IntegrationConnection.provider == "gmail"))


def _save(row: IntegrationConnection, tokens: dict, refresh: str | None) -> None:
    row.credentials = encrypt(json.dumps({"access": tokens["access_token"], "refresh": tokens.get("refresh_token") or refresh,
                                          "expires": (utcnow() + timedelta(seconds=int(tokens.get("expires_in", 3600)) - 60)).isoformat()}))


def complete(db: Session, user: User, code: str, verifier: str) -> IntegrationConnection:
    cfg = get_settings()
    try:
        with _client() as client:
            r = client.post(TOKEN_URL, data={"code": code, "client_id": cfg.google_client_id, "client_secret": cfg.google_client_secret,
                                             "redirect_uri": redirect_uri(), "grant_type": "authorization_code", "code_verifier": verifier})
            if r.status_code != 200:
                raise GmailError("Google didn't accept the sign-in. Try connecting again.")
            tokens = r.json()
            if SCOPE not in tokens.get("scope", ""):
                raise GmailError("Permission to read email wasn't granted, so Gmail was not connected.")
            profile = client.get(f"{API}/profile", headers={"Authorization": f"Bearer {tokens['access_token']}"})
    except httpx.HTTPError as exc:
        raise GmailError("Couldn't reach Google. Try again in a moment.") from exc
    row = connection(db, user) or IntegrationConnection(user_id=user.id, provider="gmail")
    _save(row, tokens, None)
    row.status, row.scopes, row.last_error = "connected", SCOPE, None
    row.account = profile.json().get("emailAddress") if profile.status_code == 200 else None
    db.add(row)
    db.commit()
    return row


def _access_token(db: Session, row: IntegrationConnection, client: httpx.Client) -> str:
    creds = json.loads(decrypt(row.credentials))
    if datetime.fromisoformat(creds["expires"]) > utcnow():
        return creds["access"]
    cfg = get_settings()
    r = client.post(TOKEN_URL, data={"client_id": cfg.google_client_id, "client_secret": cfg.google_client_secret,
                                     "refresh_token": creds["refresh"] or "", "grant_type": "refresh_token"})
    if r.status_code != 200:
        row.status, row.last_error = "expired", "Google access has expired or was removed. Connect Gmail again."
        db.commit()
        raise GmailError(row.last_error)
    tokens = r.json()
    _save(row, tokens, creds["refresh"])
    db.commit()
    return tokens["access_token"]


def sync(db: Session, user: User, query: str, limit: int) -> dict:
    """Import messages matching the user's own search. Runs only when the user asks for it."""
    row = connection(db, user)
    if not row or row.status != "connected":
        raise GmailError("Gmail isn't connected.")
    imported, skipped, new = 0, 0, []
    try:
        with _client() as client:
            headers = {"Authorization": f"Bearer {_access_token(db, row, client)}"}
            r = client.get(f"{API}/messages", params={"q": query, "maxResults": limit}, headers=headers)
            _check(db, row, r)
            for ref in r.json().get("messages", []):
                known = db.scalar(select(Message.id).where(Message.user_id == user.id, Message.external_id == f"gmail:{ref['id']}"))
                if known:
                    skipped += 1
                    continue
                m = client.get(f"{API}/messages/{ref['id']}", params={"format": "raw"}, headers=headers)
                _check(db, row, m)
                raw = base64.urlsafe_b64decode(m.json()["raw"] + "==")
                if len(raw) > get_settings().max_upload_mb * 1024 * 1024:
                    skipped += 1
                    continue
                try:
                    source = pipeline._create(db, user, kind="email", title="Email", raw=raw, origin="gmail",
                                              received_at=datetime.fromtimestamp(int(m.json().get("internalDate", 0)) / 1000, UTC))
                except pipeline.DuplicateImport:
                    skipped += 1
                    continue
                db.add(Document(user_id=user.id, source_id=source.id, filename="email.eml", media_type="message/rfc822", size_bytes=len(raw), content=raw))
                db.commit()
                new.append((source.id, ref["id"]))
                imported += 1
    except httpx.HTTPError as exc:
        raise GmailError("Couldn't reach Gmail. Try again in a moment.") from exc
    except ImportProblem as exc:
        if not imported:
            raise GmailError(str(exc)) from exc
    row.last_sync_at, row.last_error = utcnow(), None
    db.commit()
    for source_id, _ in new:
        pipeline.enqueue(source_id)
    return {"imported": imported, "skipped": skipped}


def _check(db: Session, row: IntegrationConnection, r: httpx.Response) -> None:
    if r.status_code == 200:
        return
    if r.status_code == 401:
        row.status, row.last_error = "expired", "Google access has expired or was removed. Connect Gmail again."
    else:
        row.last_error = f"Gmail returned an error (HTTP {r.status_code}). Try again later."
    db.commit()
    raise GmailError(row.last_error)


def disconnect(db: Session, user: User) -> bool:
    """Revoke access at Google and forget the credentials. Returns whether Google confirmed the revocation."""
    row = connection(db, user)
    if not row:
        return True
    revoked = False
    try:
        creds = json.loads(decrypt(row.credentials))
        with _client() as client:
            revoked = client.post(REVOKE_URL, data={"token": creds["refresh"] or creds["access"]}).status_code == 200
    except Exception:
        revoked = False
    db.delete(row)
    db.commit()
    return revoked
