"""YouTube (Shorts) OAuth helper: authorize a channel and store its tokens.

Setup once in Google Cloud Console:
  1. Create a project, then enable "YouTube Data API v3"
     (APIs & Services > Library).
  2. OAuth consent screen: External, add your Google account as a test user.
     While the app is in "Testing", refresh tokens expire after 7 days.
  3. Credentials > Create credentials > OAuth client ID > Web application, and
     add the redirect URI below to "Authorized redirect URIs" verbatim:
        http://localhost:8080/oauth2callback
  4. Put the client id/secret in .env as REUP_YOUTUBE_CLIENT_ID /
     REUP_YOUTUBE_CLIENT_SECRET (legacy YOUTUBE_* names still work).

Usage:
  # Prints the consent URL, then waits on the redirect URI for the code:
  python -m spike.youtube_auth --authorize --serve --handle mychannel

  # Or paste the whole address-bar URL / bare code afterwards:
  python -m spike.youtube_auth --authorize
  python -m spike.youtube_auth --code "http://localhost:8080/oauth2callback?code=..." --handle mychannel

  # Refresh the access token and show the channel it belongs to:
  python -m spike.youtube_auth --check --handle mychannel
"""
from __future__ import annotations

import argparse
import secrets
import sys
import time
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlparse

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import config, tokens  # noqa: E402
from app.crypto import encrypt  # noqa: E402
from app.db import Session, init_db  # noqa: E402
from app.models import DestinationAccount  # noqa: E402

AUTHORIZE_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
CHANNELS_URL = "https://www.googleapis.com/youtube/v3/channels"
# youtube.upload posts the video; youtube.readonly resolves the channel identity.
DEFAULT_SCOPE = ("https://www.googleapis.com/auth/youtube.upload "
                 "https://www.googleapis.com/auth/youtube.readonly")


def _require_config() -> None:
    missing = [
        name for name, value in (
            ("REUP_YOUTUBE_CLIENT_ID", config.YOUTUBE_CLIENT_ID),
            ("REUP_YOUTUBE_CLIENT_SECRET", config.YOUTUBE_CLIENT_SECRET),
            ("REUP_YOUTUBE_REDIRECT_URI", config.YOUTUBE_REDIRECT_URI),
        ) if not value
    ]
    if missing:
        raise SystemExit(f"{', '.join(missing)} not set in .env")


def build_authorize_url(state: str, scope: str = DEFAULT_SCOPE) -> str:
    _require_config()
    query = urlencode({
        "client_id": config.YOUTUBE_CLIENT_ID,
        "redirect_uri": config.YOUTUBE_REDIRECT_URI,
        "response_type": "code",
        "scope": scope,
        # access_type=offline + prompt=consent are what make Google return a
        # refresh token (it is skipped on repeat authorizations otherwise).
        "access_type": "offline",
        "prompt": "consent",
        "include_granted_scopes": "true",
        "state": state,
    })
    return f"{AUTHORIZE_URL}?{query}"


def extract_code(value: str) -> tuple[str, str | None]:
    """Accept a bare authorization code or the full redirect URL."""
    if "://" in value:
        params = parse_qs(urlparse(value).query)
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


def serve_and_capture(timeout: int = 300) -> tuple[str, str | None]:
    """Listen on the configured redirect URI until Google redirects back."""
    redirect = urlparse(config.YOUTUBE_REDIRECT_URI)
    host = redirect.hostname or "localhost"
    port = redirect.port or 8080
    path = redirect.path or "/"
    captured: dict = {}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802 - stdlib naming
            parsed = urlparse(self.path)
            if parsed.path != path:
                self.send_response(404)
                self.end_headers()
                return
            captured["params"] = parse_qs(parsed.query)
            body = (b"<h2>YouTube authorization received.</h2>"
                    b"<p>You can close this tab and return to the terminal.</p>")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):  # silence per-request stderr noise
            return

    print(f"\nWaiting for the redirect on http://{host}:{port}{path} "
          f"(Ctrl-C to abort, {timeout}s timeout)...", flush=True)
    httpd = HTTPServer((host, port), Handler)
    httpd.timeout = 5
    deadline = time.monotonic() + timeout
    try:
        while "params" not in captured and time.monotonic() < deadline:
            httpd.handle_request()
    finally:
        httpd.server_close()
    params = captured.get("params") or {}
    if params.get("error"):
        raise SystemExit(
            f"authorization failed: {params['error'][0]} "
            f"{params.get('error_description', [''])[0]}"
        )
    code = (params.get("code") or [""])[0]
    if not code:
        raise SystemExit("timed out without receiving an authorization code")
    return code, (params.get("state") or [None])[0]


def exchange_code(code: str) -> dict:
    _require_config()
    res = httpx.post(
        TOKEN_URL,
        data={
            "client_id": config.YOUTUBE_CLIENT_ID,
            "client_secret": config.YOUTUBE_CLIENT_SECRET,
            "code": code,
            "grant_type": "authorization_code",
            "redirect_uri": config.YOUTUBE_REDIRECT_URI,
        },
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        timeout=30,
    )
    if res.status_code != 200:
        raise SystemExit(f"token exchange failed {res.status_code}: {res.text[:400]}")
    data = res.json()
    if not data.get("access_token"):
        raise SystemExit(f"no access_token in response: {data}")
    if not data.get("refresh_token"):
        print("! Google did not return a refresh token. Re-run --authorize and make sure "
              "the consent screen prompts again (prompt=consent is sent automatically).")
    return data


def fetch_channel(access_token: str) -> dict:
    res = httpx.get(
        CHANNELS_URL,
        params={"part": "snippet,contentDetails", "mine": "true"},
        headers={"Authorization": f"Bearer {access_token}"},
        timeout=30,
    )
    if res.status_code != 200:
        raise SystemExit(f"channel lookup failed {res.status_code}: {res.text[:400]}")
    items = res.json().get("items") or []
    if not items:
        raise SystemExit("this Google account has no YouTube channel; create one first")
    return items[0]


def save_account(handle: str, data: dict, channel: dict, update: bool = False):
    if not config.TOKEN_KEY:
        raise SystemExit("REUP_TOKEN_KEY is not set; cannot encrypt tokens (see .env)")
    init_db()
    db = Session()
    try:
        row = None
        if update:
            row = db.query(DestinationAccount).filter_by(
                platform="youtube", handle=handle).one_or_none()
        if row is None:
            row = DestinationAccount(platform="youtube", handle=handle)
            db.add(row)
        row.external_id = channel.get("id")
        row.access_token_enc = encrypt(data["access_token"])
        if data.get("refresh_token"):
            row.refresh_token_enc = encrypt(data["refresh_token"])
        expires_in = int(data.get("expires_in") or 0)
        if expires_in:
            row.token_expires_at = datetime.now(timezone.utc) + timedelta(seconds=expires_in)
        row.active = True
        db.commit()
        return row
    finally:
        db.close()


def check_account(handle: str) -> None:
    init_db()
    db = Session()
    try:
        row = db.query(DestinationAccount).filter_by(
            platform="youtube", handle=handle).one_or_none()
        if row is None:
            raise SystemExit(f"no youtube account with handle {handle!r}")
        token = tokens.ensure_valid_token(db, row)
        if not token:
            raise SystemExit("account has no access token; run --authorize first")
        channel = fetch_channel(token)
        snippet = channel.get("snippet") or {}
        print(f"OK token valid for handle={handle}")
        print(f"  channel      = {snippet.get('title')}")
        print(f"  channel_id   = {channel.get('id')}")
        print(f"  privacy      = {config.YOUTUBE_PRIVACY} (REUP_YOUTUBE_PRIVACY)")
        print(f"  access exp   = {row.token_expires_at}")
        print(f"  refresh token stored: {bool(row.refresh_token_enc)}")
    finally:
        db.close()


def main() -> None:
    ap = argparse.ArgumentParser(description="YouTube Shorts OAuth helper")
    ap.add_argument("--authorize", action="store_true", help="print the Google consent URL")
    ap.add_argument("--serve", action="store_true",
                    help="with --authorize: wait on the redirect URI and exchange automatically")
    ap.add_argument("--code", default=None, help="authorization code or full redirect URL")
    ap.add_argument("--check", action="store_true", help="refresh + verify a saved account")
    ap.add_argument("--handle", default=None, help="account handle to save (e.g. mychannel)")
    ap.add_argument("--scope", default=DEFAULT_SCOPE)
    ap.add_argument("--state", default=None)
    ap.add_argument("--update", action="store_true", help="update an existing account")
    ap.add_argument("--timeout", type=int, default=300, help="seconds to wait in --serve mode")
    args = ap.parse_args()

    if args.check:
        if not args.handle:
            raise SystemExit("--handle is required with --check")
        check_account(args.handle)
        return

    if args.authorize or not args.code:
        state = args.state or secrets.token_urlsafe(24)
        url = build_authorize_url(state, args.scope)  # fails fast when unconfigured
        print("1) Open this URL, pick the Google account that owns the channel, and approve:\n")
        print(url)
        print("\n   If you get \"Error 403: access_denied / has not completed the Google"
              "\n   verification process\", the signed-in account is not an approved tester:"
              "\n   Google Cloud Console > APIs & Services > OAuth consent screen > Audience"
              "\n   > Test users > + Add users > add that exact Gmail address > Save."
              "\n   (Use an Incognito window to avoid picking the wrong Google account.)")
        if not args.serve:
            print(f"\n2) The browser lands on {config.YOUTUBE_REDIRECT_URI}?code=...&state=...")
            print("3) Copy the whole address-bar URL and run:")
            print('   python -m spike.youtube_auth --code "<pasted-url>" --handle <your_handle>')
            print("\nTip: add --serve to capture the code automatically.")
            return
        code, returned_state = serve_and_capture(args.timeout)
    else:
        code, returned_state = extract_code(args.code)

    if args.state and returned_state and args.state != returned_state:
        raise SystemExit("state mismatch - start over with --authorize")
    handle = args.handle
    if not handle:
        raise SystemExit("--handle is required when exchanging a code")
    data = exchange_code(code)
    channel = fetch_channel(data["access_token"])
    row = save_account(handle, data, channel, update=args.update)
    print(f"\naccount id={row.id} platform=youtube handle={row.handle}")
    print(f"  channel   = {(channel.get('snippet') or {}).get('title')}")
    print(f"  channel_id= {row.external_id}")
    print(f"  scope     = {data.get('scope')}")
    print(f"  access exp= {row.token_expires_at} (refreshed automatically)")
    print(f"  privacy   = {config.YOUTUBE_PRIVACY} (REUP_YOUTUBE_PRIVACY)")


if __name__ == "__main__":
    main()
