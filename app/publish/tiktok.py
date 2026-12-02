"""TikTok Content Posting API (direct post).

Requirements: approved TikTok developer app + Content Posting API product, and a
user access token with video.publish scope. Unaudited apps are restricted to
SELF_ONLY visibility; do not rely on this until the app passes audit.
Docs: https://developers.tiktok.com/doc/content-posting-api-get-started
"""
from __future__ import annotations

import logging
import time
from datetime import datetime
from pathlib import Path

import httpx
from .. import config

from ..crypto import decrypt
from ..schedule import describe
from .base import Publisher, PublishResult

log = logging.getLogger(__name__)

INIT_DIRECT_URL = "https://open.tiktokapis.com/v2/post/publish/video/init/"
INIT_INBOX_URL = "https://open.tiktokapis.com/v2/post/publish/inbox/video/init/"
STATUS_URL = "https://open.tiktokapis.com/v2/post/publish/status/fetch/"

# Transient failures worth retrying: connection resets / broken pipes / timeouts.
# httpx wraps most of them as TransportError, but a raw OSError can escape too.
_TRANSIENT = (httpx.HTTPError, OSError)

# 5 MiB is the smallest chunk TikTok accepts. Small chunks mean a stalled
# connection fails fast (and is retried) instead of hanging on a 10+ MB body,
# which is what happened with the 134 MB clip on a flaky link.
CHUNK_SIZE = 5 * 1024 * 1024
UPLOAD_WRITE_TIMEOUT = 60.0
UPLOAD_READ_TIMEOUT = 90.0


def _with_retry(action, label: str, attempts: int = 3, delay: float = 1.5):
    """Run a network action, retrying transient errors with exponential backoff.

    Only used for idempotent calls (opening an upload session, PUTing a chunk
    with the same Content-Range) - never for the status poll, so a retry can
    never create a second post.
    """
    last: Exception | None = None
    for attempt in range(1, attempts + 1):
        try:
            return action()
        except _TRANSIENT as exc:
            last = exc
            if attempt == attempts:
                break
            log.warning("tiktok: %s failed (%s) on attempt %d/%d; retrying in %.1fs",
                        label, exc, attempt, attempts, delay)
            time.sleep(delay)
            delay *= 2
    assert last is not None
    raise last


def _put_chunk(upload_url: str, chunk: bytes, start: int, end: int, size: int):
    """PUT one chunk on a fresh connection.

    A write timeout can leave a pooled connection half-broken, and reusing it
    just times out again - so every attempt gets its own client.
    """
    timeout = httpx.Timeout(UPLOAD_READ_TIMEOUT, connect=30.0,
                            write=UPLOAD_WRITE_TIMEOUT, read=UPLOAD_READ_TIMEOUT)
    with httpx.Client(timeout=timeout) as client:
        return client.put(
            upload_url, content=chunk,
            headers={
                "Content-Type": "video/mp4",
                "Content-Range": f"bytes {start}-{end}/{size}",
                "Content-Length": str(len(chunk)),
            },
        )


class TikTokPublisher(Publisher):
    platform = "tiktok"
    # Neither Direct Post (as used here) nor Upload-to-Inbox accepts a future
    # publish time, so scheduling for TikTok stays manual in the app.
    supports_scheduling = False

    def publish(self, video_path, title, caption, hashtags, account,
                scheduled_at: datetime | None = None) -> PublishResult:
        if scheduled_at is not None:
            log.warning("tiktok: native scheduling is not available%s; uploading now "
                        "(finish/schedule it in the TikTok app)",
                        f" for {describe(scheduled_at, config.TIMEZONE)}")
        token = decrypt(account.access_token_enc)
        if not token:
            return PublishResult(False, error="No TikTok access token on account")
        size = Path(video_path).stat().st_size
        # TikTok chunking rules (https://developers.tiktok.com/doc/content-posting-api-media-transfer-guide):
        # - total_chunk_count MUST equal video_size // chunk_size (rounded down)
        # - each chunk >= 5 MB (final chunk may be smaller / up to 128 MB)
        # Files under 5 MB must be sent as one whole chunk.
        if size < CHUNK_SIZE:
            chunk_size = size
            total_chunks = 1
        else:
            chunk_size = CHUNK_SIZE
            total_chunks = size // chunk_size

        is_inbox = config.TIKTOK_MODE == "inbox"
        init_url = INIT_INBOX_URL if is_inbox else INIT_DIRECT_URL

        source_info = {
            "source": "FILE_UPLOAD",
            "video_size": size,
            "chunk_size": chunk_size,
            "total_chunk_count": total_chunks,
        }

        if is_inbox:
            # Upload to Inbox schema only accepts source_info.
            payload = {"source_info": source_info}
        else:
            # Direct Post schema accepts post_info + source_info.
            text = "\n".join(p for p in (title, caption, hashtags) if p).strip()[:2200]
            payload = {
                "post_info": {
                    "title": text,
                    "privacy_level": config.TIKTOK_PRIVACY,
                    "disable_duet": False,
                    "disable_comment": False,
                    "disable_stitch": False,
                    "brand_content_toggle": False,
                    "brand_organic_toggle": False,
                },
                "source_info": source_info,
            }

        headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
        short = httpx.Timeout(60.0, connect=30.0, write=30.0, read=30.0)
        try:
            with httpx.Client(timeout=short) as client:
                init = _with_retry(
                    lambda: client.post(init_url, json=payload, headers=headers), "init")
                if init.status_code != 200:
                    return PublishResult(False, error=f"init failed {init.status_code}: {init.text[:300]}")
                data = init.json().get("data", {})
                upload_url, publish_id = data.get("upload_url"), data.get("publish_id")
                if not upload_url:
                    return PublishResult(False, error=f"no upload_url: {data}")

            with open(video_path, "rb") as fh:
                for i in range(total_chunks):
                    # Final chunk absorbs all trailing bytes
                    chunk = fh.read() if i == total_chunks - 1 else fh.read(chunk_size)
                    start = i * chunk_size
                    end = start + len(chunk) - 1
                    up = _with_retry(
                        lambda c=chunk, s=start, e=end: _put_chunk(upload_url, c, s, e, size),
                        f"upload chunk {i}/{total_chunks - 1}")
                    if up.status_code not in (200, 201, 206):
                        return PublishResult(False, error=f"upload chunk {i} failed {up.status_code}: {up.text[:300]}")
                    log.info("tiktok: chunk %d/%d uploaded", i + 1, total_chunks)

            # Poll publish status until the platform finishes processing.
            # A poll error must never restart the upload (that would create a
            # second post) - keep polling instead.
            with httpx.Client(timeout=short) as client:
                for _ in range(30):
                    try:
                        status = client.post(STATUS_URL, json={"publish_id": publish_id},
                                             headers=headers)
                        info = status.json().get("data", {}) if status.status_code == 200 else {}
                    except _TRANSIENT as exc:
                        log.warning("tiktok: status poll failed (%s); continuing", exc)
                        info = {}
                    code = info.get("status")
                    if code in ("PUBLISH_COMPLETE", "SEND_TO_USER_INBOX"):
                        break
                    if code == "FAILED":
                        return PublishResult(False, error=f"publish failed: {info}")
                    time.sleep(10)
            return PublishResult(True, platform_post_id=publish_id)
        except Exception as exc:  # noqa: BLE001
            return PublishResult(False, error=f"upload error: {exc}")
