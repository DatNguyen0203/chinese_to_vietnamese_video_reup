"""Publisher interface + factory."""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path


@dataclass
class PublishResult:
    ok: bool
    platform_post_id: str | None = None
    error: str | None = None


class Publisher(ABC):
    platform: str
    #: True when the platform's API can hold a post until a given time.
    supports_scheduling: bool = False

    @abstractmethod
    def publish(self, video_path: str | Path, title: str, caption: str,
                hashtags: str, account, scheduled_at: datetime | None = None) -> PublishResult:
        """Upload/publish one video. `scheduled_at` is an aware UTC datetime."""
        ...


def get_publisher(platform: str, dry_run: bool = True) -> Publisher:
    if dry_run:
        from .dryrun import DryRunPublisher

        return DryRunPublisher(platform)
    if platform == "tiktok":
        from .tiktok import TikTokPublisher

        return TikTokPublisher()
    if platform == "facebook":
        from .facebook import FacebookPublisher

        return FacebookPublisher()
    if platform == "instagram":
        from .instagram import InstagramPublisher

        return InstagramPublisher()
    if platform == "youtube":
        from .youtube import YouTubePublisher

        return YouTubePublisher()
    raise ValueError(f"Unknown platform {platform!r}")
