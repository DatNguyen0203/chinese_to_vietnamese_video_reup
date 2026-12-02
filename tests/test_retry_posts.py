"""Retry-failed-posts: per-platform recovery that never touches successes."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from cryptography.fernet import Fernet
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app import config, crypto
from app.db import Base
from app.models import DestinationAccount, Post, Video
from app.publish.base import PublishResult
from spike import retry_posts as rp

SOURCE_ID = "7607011935167727732"


def _session():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    return sessionmaker(engine, expire_on_commit=False)()


def _setup(tmp_path, monkeypatch, statuses=None, scheduled_in=2):
    monkeypatch.setattr(config, "TOKEN_KEY", Fernet.generate_key().decode())
    db = _session()
    rendered = tmp_path / "final.mp4"
    rendered.write_bytes(b"x")
    video = Video(source_video_id=SOURCE_ID, url="https://www.douyin.com/video/" + SOURCE_ID,
                  status="SCHEDULED", final_path=str(rendered),
                  publish_scheduled_at=datetime.now(timezone.utc) + timedelta(hours=scheduled_in))
    db.add(video)
    db.commit()
    for platform in ("tiktok", "facebook", "youtube"):
        account = DestinationAccount(platform=platform, handle=platform,
                                     access_token_enc=crypto.encrypt("tok"))
        db.add(account)
        db.commit()
        db.add(Post(video_id=video.id, account_id=account.id, platform=platform,
                    status=(statuses or {}).get(platform, "FAILED"),
                    title="Tiêu đề", caption="Mô tả", hashtags="#tag"))
        db.commit()
    return db, video


class _FakePublisher:
    def __init__(self, ok=True, error=None, supports_scheduling=True):
        self.ok = ok
        self.error = error
        self.supports_scheduling = supports_scheduling
        self.calls = []

    def publish(self, path, title, caption, hashtags, account, scheduled_at=None):
        self.calls.append({"title": title, "scheduled_at": scheduled_at})
        return PublishResult(self.ok, platform_post_id="pid-1" if self.ok else None,
                             error=self.error)


def test_latest_failed_posts_returns_newest_per_platform(tmp_path, monkeypatch):
    db, video = _setup(tmp_path, monkeypatch, statuses={"facebook": "SCHEDULED"})
    db.add(Post(video_id=video.id, account_id=2, platform="tiktok", status="FAILED",
                error="newer"))
    db.commit()

    newest = rp.latest_failed_posts(db, video, None)["tiktok"]
    assert newest.error == "newer"            # latest row wins
    assert sorted(rp.latest_failed_posts(db, video, None)) == ["tiktok", "youtube"]
    assert list(rp.latest_failed_posts(db, video, ["facebook"])) == []


def test_plan_schedule_prefers_at_then_future_target_then_now(tmp_path, monkeypatch):
    db, video = _setup(tmp_path, monkeypatch)

    target = rp.plan_schedule(video, None, "Asia/Ho_Chi_Minh", False)
    assert target is not None and target > datetime.now(timezone.utc)

    explicit = rp.plan_schedule(video, "2030-01-02 16:00", "Asia/Ho_Chi_Minh", False)
    assert explicit == datetime(2030, 1, 2, 9, tzinfo=timezone.utc)

    assert rp.plan_schedule(video, None, "UTC", True) is None      # --now

    video.publish_scheduled_at = datetime.now(timezone.utc) - timedelta(hours=1)
    db.commit()
    assert rp.plan_schedule(video, None, "UTC", False) is None     # stale target


def test_retry_only_failed_posts_and_keeps_others(tmp_path, monkeypatch):
    db, video = _setup(tmp_path, monkeypatch, statuses={"facebook": "SCHEDULED"})
    fake = _FakePublisher(ok=True)
    monkeypatch.setattr(rp, "get_publisher", lambda platform, dry_run=True: fake)
    monkeypatch.setattr(rp.tokens, "ensure_valid_token", lambda db, acc: "tok")
    when = datetime.now(timezone.utc) + timedelta(hours=3)

    result = rp.retry_video(db, video, None, when, dry_run=False, out=lambda *a: None)

    assert result == {"retried": 2, "succeeded": 2, "failed": 0}
    posts = {p.platform: p for p in db.query(Post).filter_by(video_id=video.id)}
    assert posts["tiktok"].status == "SCHEDULED" and posts["tiktok"].platform_post_id == "pid-1"
    assert posts["youtube"].status == "SCHEDULED"
    assert posts["facebook"].status == "SCHEDULED"      # untouched
    assert len(fake.calls) == 2                          # FB never republished
    assert all(c["scheduled_at"] == when for c in fake.calls)
    assert all(c["title"] == "Tiêu đề" for c in fake.calls)  # stored copy reused
    assert video.status == "SCHEDULED"


def test_retry_records_failure_and_reports(tmp_path, monkeypatch):
    db, video = _setup(tmp_path, monkeypatch, statuses={"facebook": "SCHEDULED"})
    fake = _FakePublisher(ok=False, error="platform exploded")
    monkeypatch.setattr(rp, "get_publisher", lambda platform, dry_run=True: fake)
    monkeypatch.setattr(rp.tokens, "ensure_valid_token", lambda db, acc: "tok")

    result = rp.retry_video(db, video, None, None, dry_run=False, out=lambda *a: None)

    assert result == {"retried": 2, "succeeded": 0, "failed": 2}
    posts = {p.platform: p for p in db.query(Post).filter_by(video_id=video.id)}
    assert posts["tiktok"].status == "FAILED"
    assert posts["tiktok"].error == "platform exploded"


def test_dry_run_touches_nothing(tmp_path, monkeypatch):
    db, video = _setup(tmp_path, monkeypatch)
    monkeypatch.setattr(rp, "get_publisher",
                        lambda platform, dry_run=True: pytest.fail("must not publish"))

    result = rp.retry_video(db, video, None, None, dry_run=True, out=lambda *a: None)

    assert result["succeeded"] == 0
    assert {p.status for p in db.query(Post).filter_by(video_id=video.id)} == {"FAILED"}


def test_platform_filter_limits_retry(tmp_path, monkeypatch):
    db, video = _setup(tmp_path, monkeypatch)
    fake = _FakePublisher(ok=True)
    monkeypatch.setattr(rp, "get_publisher", lambda platform, dry_run=True: fake)
    monkeypatch.setattr(rp.tokens, "ensure_valid_token", lambda db, acc: "tok")

    result = rp.retry_video(db, video, ["youtube"], None, dry_run=False, out=lambda *a: None)

    assert result["retried"] == 1
    assert [c["title"] for c in fake.calls] == ["Tiêu đề"]
    posts = {p.platform: p for p in db.query(Post).filter_by(video_id=video.id)}
    assert posts["tiktok"].status == "FAILED"    # not in the filter -> untouched
    assert posts["youtube"].status == "PUBLISHED"  # no schedule -> immediate

