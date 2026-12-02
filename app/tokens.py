"""Refresh OAuth access tokens for destination accounts.

TikTok access tokens are short-lived (expires_in, currently 2 hours) while the
refresh token lasts ~180 days. Refresh tokens rotate on every use, so the new
value *must* be persisted or the next refresh fails and the user has to
authorize again.
Docs: https://developers.tiktok.com/doc/oauth-user-access-token-management

YouTube (Google) access tokens last 1 hour and are refreshed with the stored
refresh token. Google does not rotate refresh tokens, so the old value is kept
unless a new one is returned (it only is when `prompt=consent` is used again).
Docs: https://developers.google.com/identity/protocols/oauth2/web-server#offline
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import httpx

from . import config
from .crypto import decrypt, encrypt
from .models import DestinationAccount

TIKTOK_TOKEN_URL = "https://open.tiktokapis.com/v2/oauth/token/"
GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"

# Refresh slightly early so a token never expires mid-upload.
REFRESH_SKEW = timedelta(minutes=10)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _aware(dt: datetime | None) -> datetime | None:
    """SQLite hands back naive datetimes; treat them as UTC."""
    if dt is not None and dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


def tiktok_refresh(db, account: DestinationAccount) -> str:
    """Exchange the stored refresh token for a new access token and persist both."""
    refresh_token = decrypt(account.refresh_token_enc)
    if not refresh_token:
        raise RuntimeError("no_tiktok_refresh_token")
    if not (config.TIKTOK_CLIENT_KEY and config.TIKTOK_CLIENT_SECRET):
        raise RuntimeError("REUP_TIKTOK_CLIENT_KEY / REUP_TIKTOK_CLIENT_SECRET not set")
    res = httpx.post(
        TIKTOK_TOKEN_URL,
        data={
            "client_key": config.TIKTOK_CLIENT_KEY,
            "client_secret": config.TIKTOK_CLIENT_SECRET,
            "grant_type": "refresh_token",
            "refresh_token": refresh_token,
        },
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        timeout=30,
    )
    if res.status_code != 200:
        raise RuntimeError(f"tiktok_refresh_failed {res.status_code}: {res.text[:300]}")
    data = res.json()
    access = data.get("access_token")
    if not access:
        raise RuntimeError(f"tiktok_refresh_no_token: {data}")
    account.access_token_enc = encrypt(access)
    if data.get("refresh_token"):
        # Rotation: always store the newly issued refresh token.
        account.refresh_token_enc = encrypt(data["refresh_token"])
    expires_in = int(data.get("expires_in") or 0)
    if expires_in:
        account.token_expires_at = _now() + timedelta(seconds=expires_in)
    if data.get("open_id"):
        account.external_id = data["open_id"]
    db.commit()
    return access


def youtube_refresh(db, account: DestinationAccount) -> str:
    """Exchange the stored Google refresh token for a fresh access token."""
    refresh_token = decrypt(account.refresh_token_enc)
    if not refresh_token:
        raise RuntimeError("no_youtube_refresh_token")
    if not (config.YOUTUBE_CLIENT_ID and config.YOUTUBE_CLIENT_SECRET):
        raise RuntimeError("YOUTUBE_CLIENT_ID / YOUTUBE_CLIENT_SECRET not set")
    res = httpx.post(
        GOOGLE_TOKEN_URL,
        data={
            "client_id": config.YOUTUBE_CLIENT_ID,
            "client_secret": config.YOUTUBE_CLIENT_SECRET,
            "grant_type": "refresh_token",
            "refresh_token": refresh_token,
        },
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        timeout=30,
    )
    if res.status_code != 200:
        raise RuntimeError(f"youtube_refresh_failed {res.status_code}: {res.text[:300]}")
    data = res.json()
    access = data.get("access_token")
    if not access:
        raise RuntimeError(f"youtube_refresh_no_token: {data}")
    account.access_token_enc = encrypt(access)
    if data.get("refresh_token"):
        # Google only re-issues it with prompt=consent; keep the old one otherwise.
        account.refresh_token_enc = encrypt(data["refresh_token"])
    expires_in = int(data.get("expires_in") or 0)
    if expires_in:
        account.token_expires_at = _now() + timedelta(seconds=expires_in)
    db.commit()
    return access


def ensure_valid_token(db, account: DestinationAccount) -> str:
    """Return a usable access token, refreshing stale TikTok/YouTube tokens."""
    token = decrypt(account.access_token_enc)
    if not account.refresh_token_enc:
        return token or ""
    expires = _aware(account.token_expires_at)
    stale = not token or expires is None or expires - REFRESH_SKEW <= _now()
    if not stale:
        return token
    if account.platform == "tiktok":
        return tiktok_refresh(db, account)
    if account.platform == "youtube":
        return youtube_refresh(db, account)
    return token or ""
