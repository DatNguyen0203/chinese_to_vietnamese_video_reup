"""Retry only the FAILED platform posts of an existing video.

The pipeline marks a video SCHEDULED/PUBLISHED when *any* platform succeeds, so a
video can end up "done" while TikTok or YouTube never posted (e.g. YouTube
rejected a >180s clip, or TikTok dropped the upload). This command re-runs just
those failed platforms:

* reuses the stored title/caption/hashtags (no LLM call, no extra cost),
* never touches posts that already PUBLISHED/SCHEDULED (e.g. a scheduled FB reel),
* reuses the video's future publish time unless --at / --now says otherwise.

Usage:
  python -m spike.retry_posts --list-failed
  python -m spike.retry_posts --source-id 7607011935167727732 --platforms tiktok,youtube
  python -m spike.retry_posts --video-id 8 --at "17:00" --dry-run
"""
from __future__ import annotations

import argparse
import logging
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import config, tokens  # noqa: E402
from app.db import Session, init_db  # noqa: E402
from app.models import DestinationAccount, Post, Video  # noqa: E402
from app.publish.base import get_publisher  # noqa: E402
from app.schedule import as_utc, describe, parse_schedule  # noqa: E402

RETRYABLE = ("FAILED",)


def _resolve_video(db, video_id: int | None, source_id: str | None) -> Video:
    if video_id is not None:
        video = db.get(Video, video_id)
    elif source_id:
        video = (db.query(Video).filter_by(source_video_id=source_id)
                 .order_by(Video.id.desc()).first())
    else:
        raise SystemExit("pass --video-id or --source-id (or --list-failed)")
    if video is None:
        raise SystemExit("video not found")
    return video


def latest_failed_posts(db, video: Video, platforms: list[str] | None) -> dict[str, Post]:
    """Latest FAILED post per platform for this video."""
    query = db.query(Post).filter(Post.video_id == video.id, Post.status.in_(RETRYABLE))
    if platforms:
        query = query.filter(Post.platform.in_(platforms))
    latest: dict[str, Post] = {}
    for post in query.order_by(Post.id).all():
        latest[post.platform] = post  # last write wins -> newest row
    return latest


def plan_schedule(video: Video, at: str | None, tz_name: str, force_now: bool) -> datetime | None:
    """--at wins, then the video's future target, else publish immediately."""
    if force_now:
        return None
    if at:
        return parse_schedule(at, tz_name)
    scheduled = as_utc(video.publish_scheduled_at)
    if scheduled and scheduled > datetime.now(timezone.utc):
        return scheduled
    return None


def _status_for(result_ok: bool, dry_run: bool, scheduled_at, supports_scheduling: bool) -> str:
    if not result_ok:
        return "FAILED"
    if dry_run:
        return "DRY_RUN"
    if scheduled_at is not None and supports_scheduling:
        return "SCHEDULED"
    return "PUBLISHED"


def retry_video(db, video: Video, platforms: list[str] | None, scheduled_at,
                dry_run: bool, out=print) -> dict:
    failed = latest_failed_posts(db, video, platforms)
    if not failed:
        out("no failed posts to retry")
        return {"retried": 0, "succeeded": 0, "failed": 0}

    if not video.final_path or not Path(video.final_path).is_file():
        raise SystemExit(f"rendered video missing for video {video.id}: {video.final_path}")

    when = describe(scheduled_at, config.TIMEZONE) if scheduled_at else "publish now"
    out(f"video {video.id} ({video.source_video_id}): retrying "
        f"{', '.join(sorted(failed))} at {when}")
    succeeded = 0
    for platform, post in sorted(failed.items()):
        account = db.get(DestinationAccount, post.account_id)
        if account is None:
            out(f"  {platform}: account {post.account_id} no longer exists -> skipped")
            continue
        account_dry = not account.access_token_enc
        effective_dry = dry_run or account_dry
        if dry_run:
            out(f"  {platform}: would republish as {post.title!r} (dry run)")
            continue
        try:
            if not account_dry and platform in ("tiktok", "youtube"):
                tokens.ensure_valid_token(db, account)
        except Exception as exc:  # noqa: BLE001 - record and keep going
            post.status = "FAILED"
            post.error = f"token_refresh_failed: {exc}"
            db.commit()
            out(f"  {platform}: FAILED (token refresh: {exc})")
            continue

        publisher = get_publisher(platform, dry_run=effective_dry)
        result = publisher.publish(video.final_path, post.title or "", post.caption or "",
                                   post.hashtags or "", account, scheduled_at=scheduled_at)
        status = _status_for(result.ok, effective_dry, scheduled_at,
                             publisher.supports_scheduling)
        post.status = status
        post.error = result.error
        post.platform_post_id = result.platform_post_id
        post.posted_at = datetime.now(timezone.utc) if result.ok else None
        db.commit()
        if result.ok:
            succeeded += 1
            out(f"  {platform}: {status} id={result.platform_post_id}")
        else:
            out(f"  {platform}: FAILED ({result.error})")

    _refresh_video_status(db, video)
    return {"retried": len(failed), "succeeded": succeeded,
            "failed": len(failed) - succeeded}


def _refresh_video_status(db, video: Video) -> None:
    """Recompute the video status from every post, leaving non-published alone."""
    statuses = [p.status for p in db.query(Post).filter(Post.video_id == video.id).all()]
    if "PUBLISHED" in statuses:
        video.status = "PUBLISHED"
    elif "SCHEDULED" in statuses:
        video.status = "SCHEDULED"
    video.published_at = datetime.now(timezone.utc)
    db.commit()


def list_failed(db) -> None:
    rows = (db.query(Post).filter(Post.status.in_(RETRYABLE))
            .order_by(Post.video_id, Post.id).all())
    if not rows:
        print("no failed posts")
        return
    print(f"{'video':>5}  {'post':>4}  {'platform':<9} error")
    for post in rows:
        print(f"{post.video_id:>5}  {post.id:>4}  {post.platform:<9} {(post.error or '')[:70]}")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Retry only the failed platform posts of a video")
    ap.add_argument("--video-id", type=int, default=None)
    ap.add_argument("--source-id", default=None, help="Douyin video id (source_video_id)")
    ap.add_argument("--platforms", default=None,
                    help="comma separated subset to retry (default: all failed)")
    ap.add_argument("--at", default=None, metavar="TIME",
                    help="publish at this local time instead of the video's target")
    ap.add_argument("--now", action="store_true", help="publish immediately, ignore the target")
    ap.add_argument("--timezone", default=config.TIMEZONE, metavar="IANA")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--list-failed", action="store_true")
    args = ap.parse_args(argv)

    # Show the publishers' phase/timing logs; quiet httpx (it logs full URLs,
    # which would leak access tokens).
    logging.basicConfig(level=logging.INFO, format="%(message)s", stream=sys.stderr)
    logging.getLogger("httpx").setLevel(logging.WARNING)

    init_db()
    db = Session()
    try:
        if args.list_failed:
            list_failed(db)
            return 0

        video = _resolve_video(db, args.video_id, args.source_id)
        platforms = None
        if args.platforms:
            platforms = [p.strip().lower() for p in args.platforms.split(",") if p.strip()]
        scheduled_at = plan_schedule(video, args.at, args.timezone, args.now)
        result = retry_video(db, video, platforms, scheduled_at, args.dry_run)
        if args.dry_run:
            print(f"\n(dry run - {result['retried']} post(s) would be retried)")
            return 0
        print(f"\nretried {result['retried']}: {result['succeeded']} ok, "
              f"{result['failed']} still failing")
        return 0 if result["failed"] == 0 else 1
    finally:
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())

