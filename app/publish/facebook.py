"""Facebook Reels via Graph API (Page video_reels).

Flow (https://developers.facebook.com/docs/video-api/guides/reels-publishing):
  1. POST /{page_id}/video_reels  upload_phase=start   -> video_id + upload_url
  2. POST {upload_url}            raw bytes            -> rupload.facebook.com
  3. POST /{page_id}/video_reels  upload_phase=finish  -> publishes the reel

Requirements: Facebook Page you manage, page token with CREATE_CONTENT, and the
pages_show_list + pages_read_engagement + pages_manage_posts permissions.
Media limits: mp4, 9:16, >=540x960, 3-90 seconds, 24-60 fps.

Get/save the Page token with: python -m spike.facebook_setup --token ... --save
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
from ..schedule import describe, to_unix
from .base import Publisher, PublishResult

log = logging.getLogger(__name__)

GRAPH = f"https://graph.facebook.com/{config.FACEBOOK_GRAPH_VERSION}"
STATUS_POLL_INTERVAL = 5.0
STATUS_POLL_ATTEMPTS = 12
# Meta accepts scheduled_publish_time between 10 minutes and 75 days out.
SCHEDULE_MIN_LEAD = timedelta(minutes=10)
SCHEDULE_MAX_LEAD = timedelta(days=75)
# `-c copy` cuts on the nearest keyframe, so aim slightly under the hard limit.
AUTO_TRIM_MARGIN = 1.5


class FacebookPublisher(Publisher):
    platform = "facebook"
    supports_scheduling = True

    def publish(self, video_path, title, caption, hashtags, account,
                scheduled_at: datetime | None = None) -> PublishResult:
        token = decrypt(account.access_token_enc)
        page_id = account.external_id
        if not token or not page_id:
            return PublishResult(False, error="Missing Facebook page id or token")

        path = Path(video_path)
        if not path.is_file():
            return PublishResult(False, error=f"video not found: {path}")

        # Meta rejects reels shorter than 3s or longer than 90s. A too-long reel
        # is auto-trimmed here (only for Facebook; the caller keeps the original
        # for TikTok/YouTube), a too-short one is treated as a pipeline error.
        try:
            duration = probe_duration(path)
        except Exception:  # noqa: BLE001 - ffprobe missing/unreadable: let Meta decide
            duration = 0.0
        trimmed_path = None
        if duration and duration > config.FACEBOOK_REEL_MAX_SECONDS:
            trimmed_path = path.with_name(f"{path.stem}_fb_trimmed{path.suffix}")
            log.warning("facebook: reel is %.1fs (> %.0fs); auto-trimming to %.1fs -> %s",
                        duration, config.FACEBOOK_REEL_MAX_SECONDS,
                        config.FACEBOOK_REEL_MAX_SECONDS - AUTO_TRIM_MARGIN, trimmed_path.name)
            try:
                trim(path, trimmed_path, config.FACEBOOK_REEL_MAX_SECONDS - AUTO_TRIM_MARGIN)
                new_duration = probe_duration(trimmed_path)
                if new_duration > config.FACEBOOK_REEL_MAX_SECONDS:
                    # Keyframe cut overshot: re-encode exactly at the limit.
                    log.warning("facebook: remuxed trim is still %.2fs; re-encoding precisely",
                                new_duration)
                    trim(path, trimmed_path, config.FACEBOOK_REEL_MAX_SECONDS - 0.5, precise=True)
                    new_duration = probe_duration(trimmed_path)
            except Exception as exc:  # noqa: BLE001 - surface as a publish failure
                return PublishResult(False, error=f"auto-trim failed: {exc}")
            if new_duration > config.FACEBOOK_REEL_MAX_SECONDS:
                return PublishResult(
                    False,
                    error=(f"auto-trim left {new_duration:.2f}s, still over the "
                           f"{config.FACEBOOK_REEL_MAX_SECONDS:.0f}s reel limit"),
                )
            log.info("facebook: trimmed %.1fs -> %.1fs for the upload", duration, new_duration)
            path, duration = trimmed_path, new_duration
        if duration and duration < config.FACEBOOK_REEL_MIN_SECONDS:
            return PublishResult(
                False,
                error=(f"reel duration {duration:.1f}s is under the "
                       f"{config.FACEBOOK_REEL_MIN_SECONDS:.0f}s minimum"),
            )

        description = f"{title}\n{caption}\n{hashtags}".strip()[:2200]
        size = path.stat().st_size
        schedule = None
        if scheduled_at is not None:
            schedule = scheduled_at.astimezone(timezone.utc)
            lead = schedule - datetime.now(timezone.utc)
            if lead < SCHEDULE_MIN_LEAD:
                # The render finished late (or the slot already passed). Meta
                # would reject that schedule, but losing the post is worse than
                # losing the timing: publish the reel immediately instead.
                log.warning("facebook: %s is less than %d min away; publishing now instead",
                            describe(schedule, config.TIMEZONE),
                            int(SCHEDULE_MIN_LEAD.total_seconds() // 60))
                schedule = None
            elif lead > SCHEDULE_MAX_LEAD:
                return PublishResult(
                    False,
                    error=f"schedule more than {SCHEDULE_MAX_LEAD.days} days out; Meta rejects it",
                )
        started = time.monotonic()
        log.info("facebook: publishing %s (%.1f MB, %.1fs) to page %s%s",
                 path.name, size / 1e6, duration, page_id,
                 f" scheduled for {describe(schedule, config.TIMEZONE)}" if schedule else "")
        timeout = httpx.Timeout(600.0, connect=60.0, write=600.0, read=600.0)
        try:
            with httpx.Client(timeout=timeout) as client:
                # Phase 1: open an upload session.
                t = time.monotonic()
                start = client.post(
                    f"{GRAPH}/{page_id}/video_reels",
                    data={"upload_phase": "start", "access_token": token},
                )
                if start.status_code != 200:
                    return PublishResult(False, error=f"start failed {start.status_code}: {start.text[:300]}")
                info = start.json()
                video_id, upload_url = info.get("video_id"), info.get("upload_url")
                if not video_id or not upload_url:
                    return PublishResult(False, error=f"start returned no upload_url: {info}")
                log.info("facebook: upload session %s opened in %.1fs", video_id, time.monotonic() - t)

                # Phase 2: push the bytes to rupload.facebook.com. Meta needs the
                # OAuth header plus offset/file_size; the body is the raw file.
                t = time.monotonic()
                upload = client.post(
                    upload_url,
                    headers={
                        "Authorization": f"OAuth {token}",
                        "offset": "0",
                        "file_size": str(size),
                        "Content-Type": "application/octet-stream",
                    },
                    content=path.read_bytes(),
                )
                if upload.status_code not in (200, 201):
                    return PublishResult(False, error=f"upload failed {upload.status_code}: {upload.text[:300]}")
                elapsed = max(time.monotonic() - t, 1e-6)
                log.info("facebook: uploaded %.1f MB in %.1fs (%.1f Mbit/s)",
                         size / 1e6, elapsed, (size * 8 / 1e6) / elapsed)

                # Phase 3: flip the session to PUBLISHED (or schedule it).
                t = time.monotonic()
                finish_data = {
                    "upload_phase": "finish",
                    "access_token": token,
                    "video_id": video_id,
                    "video_state": "SCHEDULED" if schedule else "PUBLISHED",
                    "description": description,
                }
                if schedule:
                    finish_data["scheduled_publish_time"] = str(to_unix(schedule))
                finish = client.post(f"{GRAPH}/{page_id}/video_reels", data=finish_data)
                if finish.status_code != 200:
                    return PublishResult(False, error=f"finish failed {finish.status_code}: {finish.text[:300]}")
                if schedule:
                    log.info("facebook: reel %s scheduled for %s (session finished in %.1fs)",
                             video_id, describe(schedule, config.TIMEZONE), time.monotonic() - t)
                    return PublishResult(True, platform_post_id=str(video_id))
                log.info("facebook: finish accepted in %.1fs, waiting for processing",
                         time.monotonic() - t)

                # Publishing is asynchronous ("Video is Processing"); poll until
                # the reel is live so a processing error is not reported as ok.
                for attempt in range(STATUS_POLL_ATTEMPTS):
                    # Token goes in the header: query-string tokens leak into logs.
                    status = client.get(
                        f"{GRAPH}/{video_id}",
                        params={"fields": "status"},
                        headers={"Authorization": f"Bearer {token}"},
                    )
                    state = (status.json().get("status") or {}) if status.status_code == 200 else {}
                    video_status = state.get("video_status")
                    publishing = (state.get("publishing_phase") or {}).get("status")
                    if video_status == "error":
                        return PublishResult(False, error=f"processing error: {state}")
                    if video_status == "published" or publishing == "complete":
                        log.info("facebook: reel %s is live after %.1fs",
                                 video_id, time.monotonic() - started)
                        break
                    if attempt == STATUS_POLL_ATTEMPTS - 1:
                        log.warning("facebook: reel %s still %s/%s after %.1fs; may finish later",
                                    video_id, video_status, publishing, time.monotonic() - started)
                    else:
                        time.sleep(STATUS_POLL_INTERVAL)
        except httpx.HTTPError as exc:
            return PublishResult(False, error=f"facebook request failed: {exc}")
        return PublishResult(True, platform_post_id=str(video_id))

