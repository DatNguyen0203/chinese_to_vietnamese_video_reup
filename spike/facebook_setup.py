"""Verify a Facebook token, pick a Page and store it as a destination account.

Usage:
  # See which Pages this token can post to:
  python -m spike.facebook_setup --token EAAB...

  # Save "Sản Phẩm Thú Vị" (set FACEBOOK_APP_ID/SECRET in .env first so the
  # Page token never expires):
  python -m spike.facebook_setup --token EAAB... --page-id 1471212792739145 --save

Graph API Explorer tokens are short-lived (~1-2h). When FACEBOOK_APP_ID and
FACEBOOK_APP_SECRET are set in .env the token is first exchanged for a
long-lived (~60 day) user token; Page tokens minted from it do not expire.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import config  # noqa: E402
from app.crypto import decrypt, encrypt  # noqa: E402
from app.db import Session, init_db  # noqa: E402
from app.models import DestinationAccount  # noqa: E402

GRAPH = f"https://graph.facebook.com/{config.FACEBOOK_GRAPH_VERSION}"


def _get(client: httpx.Client, path: str, **params):
    params.setdefault("access_token", params.pop("token", ""))
    res = client.get(f"{GRAPH}/{path}", params=params)
    if res.status_code != 200:
        raise SystemExit(f"GET {path} failed ({res.status_code}): {res.text[:400]}")
    return res.json()


def extend_token(client: httpx.Client, token: str) -> str:
    """Swap a short-lived user token for a long-lived one when app creds exist."""
    if not (config.FACEBOOK_APP_ID and config.FACEBOOK_APP_SECRET):
        print("! FACEBOOK_APP_ID/FACEBOOK_APP_SECRET not set in .env "
              "-> keeping the short-lived token (expires in ~1-2 hours)")
        return token
    res = client.get(
        f"{GRAPH}/oauth/access_token",
        params={
            "grant_type": "fb_exchange_token",
            "client_id": config.FACEBOOK_APP_ID,
            "client_secret": config.FACEBOOK_APP_SECRET,
            "fb_exchange_token": token,
        },
    )
    if res.status_code != 200:
        print(f"! long-lived exchange failed ({res.status_code}): {res.text[:200]}")
        print("  -> continuing with the short-lived token")
        return token
    data = res.json()
    print(f"* exchanged for a long-lived token (expires_in={data.get('expires_in', 'never')})")
    return data.get("access_token", token)


def inspect_token(client: httpx.Client, token: str) -> tuple[dict, list[dict]]:
    me = _get(client, "me", fields="id,name", token=token)
    try:
        accounts = _get(client, "me/accounts",
                        fields="id,name,category,tasks,access_token", token=token)
    except SystemExit:
        # A Page token exposes no /me/accounts edge; treat it as "no sub-Pages".
        return me, []
    return me, accounts.get("data", [])


def save_page(handle: str, page_id: str, page_token: str) -> int:
    if not config.TOKEN_KEY:
        raise SystemExit("REUP_TOKEN_KEY is not set in .env; cannot encrypt tokens.")
    init_db()
    db = Session()
    try:
        row = db.query(DestinationAccount).filter_by(
            platform="facebook", handle=handle).one_or_none()
        if row is None:
            row = DestinationAccount(platform="facebook", handle=handle)
            db.add(row)
        row.external_id = page_id
        row.access_token_enc = encrypt(page_token)
        row.active = True
        db.commit()
        return row.id
    finally:
        db.close()


def check_page(handle: str | None) -> None:
    """Show the stored Page token's validity/expiry (needs app creds for expiry)."""
    if not config.TOKEN_KEY:
        raise SystemExit("REUP_TOKEN_KEY is not set in .env; cannot decrypt tokens.")
    init_db()
    db = Session()
    try:
        query = db.query(DestinationAccount).filter_by(platform="facebook")
        row = query.filter_by(handle=handle).one_or_none() if handle else None
        if row is None:
            rows = query.all()
            if len(rows) != 1:
                print("multiple/no facebook accounts; pass --handle")
                for r in rows:
                    print(f"  {r.handle!r} (page {r.external_id})")
                raise SystemExit(1)
            row = rows[0]
        token = decrypt(row.access_token_enc)
        if not token:
            raise SystemExit(f"account {row.handle!r} has no token")
        with httpx.Client(timeout=60) as client:
            info = _get(client, row.external_id, fields="name,id", token=token)
            print(f"* Page: {info.get('name')} (ID {info.get('id')})  handle={row.handle!r}")
            if config.FACEBOOK_APP_ID and config.FACEBOOK_APP_SECRET:
                res = client.get(
                    f"{GRAPH}/debug_token",
                    params={"input_token": token,
                            "access_token": f"{config.FACEBOOK_APP_ID}|{config.FACEBOOK_APP_SECRET}"},
                )
                data = (res.json().get("data") or {}) if res.status_code == 200 else {}
                if data:
                    expires = data.get("expires_at") or 0
                    when = "never" if expires == 0 else f"{expires} (unix) -> expires"
                    print(f"* Token valid={data.get('is_valid')} type={data.get('type')} expires={when}")
                    print(f"* scopes={','.join(data.get('scopes') or [])}")
                else:
                    print(f"! debug_token failed {res.status_code}: {res.text[:200]}")
            else:
                print("* Set FACEBOOK_APP_ID/FACEBOOK_APP_SECRET in .env to inspect token expiry.")
    finally:
        db.close()


def main() -> None:
    ap = argparse.ArgumentParser(description="Facebook Page Reels setup helper")
    ap.add_argument("--token", default=None, help="User or Page Access Token (Graph API Explorer)")
    ap.add_argument("--page-id", default=None, help="Target Page ID (needed if you manage several Pages)")
    ap.add_argument("--handle", default=None, help="Handle stored in destination_account")
    ap.add_argument("--save", action="store_true", help="Save the Page credentials to the database")
    ap.add_argument("--check", action="store_true",
                    help="show the stored Page token's validity/expiry and exit")
    args = ap.parse_args()

    if args.check:
        check_page(args.handle)
        return
    if not args.token:
        raise SystemExit("--token is required (or use --check to inspect a saved account)")

    with httpx.Client(timeout=60) as client:
        token = extend_token(client, args.token)
        me, pages = inspect_token(client, token)
        print(f"* Token is valid for: {me.get('name')} (ID: {me.get('id')})")

        target = None
        if pages:
            print(f"\nFound {len(pages)} Facebook Page(s):")
            for idx, page in enumerate(pages, 1):
                mark = "  <- selected" if str(page.get("id")) == str(args.page_id) else ""
                print(f"  [{idx}] {page.get('name')} (ID {page.get('id')}){mark}")
            if args.page_id:
                target = next((p for p in pages if str(p.get("id")) == str(args.page_id)), None)
                if target is None:
                    raise SystemExit(f"Page {args.page_id} is not in this user's Pages.")
            elif len(pages) == 1:
                target = pages[0]
            else:
                print("\nPick one with: --token <TOKEN> --page-id <PAGE_ID> --save")
                return
        else:
            # The token itself already is a Page token.
            print("\nNo sub-Pages listed -> treating the token as a Page token.")
            target = {"id": me.get("id"), "name": me.get("name"), "access_token": token}

        page_id = str(target["id"])
        page_name = target.get("name") or f"page_{page_id}"
        page_token = target.get("access_token") or token
        handle = args.handle or page_name

        # Make sure the Page token really works before storing it.
        verified = _get(client, page_id, fields="name,id", token=page_token)
        print(f"\n* Page token verified for: {verified.get('name')} (ID {verified.get('id')})")

        if not args.save:
            print("\nPass --save to register this Page in destination_account:")
            print(f"  page_id = {page_id}")
            print(f"  handle  = {handle}")
            return

        row_id = save_page(handle, page_id, page_token)
        print(f"\n* Saved destination_account id={row_id} platform=facebook "
              f"handle={handle} external_id={page_id}")
        print("  Publish with:")
        print(f'    python -m spike.publish_now --platform facebook --handle "{handle}" \\')
        print('        --video data/out/video_5_fb.mp4 --title "..." --hashtags "#reels"')


if __name__ == "__main__":
    main()
