"""SQLAlchemy models. Status strings are the pipeline state machine vocabulary."""
from datetime import datetime, timezone

from sqlalchemy import (
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .db import Base


def _now() -> datetime:
    return datetime.now(timezone.utc)


class Niche(Base):
    __tablename__ = "niche"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(120), unique=True)
    glossary_yaml: Mapped[str | None] = mapped_column(Text, default=None)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class SourceChannel(Base):
    __tablename__ = "source_channel"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(200))
    douyin_url: Mapped[str] = mapped_column(String(500))
    niche_id: Mapped[int | None] = mapped_column(ForeignKey("niche.id"), default=None)
    cookies_ref: Mapped[str | None] = mapped_column(String(300), default=None)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    last_checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)

    niche: Mapped[Niche | None] = relationship()


class VoicePreset(Base):
    __tablename__ = "voice_preset"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(120), unique=True)
    provider: Mapped[str] = mapped_column(String(32), default="vieneu")
    voice: Mapped[str] = mapped_column(String(200))
    speed: Mapped[float] = mapped_column(Float, default=1.0)
    pitch: Mapped[float] = mapped_column(Float, default=0.0)


class DestinationAccount(Base):
    __tablename__ = "destination_account"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    platform: Mapped[str] = mapped_column(String(32))  # tiktok|facebook|youtube
    handle: Mapped[str] = mapped_column(String(200))
    external_id: Mapped[str | None] = mapped_column(String(300), default=None)
    access_token_enc: Mapped[str | None] = mapped_column(Text, default=None)
    refresh_token_enc: Mapped[str | None] = mapped_column(Text, default=None)
    token_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    niche_id: Mapped[int | None] = mapped_column(ForeignKey("niche.id"), default=None)
    voice_preset_id: Mapped[int | None] = mapped_column(ForeignKey("voice_preset.id"), default=None)
    posts_per_day: Mapped[int] = mapped_column(Integer, default=4)
    schedule_windows: Mapped[str | None] = mapped_column(Text, default=None)  # JSON "HH:MM-HH:MM"
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)

    niche: Mapped[Niche | None] = relationship()
    voice_preset: Mapped[VoicePreset | None] = relationship()


class Video(Base):
    __tablename__ = "video"
    __table_args__ = (UniqueConstraint("source_channel_id", "source_video_id"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    source_channel_id: Mapped[int | None] = mapped_column(ForeignKey("source_channel.id"))
    source_video_id: Mapped[str] = mapped_column(String(300), index=True)
    url: Mapped[str] = mapped_column(String(500))
    niche_id: Mapped[int | None] = mapped_column(ForeignKey("niche.id"), default=None)
    voice_preset_id: Mapped[int | None] = mapped_column(ForeignKey("voice_preset.id"), default=None)

    raw_path: Mapped[str | None] = mapped_column(String(500), default=None)
    duration: Mapped[float | None] = mapped_column(Float, default=None)
    transcript_json: Mapped[str | None] = mapped_column(Text, default=None)
    beats_json: Mapped[str | None] = mapped_column(Text, default=None)
    translation_json: Mapped[str | None] = mapped_column(Text, default=None)
    dub_audio_path: Mapped[str | None] = mapped_column(String(500), default=None)
    subtitles_path: Mapped[str | None] = mapped_column(String(500), default=None)
    final_path: Mapped[str | None] = mapped_column(String(500), default=None)

    status: Mapped[str] = mapped_column(String(32), default="QUEUED", index=True)
    stage: Mapped[str | None] = mapped_column(String(32), default=None)
    # Native platform scheduling: when set, publishers that support it (Facebook
    # Reels, YouTube) schedule the post instead of publishing immediately.
    publish_scheduled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True),
                                                                 default=None)
    retries: Mapped[int] = mapped_column(Integer, default=0)
    error: Mapped[str | None] = mapped_column(Text, default=None)
    quarantine_reason: Mapped[str | None] = mapped_column(Text, default=None)

    cost_usd: Mapped[float] = mapped_column(Float, default=0.0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, onupdate=_now)
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Post(Base):
    __tablename__ = "post"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    video_id: Mapped[int] = mapped_column(ForeignKey("video.id"))
    account_id: Mapped[int] = mapped_column(ForeignKey("destination_account.id"))
    platform: Mapped[str] = mapped_column(String(32))
    platform_post_id: Mapped[str | None] = mapped_column(String(300), default=None)
    title: Mapped[str | None] = mapped_column(String(300), default=None)
    caption: Mapped[str | None] = mapped_column(Text, default=None)
    hashtags: Mapped[str | None] = mapped_column(Text, default=None)
    status: Mapped[str] = mapped_column(String(32), default="QUEUED")
    error: Mapped[str | None] = mapped_column(Text, default=None)
    posted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class Stat(Base):
    __tablename__ = "stat"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    post_id: Mapped[int] = mapped_column(ForeignKey("post.id"))
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    views: Mapped[int] = mapped_column(Integer, default=0)
    likes: Mapped[int] = mapped_column(Integer, default=0)
    comments: Mapped[int] = mapped_column(Integer, default=0)
    shares: Mapped[int] = mapped_column(Integer, default=0)
    watch_time_sec: Mapped[float] = mapped_column(Float, default=0.0)
    retention: Mapped[float] = mapped_column(Float, default=0.0)
    followers_delta: Mapped[int] = mapped_column(Integer, default=0)


class KillSwitch(Base):
    __tablename__ = "kill_switch"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, default=1)
    active: Mapped[bool] = mapped_column(Boolean, default=False)
    reason: Mapped[str | None] = mapped_column(Text, default=None)

