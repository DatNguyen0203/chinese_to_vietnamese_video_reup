"""Publish stage: a dry-run success must never mask a real platform failure."""
from __future__ import annotations

import pytest
from cryptography.fernet import Fernet
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app import config, crypto, worker
from app.db import Base
from app.models import DestinationAccount, Post, Video
from app.publish.base import PublishResult


def _session():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    return sessionmaker(engine, expire_on_commit=False)()


class _Pub:
    def __init__(self, ok: bool, post_id: str | None = "pid-1", supports_scheduling=False):
        self.ok = ok
        self.post_id = post_id
        self.supports_scheduling = supports_scheduling

    def publish(self, *_a, **_k):
        return PublishResult(self.ok, platform_post_id=self.post_id,
                             error=None if self.ok else "platform exploded")


class _SchedulingPub(_Pub):
    def __init__(self, ok: bool = True):
        super().__init__(ok=ok, supports_scheduling=True)


class _LLM:
    cost_usd = 0.0


@pytest.fixture
def ctx(monkeypatch):
    monkeypatch.setattr(config, "TOKEN_KEY", Fernet.generate_key().decode())
    db = _session()
    video = Video(source_video_id="v1", url="https://example.com/v", status="PASSED",
                  translation_json="[]", final_path="/tmp/final.mp4")
    db.add(video)
    db.commit()
    monkeypatch.setattr(worker, "_llm", lambda: _LLM())
    monkeypatch.setattr(worker.copywriting, "generate_copy",
                        lambda *a, **k: {"title": "t", "caption": "c", "hashtags": "#h"})
    monkeypatch.setattr(worker.tokens, "ensure_valid_token", lambda db, acc: "tok")
    return db, video


def _add_account(db, platform: str, handle: str, token: str | None):
    row = DestinationAccount(
        platform=platform, handle=handle,
        access_token_enc=crypto.encrypt(token) if token else None,
    )
    db.add(row)
    db.commit()
    return row


def test_dry_run_cannot_mask_a_real_failure(ctx, monkeypatch):
    db, video = ctx
    _add_account(db, "tiktok", "dry", None)          # -> DryRunPublisher, always ok
    _add_account(db, "tiktok", "real", "token")      # -> real publisher, fails

    monkeypatch.setattr(worker, "get_publisher",
                        lambda platform, dry_run=True: _Pub(ok=dry_run))

    with pytest.raises(RuntimeError, match="all_publishes_failed"):
        worker.do_publish(db, video)

    posts = {p.account_id: p for p in db.query(Post).all()}
    assert sorted(p.status for p in posts.values()) == ["DRY_RUN", "FAILED"]
    assert video.status == "PASSED"  # not marked published


def test_real_success_marks_video_published(ctx, monkeypatch):
    db, video = ctx
    _add_account(db, "youtube", "chan", "token")
    monkeypatch.setattr(worker, "get_publisher", lambda platform, dry_run=True: _Pub(ok=True))

    worker.do_publish(db, video)

    assert video.status == "PUBLISHED"
    assert [p.status for p in db.query(Post).all()] == ["PUBLISHED"]


def test_platform_filter_only_publishes_requested(ctx, monkeypatch):
    db, video = ctx
    _add_account(db, "tiktok", "tt", "token")
    _add_account(db, "facebook", "fb", "token")
    seen = []

    def _factory(platform, dry_run=True):
        seen.append(platform)
        return _Pub(ok=True)

    monkeypatch.setattr(worker, "get_publisher", _factory)
    worker.do_publish(db, video, platforms=["facebook"])

    assert seen == ["facebook"]
    assert [p.platform for p in db.query(Post).all()] == ["facebook"]


def test_dry_run_only_still_completes(ctx, monkeypatch, caplog):
    db, video = ctx
    _add_account(db, "tiktok", "dry", None)
    monkeypatch.setattr(worker, "get_publisher", lambda platform, dry_run=True: _Pub(ok=True))

    with caplog.at_level("WARNING"):
        worker.do_publish(db, video)

    assert video.status == "PUBLISHED"          # pilot behaviour is preserved
    assert [p.status for p in db.query(Post).all()] == ["DRY_RUN"]
    assert any("only dry-run accounts" in rec.message for rec in caplog.records)


def test_scheduled_publish_marks_scheduled_not_published(ctx, monkeypatch):
    from datetime import datetime, timedelta, timezone

    db, video = ctx
    when = datetime.now(timezone.utc) + timedelta(hours=4)
    video.publish_scheduled_at = when
    db.commit()
    _add_account(db, "youtube", "chan", "token")
    seen = {}

    class _Pub(_SchedulingPub):
        def publish(self, *args, **kwargs):
            seen.update(kwargs)
            return super().publish(*args, **kwargs)

    monkeypatch.setattr(worker, "get_publisher", lambda platform, dry_run=True: _Pub())
    worker.do_publish(db, video)

    assert video.status == "SCHEDULED"
    assert [p.status for p in db.query(Post).all()] == ["SCHEDULED"]
    assert seen["scheduled_at"] == when


def test_schedule_is_ignored_for_platforms_without_support(ctx, monkeypatch):
    from datetime import datetime, timedelta, timezone

    db, video = ctx
    video.publish_scheduled_at = datetime.now(timezone.utc) + timedelta(hours=4)
    db.commit()
    _add_account(db, "tiktok", "tt", "token")
    # tiktok does not support native scheduling -> normal PUBLISHED
    monkeypatch.setattr(worker, "get_publisher", lambda platform, dry_run=True: _Pub(ok=True))

    worker.do_publish(db, video)

    assert video.status == "PUBLISHED"
    assert [p.status for p in db.query(Post).all()] == ["PUBLISHED"]


def test_publish_now_when_scheduled_time_already_passed(ctx, monkeypatch):
    from datetime import datetime, timedelta, timezone

    db, video = ctx
    video.publish_scheduled_at = datetime.now(timezone.utc) - timedelta(minutes=5)
    db.commit()
    _add_account(db, "youtube", "chan", "token")
    seen = {}

    class _Pub(_SchedulingPub):
        def publish(self, *args, **kwargs):
            seen.update(kwargs)
            return super().publish(*args, **kwargs)

    monkeypatch.setattr(worker, "get_publisher", lambda platform, dry_run=True: _Pub())
    worker.do_publish(db, video)

    assert seen["scheduled_at"] is None      # stale schedule -> publish immediately
    assert video.status == "PUBLISHED"
