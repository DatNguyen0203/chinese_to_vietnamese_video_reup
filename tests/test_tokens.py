"""Token refresh tests (TikTok access tokens expire after ~2 hours)."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from cryptography.fernet import Fernet
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app import config, tokens
from app.crypto import decrypt, encrypt
from app.db import Base
from app.models import DestinationAccount


def _session():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    return sessionmaker(engine, expire_on_commit=False)()


class _Resp:
    status_code = 200

    def __init__(self, payload):
        self._payload = payload
        self.text = ""

    def json(self):
        return self._payload


def _setup(monkeypatch):
    monkeypatch.setattr(config, "TOKEN_KEY", Fernet.generate_key().decode())
    monkeypatch.setattr(config, "TIKTOK_CLIENT_KEY", "ck")
    monkeypatch.setattr(config, "TIKTOK_CLIENT_SECRET", "cs")
    db = _session()
    account = DestinationAccount(
        platform="tiktok", handle="me",
        access_token_enc=encrypt("old_access"),
        refresh_token_enc=encrypt("old_refresh"),
        token_expires_at=datetime.now(timezone.utc) - timedelta(minutes=1),
    )
    db.add(account)
    db.commit()
    return db, account


def test_ensure_valid_token_refreshes_expired(monkeypatch):
    db, account = _setup(monkeypatch)
    monkeypatch.setattr(tokens.httpx, "post", lambda *a, **k: _Resp({
        "access_token": "new_access",
        "refresh_token": "new_refresh",  # rotation must be persisted
        "expires_in": 7200,
        "open_id": "open_1",
    }))
    token = tokens.ensure_valid_token(db, account)
    assert token == "new_access"
    assert decrypt(account.access_token_enc) == "new_access"
    assert decrypt(account.refresh_token_enc) == "new_refresh"
    assert account.external_id == "open_1"
    assert account.token_expires_at > datetime.now(timezone.utc)


def test_ensure_valid_token_keeps_fresh_token(monkeypatch):
    db, account = _setup(monkeypatch)
    account.token_expires_at = datetime.now(timezone.utc) + timedelta(hours=1)
    db.commit()
    calls = []
    monkeypatch.setattr(tokens.httpx, "post", lambda *a, **k: calls.append(1) or _Resp({}))

    assert tokens.ensure_valid_token(db, account) == "old_access"
    assert calls == []


def test_refresh_without_refresh_token_raises(monkeypatch):
    db, account = _setup(monkeypatch)
    account.refresh_token_enc = None
    db.commit()
    try:
        tokens.tiktok_refresh(db, account)
    except RuntimeError as exc:
        assert "no_tiktok_refresh_token" in str(exc)
    else:  # pragma: no cover
        raise AssertionError("expected RuntimeError")


def test_youtube_refresh_persists_new_access_token(monkeypatch):
    monkeypatch.setattr(config, "TOKEN_KEY", Fernet.generate_key().decode())
    monkeypatch.setattr(config, "YOUTUBE_CLIENT_ID", "cid")
    monkeypatch.setattr(config, "YOUTUBE_CLIENT_SECRET", "csecret")
    db = _session()
    account = DestinationAccount(
        platform="youtube", handle="chan",
        access_token_enc=encrypt("stale_access"),
        refresh_token_enc=encrypt("google_refresh"),
        token_expires_at=datetime.now(timezone.utc) - timedelta(minutes=5),
    )
    db.add(account)
    db.commit()
    seen = {}

    def _post(url, data=None, headers=None, timeout=None):
        seen.update(url=url, data=data)
        # Google does not rotate refresh tokens -> no refresh_token in response.
        return _Resp({"access_token": "fresh_access", "expires_in": 3599})

    monkeypatch.setattr(tokens.httpx, "post", _post)

    assert tokens.ensure_valid_token(db, account) == "fresh_access"
    assert decrypt(account.access_token_enc) == "fresh_access"
    assert decrypt(account.refresh_token_enc) == "google_refresh"
    assert account.token_expires_at > datetime.now(timezone.utc)
    assert seen["url"] == tokens.GOOGLE_TOKEN_URL
    assert seen["data"]["grant_type"] == "refresh_token"


def test_youtube_without_refresh_token_returns_stored_access(monkeypatch):
    monkeypatch.setattr(config, "TOKEN_KEY", Fernet.generate_key().decode())
    db = _session()
    account = DestinationAccount(
        platform="youtube", handle="chan", access_token_enc=encrypt("only_access"),
    )
    db.add(account)
    db.commit()

    assert tokens.ensure_valid_token(db, account) == "only_access"
