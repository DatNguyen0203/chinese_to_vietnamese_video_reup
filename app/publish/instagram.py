"""Instagram Reels via Instagram Graph API (professional account).

Reels container publishing requires the video at a PUBLIC url (Meta cURLs it).
Set REUP_PUBLIC_MEDIA_BASE to a public base URL that serves the rendered files
(e.g. an S3/R2 bucket); the local filename is appended.

Requirements: Instagram professional (Business/Creator) account linked to a Page,
permissions instagram_basic + instagram_content_publish.
"""
from __future__ import annotations

import time
from pathlib import Path

import httpx

from .. import config
from ..crypto import decrypt
from .base import Publisher, PublishResult

GRAPH = "https://graph.facebook.com/v19.0"


class InstagramPublisher(Publisher):
    platform = "instagram"

    def publish(self, video_path, title, caption, hashtags, account,
                scheduled_at=None) -> PublishResult:
        token = decrypt(account.access_token_enc)
        ig_user_id = account.external_id
        if not token or not ig_user_id:
            return PublishResult(False, error="Missing Instagram user id or token")
        if not config.PUBLIC_MEDIA_BASE:
            return PublishResult(False, error="Instagram needs a public video URL; set REUP_PUBLIC_MEDIA_BASE")
        video_url = f"{config.PUBLIC_MEDIA_BASE}/{Path(video_path).name}"
        text = f"{title}\n{caption}\n{hashtags}".strip()[:2200]
        with httpx.Client(timeout=120) as client:
            create = client.post(
                f"{GRAPH}/{ig_user_id}/media",
                data={"media_type": "REELS", "video_url": video_url,
                      "caption": text, "share_to_feed": "true", "access_token": token},
            )
            if create.status_code != 200:
                return PublishResult(False, error=f"container failed {create.status_code}: {create.text[:300]}")
            creation_id = create.json().get("id")
            if not creation_id:
                return PublishResult(False, error=f"no container id: {create.text[:300]}")
            # Wait for the container to finish processing.
            for _ in range(30):
                status = client.get(f"{GRAPH}/{creation_id}",
                                    params={"fields": "status_code", "access_token": token})
                code = status.json().get("status_code") if status.status_code == 200 else None
                if code == "FINISHED":
                    break
                if code in ("ERROR", "EXPIRED"):
                    return PublishResult(False, error=f"container {code}")
                time.sleep(10)
            publish = client.post(
                f"{GRAPH}/{ig_user_id}/media_publish",
                data={"creation_id": creation_id, "access_token": token},
            )
            if publish.status_code != 200:
                return PublishResult(False, error=f"publish failed {publish.status_code}: {publish.text[:300]}")
            media_id = publish.json().get("id")
        return PublishResult(True, platform_post_id=media_id)
