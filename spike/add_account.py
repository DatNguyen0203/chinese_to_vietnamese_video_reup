"""Add or update a destination account with encrypted tokens.

Usage:
  python -m spike.add_account --platform tiktok --handle mytiktok --token ACT...
  python -m spike.add_account --platform facebook --handle mypage --external-id PAGE_ID --token PAGE_TOKEN
  python -m spike.add_account --platform instagram --handle myig --external-id IG_USER_ID --token IG_TOKEN

Uses --update to modify an existing account matched by (platform, handle).
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import config  # noqa: E402
from app.crypto import encrypt  # noqa: E402
from app.db import Session, init_db  # noqa: E402
from app.models import DestinationAccount  # noqa: E402


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--platform", required=True, choices=["tiktok", "facebook", "instagram", "youtube"])
    ap.add_argument("--handle", required=True)
    ap.add_argument("--external-id", default=None, help="FB page id / IG user id (optional)")
    ap.add_argument("--token", default=None, help="access token (stored encrypted)")
    ap.add_argument("--refresh-token", default=None)
    ap.add_argument("--niche-id", type=int, default=None)
    ap.add_argument("--voice-preset-id", type=int, default=None)
    ap.add_argument("--posts-per-day", type=int, default=None)
    ap.add_argument("--inactive", action="store_true")
    ap.add_argument("--update", action="store_true", help="update the account matching platform+handle")
    args = ap.parse_args()

    if not config.TOKEN_KEY:
        raise SystemExit("REUP_TOKEN_KEY is not set; cannot encrypt tokens (see .env)")

    init_db()
    db = Session()
    try:
        row = None
        if args.update:
            row = db.query(DestinationAccount).filter_by(
                platform=args.platform, handle=args.handle).one_or_none()
        if row is None:
            row = DestinationAccount(platform=args.platform, handle=args.handle)
            db.add(row)
        if args.external_id:
            row.external_id = args.external_id
        if args.token:
            row.access_token_enc = encrypt(args.token)
        if args.refresh_token:
            row.refresh_token_enc = encrypt(args.refresh_token)
        if args.niche_id is not None:
            row.niche_id = args.niche_id
        if args.voice_preset_id is not None:
            row.voice_preset_id = args.voice_preset_id
        if args.posts_per_day is not None:
            row.posts_per_day = args.posts_per_day
        if args.inactive:
            row.active = False
        db.commit()
        print(f"account id={row.id} platform={row.platform} handle={row.handle} "
              f"external_id={row.external_id} active={row.active} has_token={bool(row.access_token_enc)}")
    finally:
        db.close()


if __name__ == "__main__":
    main()
