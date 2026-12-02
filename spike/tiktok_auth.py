"""TikTok OAuth helper: build the authorize URL, exchange the code, save the account.

Fill these in .env first (from https://developers.tiktok.com > Manage apps):

    REUP_TIKTOK_CLIENT_KEY=aw...
    REUP_TIKTOK_CLIENT_SECRET=...
    REUP_TIKTOK_REDIRECT_URI=https://your.domain/tiktok/callback

The redirect URI must be an absolute, static https URL registered in the app's
Login Kit settings. It does not need a running server: after authorizing, copy
the `code` query parameter out of the browser address bar.

Usage:
    python -m spike.tiktok_auth --authorize                  # prints the login URL
    python -m spike.tiktok_auth --code "<code-or-full-url>" --handle mytiktok
    python -m spike.tiktok_auth --code ... --handle ... --update
"""
from __future__ import annotations

import argparse
import secrets
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlparse

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import config  # noqa: E402
from app.crypto import encrypt  # noqa: E402
from app.db import Session, init_db  # noqa: E402
from app.models import DestinationAccount  # noqa: E402

AUTHORIZE_URL = "https://www.tiktok.com/v2/auth/authorize/"
TOKEN_URL = "https://open.tiktokapis.com/v2/oauth/token/"
USERINFO_URL = "https://open.tiktokapis.com/v2/user/info/"
# user.info.basic -> profile/open_id; video.publish -> Direct Post.
# Use video.upload instead of video.publish to send the clip to the user's
# TikTok inbox (they finish posting in-app, which works before app audit).
DEFAULT_SCOPE = "user.info.basic,video.publish,video.upload"


def build_authorize_url(state: str, scope: str = DEFAULT_SCOPE) -> str:
    missing = [
        name for name, value in (
            ("REUP_TIKTOK_CLIENT_KEY", config.TIKTOK_CLIENT_KEY),
            ("REUP_TIKTOK_REDIRECT_URI", config.TIKTOK_REDIRECT_URI),
        ) if not value
    ]
    if missing:
        raise SystemExit(f"{', '.join(missing)} not set in .env")
    query = urlencode({
        "client_key": config.TIKTOK_CLIENT_KEY,
        "response_type": "code",
        "scope": scope,
        "redirect_uri": config.TIKTOK_REDIRECT_URI,
        "state": state,
    })
    return f"{AUTHORIZE_URL}?{query}"


def extract_code(value: str) -> tuple[str, str | None]:
    """Accept a bare authorization code or the full redirect URL."""
    if "://" in value:
        parsed = urlparse(value)
        params = parse_qs(parsed.query)
        if params.get("error"):
            raise SystemExit(
                f"authorization failed: {params['error'][0]} "
                f"{params.get('error_description', [''])[0]}"
            )
        code = (params.get("code") or [""])[0]
        if not code:
            raise SystemExit("no `code` query parameter in that URL")
        return code, (params.get("state") or [None])[0]
    return value.strip(), None


def exchange_code(code: str) -> dict:
    missing = [
        name for name, value in (
            ("REUP_TIKTOK_CLIENT_KEY", config.TIKTOK_CLIENT_KEY),
            ("REUP_TIKTOK_CLIENT_SECRET", config.TIKTOK_CLIENT_SECRET),
            ("REUP_TIKTOK_REDIRECT_URI", config.TIKTOK_REDIRECT_URI),
        ) if not value
    ]
    if missing:
        raise SystemExit(f"{', '.join(missing)} not set in .env")
    res = httpx.post(
        TOKEN_URL,
        data={
            "client_key": config.TIKTOK_CLIENT_KEY,
            "client_secret": config.TIKTOK_CLIENT_SECRET,
            "code": code,
            "grant_type": "authorization_code",
            "redirect_uri": config.TIKTOK_REDIRECT_URI,
        },
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        timeout=30,
    )
    if res.status_code != 200:
        raise SystemExit(f"token exchange failed {res.status_code}: {res.text[:500]}")
    data = res.json()
    if not data.get("access_token"):
        raise SystemExit(f"token exchange returned no access_token: {data}")
    return data


def save_account(handle: str, data: dict, update: bool = False) -> DestinationAccount:
    init_db()
    db = Session()
    try:
        row = None
        if update:
            row = db.query(DestinationAccount).filter_by(
                platform="tiktok", handle=handle).one_or_none()
        if row is None:
            row = DestinationAccount(platform="tiktok", handle=handle)
            db.add(row)
        row.access_token_enc = encrypt(data["access_token"])
        if data.get("refresh_token"):
            row.refresh_token_enc = encrypt(data["refresh_token"])
        expires_in = int(data.get("expires_in") or 0)
        if expires_in:
            row.token_expires_at = datetime.now(timezone.utc) + timedelta(seconds=expires_in)
        if data.get("open_id"):
            row.external_id = data["open_id"]
        db.commit()
        db.refresh(row)
        return row
    finally:
        db.close()


def check_account(handle: str) -> None:
    """Verify the stored token works and print the authorized TikTok identity."""
    from app import tokens  # local import keeps the module import-light

    init_db()
    db = Session()
    try:
        row = db.query(DestinationAccount).filter_by(
            platform="tiktok", handle=handle).one_or_none()
        if row is None:
            raise SystemExit(f"no tiktok account with handle {handle!r}")
        token = tokens.ensure_valid_token(db, row)
        if not token:
            raise SystemExit("account has no access token; run --authorize first")
        # Note: TikTok v2 API requires user.info.profile for `username`, while
        # user.info.basic only provides open_id, display_name, avatar_url, union_id.
        res = httpx.get(
            USERINFO_URL,
            params={"fields": "open_id,display_name,avatar_url"},
            headers={"Authorization": f"Bearer {token}"},
            timeout=30,
        )
        if res.status_code != 200:
            raise SystemExit(f"user info failed {res.status_code}: {res.text[:400]}")
        info = (res.json().get("data") or {}).get("user") or {}
        if not info:
            raise SystemExit(f"unexpected response: {res.text[:400]}")
        print(f"OK token valid for handle={handle}")
        print(f"  username     = {info.get('username')}")
        print(f"  display_name = {info.get('display_name')}")
        print(f"  open_id      = {info.get('open_id')}")
        print(f"  privacy      = {config.TIKTOK_PRIVACY}")
    finally:
        db.close()


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--authorize", action="store_true", help="print the TikTok login URL")
    ap.add_argument("--code", default=None, help="authorization code or full redirect URL")
    ap.add_argument("--check", action="store_true", help="verify a saved account's token")
    ap.add_argument("--handle", default=None, help="account handle to save (e.g. mytiktok)")
    ap.add_argument("--scope", default=DEFAULT_SCOPE)
    ap.add_argument("--state", default=None, help="state you passed to --authorize")
    ap.add_argument("--update", action="store_true", help="update an existing account")
    args = ap.parse_args()

    if args.check:
        if not args.handle:
            raise SystemExit("--handle is required with --check")
        check_account(args.handle)
        return

    if args.authorize or not args.code:
        state = args.state or secrets.token_urlsafe(24)
        print("1) Open this URL, log in as the target TikTok account, and approve:\n")
        print(build_authorize_url(state, args.scope))
        print(f"\n2) Your browser lands on {config.TIKTOK_REDIRECT_URI}?code=...&state=...")
        print("3) Copy the whole address-bar URL and run:\n")
        print('   python -m spike.tiktok_auth --code "<pasted-url>" --handle <your_handle>')
        return

    if not args.handle:
        raise SystemExit("--handle is required when exchanging a code")

    code, returned_state = extract_code(args.code)
    if args.state and returned_state and args.state != returned_state:
        raise SystemExit("state mismatch - start over with --authorize")
    data = exchange_code(code)
    row = save_account(args.handle, data, update=args.update)
    print(f"account id={row.id} platform=tiktok handle={row.handle}")
    print(f"  open_id   = {row.external_id}")
    print(f"  scopes    = {data.get('scope')}")
    print(f"  token exp = {row.token_expires_at} "
          f"(refresh token stored: {bool(row.refresh_token_enc)})")
    print(f"  privacy   = {config.TIKTOK_PRIVACY} (REUP_TIKTOK_PRIVACY)")


if __name__ == "__main__":
    main()
