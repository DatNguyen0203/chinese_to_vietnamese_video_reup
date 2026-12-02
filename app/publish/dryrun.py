"""Dry-run publisher: records the intended post without calling a platform.

Use this for the pilot until TikTok/FB/YouTube apps are approved. It copies the
final video + a JSON manifest into data/out/<platform>/ so you can post manually
or replay later.
"""
from __future__ import annotations

import json
import shutil
from datetime import datetime, timezone
from pathlib import Path

from ..config import OUT_DIR
from .base import Publisher, PublishResult


class DryRunPublisher(Publisher):
    def __init__(self, platform: str) -> None:
        self.platform = platform

    def publish(self, video_path, title, caption, hashtags, account,
                scheduled_at=None) -> PublishResult:
        target = OUT_DIR / self.platform
        target.mkdir(parents=True, exist_ok=True)
        src = Path(video_path)
        dst = target / src.name
        shutil.copy2(src, dst)
        manifest = {
            "platform": self.platform,
            "account": getattr(account, "handle", None),
            "title": title,
            "caption": caption,
            "hashtags": hashtags,
            "video": str(dst),
            "at": datetime.now(timezone.utc).isoformat(),
        }
        (dst.with_suffix(".json")).write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        return PublishResult(ok=True, platform_post_id=f"dryrun:{dst.stem}")
