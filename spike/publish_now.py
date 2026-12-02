"""Publish one local video file to a saved destination account.

Handy for smoke-testing a platform without running the whole pipeline.

Usage:
  # List saved accounts:
  python -m spike.publish_now --list

  # Publish to a Facebook Page:
  python -m spike.publish_now --platform facebook --handle "Sản Phẩm Thú Vị" \
      --video data/out/video_5_fb.mp4 \
      --title "Mẹo hay mỗi ngày" --caption "Xem hết video nhé!" --hashtags "#reels #xuhuong"

  # Pick the account by id instead of handle:
  python -m spike.publish_now --account-id 3 --video data/out/video_5_fb.mp4
"""
from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import tokens  # noqa: E402
from app.db import Session, init_db  # noqa: E402
from app.models import DestinationAccount  # noqa: E402
from app.publish.base import get_publisher  # noqa: E402


def find_account(db, platform: str | None, handle: str | None, account_id: int | None):
    if account_id is not None:
        return db.get(DestinationAccount, account_id)
    query = db.query(DestinationAccount).filter(DestinationAccount.active.is_(True))
    if platform:
        query = query.filter(DestinationAccount.platform == platform)
    rows = query.all()
    if not rows:
        return None
    if handle:
        exact = next((r for r in rows if r.handle == handle), None)
        if exact:
            return exact
        low = handle.lower()
        return next((r for r in rows if r.handle.lower() == low), None)
    # No handle given: only unambiguous when a single candidate exists.
    return rows[0] if len(rows) == 1 else None


def main() -> None:
    ap = argparse.ArgumentParser(description="Publish a local video to a saved account")
    ap.add_argument("--list", action="store_true", help="list saved destination accounts and exit")
    ap.add_argument("--platform", choices=["tiktok", "facebook", "instagram", "youtube"])
    ap.add_argument("--handle", default=None)
    ap.add_argument("--account-id", type=int, default=None)
    ap.add_argument("--video", default=None, help="path to the rendered mp4")
    ap.add_argument("--title", default="", help="post title / reel description")
    ap.add_argument("--caption", default="")
    ap.add_argument("--hashtags", default="")
    ap.add_argument("--dry-run", action="store_true", help="don't hit the platform API")
    args = ap.parse_args()

    # Show the publisher's phase/timing logs (upload progress) on stderr.
    logging.basicConfig(level=logging.INFO, format="%(message)s", stream=sys.stderr)
    # httpx logs every request URL at INFO, which would leak the access token.
    logging.getLogger("httpx").setLevel(logging.WARNING)

    init_db()
    db = Session()
    try:
        if args.list:
            rows = db.query(DestinationAccount).all()
            if not rows:
                print("no destination accounts saved")
            for row in rows:
                print(f"[{row.id}] {row.platform:<9} handle={row.handle!r} "
                      f"external_id={row.external_id} token={'yes' if row.access_token_enc else 'no'} "
                      f"active={row.active}")
            return

        if not args.video:
            raise SystemExit("--video is required (or use --list)")

        account = find_account(db, args.platform, args.handle, args.account_id)
        if account is None:
            print("could not resolve a single account; pass --platform/--handle or --account-id")
            print("saved accounts:")
            for row in db.query(DestinationAccount).all():
                print(f"  [{row.id}] {row.platform} {row.handle!r} "
                      f"(token={'yes' if row.access_token_enc else 'no'}, active={row.active})")
            raise SystemExit(1)

        if not Path(args.video).is_file():
            raise SystemExit(f"video not found: {args.video}")

        dry_run = args.dry_run or not account.access_token_enc
        if not dry_run and account.platform in ("tiktok", "youtube"):
            try:
                tokens.ensure_valid_token(db, account)
            except RuntimeError as exc:
                print(f"FAILED: token refresh: {exc}", flush=True)
                raise SystemExit(1) from exc
        print(f"publishing {args.video} -> {account.platform}/{account.handle} "
              f"(dry_run={dry_run})", flush=True)
        publisher = get_publisher(account.platform, dry_run=dry_run)
        result = publisher.publish(args.video, args.title, args.caption, args.hashtags, account)
        if result.ok:
            print(f"OK post id = {result.platform_post_id}", flush=True)
        else:
            print(f"FAILED: {result.error}", flush=True)
            raise SystemExit(1)
    finally:
        db.close()


if __name__ == "__main__":
    main()
