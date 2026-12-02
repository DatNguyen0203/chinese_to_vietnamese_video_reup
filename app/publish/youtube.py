"""YouTube Shorts upload via Data API v3 resumable upload.

Requirements: OAuth2 client (Google Cloud) with the YouTube Data API v3 enabled,
a token carrying the youtube.upload scope, and a channel to upload to.
Quota: videos.insert costs ~1,600 of the default 10,000 units/day (~6 uploads).

A video is treated as a Short when it is vertical and <= 3 minutes; the `#Shorts`
hashtag in the title/description helps classification. Longer clips are
auto-trimmed to fit the 3-minute limit (178.5s) before upload.
Docs: https://developers.google.com/youtube/v3/guides/using_resumable_upload_protocol

Get/save the channel tokens with: python -m spike.youtube_auth --authorize
"""
from __future__ import annotations

import logging
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx

from .. import config
from ..crypto import decrypt
from ..media import probe_duration, trim
from ..schedule import describe, to_iso8601_z
from .base import Publisher, PublishResult

log = logging.getLogger(__name__)

UPLOAD_INIT = "https://www.googleapis.com/upload/youtube/v3/videos"
# YouTube needs a little lead time and caps scheduling at ~100 days.
SCHEDULE_MIN_LEAD = timedelta(minutes=2)
SCHEDULE_MAX_LEAD = timedelta(days=100)
# `-c copy` cuts on the nearest keyframe, so aim slightly under the 3 min limit.
AUTO_TRIM_MARGIN = 1.5


class YouTubePublisher(Publisher):
    platform = "youtube"
    supports_scheduling = True

    def publish(self, video_path, title, caption, hashtags, account,
                scheduled_at: datetime | None = None) -> PublishResult:
        token = decrypt(account.access_token_enc)
        if not token:
            return PublishResult(False, error="No YouTube access token on account")

        path = Path(video_path)
        if not path.is_file():
            return PublishResult(False, error=f"video not found: {path}")
        default_title = (title or path.stem)[:100]
        try:
            duration = probe_duration(path)
        except Exception:  # noqa: BLE001 - ffprobe missing: let YouTube decide
            duration = 0.0
        # Shorts are capped at 3 minutes. Anything longer is auto-trimmed here
        # (only for YouTube; the caller keeps the original for other platforms),
        # mirroring what the Facebook publisher does for its 90s reel limit.
        if duration > config.YOUTUBE_SHORTS_MAX_SECONDS:
            trimmed_path = path.with_name(f"{path.stem}_yt_trimmed{path.suffix}")
            target = config.YOUTUBE_SHORTS_MAX_SECONDS - AUTO_TRIM_MARGIN
            log.warning("youtube: video is %.1fs (> %.0fs); auto-trimming to %.1fs -> %s",
                        duration, config.YOUTUBE_SHORTS_MAX_SECONDS, target,
                        trimmed_path.name)
            try:
                trim(path, trimmed_path, target)
                new_duration = probe_duration(trimmed_path)
                if new_duration > config.YOUTUBE_SHORTS_MAX_SECONDS:
                    # Keyframe cut overshot: re-encode exactly at the limit.
                    log.warning("youtube: remuxed trim is still %.2fs; re-encoding precisely",
                                new_duration)
                    trim(path, trimmed_path,
                         config.YOUTUBE_SHORTS_MAX_SECONDS - 0.5, precise=True)
                    new_duration = probe_duration(trimmed_path)
            except Exception as exc:  # noqa: BLE001 - surface as a publish failure
                return PublishResult(False, error=f"auto-trim failed: {exc}")
            if new_duration > config.YOUTUBE_SHORTS_MAX_SECONDS:
                return PublishResult(
                    False,
                    error=(f"auto-trim left {new_duration:.2f}s, still over the "
                           f"{config.YOUTUBE_SHORTS_MAX_SECONDS:.0f}s Shorts limit"),
                )
            log.info("youtube: trimmed %.1fs -> %.1fs for the upload", duration, new_duration)
            path, duration = trimmed_path, new_duration

        size = path.stat().st_size
        desc = f"{caption}\n\n{hashtags}\n#Shorts".strip()
        privacy = config.YOUTUBE_PRIVACY
        schedule = None
        if scheduled_at is not None:
            schedule = scheduled_at.astimezone(timezone.utc)
            lead = schedule - datetime.now(timezone.utc)
            if lead < SCHEDULE_MIN_LEAD:
                # Rendering ran late (or the slot already passed). YouTube would
                # reject that publishAt, but losing the upload is worse than
                # losing the timing: publish it now instead of failing.
                log.warning("youtube: %s is less than %d min away; publishing now instead",
                            describe(schedule, config.TIMEZONE),
                            int(SCHEDULE_MIN_LEAD.total_seconds() // 60))
                schedule = None
            elif lead > SCHEDULE_MAX_LEAD:
                return PublishResult(
                    False,
                    error=f"schedule more than {SCHEDULE_MAX_LEAD.days} days out; "
                          f"YouTube rejects it",
                )
            else:
                # The API requires a non-public video when publishAt is used; the
                # video flips to the configured privacy automatically at that time.
                privacy = "private"
        body = {
            "snippet": {
                "title": default_title,
                "description": desc[:4900],
                "categoryId": config.YOUTUBE_CATEGORY_ID,
            },
            "status": {
                "privacyStatus": privacy,
                "selfDeclaredMadeForKids": False,
            },
        }
        if schedule:
            body["status"]["publishAt"] = to_iso8601_z(schedule)
        started = time.monotonic()
        log.info("youtube: publishing %s (%.1f MB, %.1fs) as %s%s",
                 path.name, size / 1e6, duration, privacy,
                 f", scheduled for {describe(schedule, config.TIMEZONE)}" if schedule else "")
        timeout = httpx.Timeout(600.0, connect=60.0, write=600.0, read=600.0)
        try:
            with httpx.Client(timeout=timeout) as client:
                # Phase 1: open a resumable session and get its upload URL.
                t = time.monotonic()
                init = client.post(
                    UPLOAD_INIT,
                    params={"uploadType": "resumable", "part": "snippet,status"},
                    headers={
                        "Authorization": f"Bearer {token}",
                        "Content-Type": "application/json; charset=UTF-8",
                        "X-Upload-Content-Type": "video/mp4",
                        "X-Upload-Content-Length": str(size),
                    },
                    json=body,
                )
                if init.status_code == 401:
                    return PublishResult(False, error="youtube rejected the token (401): "
                                                      "refresh it with spike/youtube_auth --check")
                if init.status_code == 403 and "quota" in init.text.lower():
                    return PublishResult(False, error=f"youtube quota exceeded: {init.text[:300]}")
                if init.status_code not in (200, 201):
                    return PublishResult(False, error=f"init failed {init.status_code}: {init.text[:300]}")
                location = init.headers.get("Location")
                if not location:
                    return PublishResult(False, error="no resumable upload Location header")
                log.info("youtube: session opened in %.1fs", time.monotonic() - t)

                # Phase 2: PUT the bytes at the session URL (explicit length, so
                # no chunked encoding - YouTube rejects that for resumable uploads).
                t = time.monotonic()
                put = client.put(
                    location,
                    content=path.read_bytes(),
                    headers={"Content-Type": "video/mp4",
                             "Content-Length": str(size)},
                )
                if put.status_code not in (200, 201):
                    return PublishResult(False, error=f"upload failed {put.status_code}: {put.text[:300]}")
                elapsed = max(time.monotonic() - t, 1e-6)
                log.info("youtube: uploaded %.1f MB in %.1fs (%.1f Mbit/s)",
                         size / 1e6, elapsed, (size * 8 / 1e6) / elapsed)
                payload = put.json() if put.content else {}
                video_id = payload.get("id")
                if not video_id:
                    return PublishResult(False, error=f"no video id in response: {put.text[:300]}")
                # Uploaded videos are processed asynchronously; status starts
                # as "uploaded" and flips to "processed".
                log.info("youtube: video %s created after %.1fs%s", video_id,
                         time.monotonic() - started,
                         f", scheduled for {describe(schedule, config.TIMEZONE)}"
                         if schedule else " (processing continues server-side)")
        except httpx.HTTPError as exc:
            return PublishResult(False, error=f"youtube request failed: {exc}")
        return PublishResult(True, platform_post_id=video_id)

