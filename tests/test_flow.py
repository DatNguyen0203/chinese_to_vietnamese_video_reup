"""Background flow launcher: platform filtering, job files and log tailing."""
from __future__ import annotations

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app import flow_runner, worker
from app.db import Base
from app.models import DestinationAccount, Video
from spike import run_full_flow


def _session():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    return sessionmaker(engine, expire_on_commit=False)()


def test_parse_platforms_normalizes_and_dedupes():
    assert flow_runner.parse_platforms(" TikTok , youtube ,,") == ["tiktok", "youtube"]
    assert flow_runner.parse_platforms("") is None
    assert flow_runner.parse_platforms(None) is None


def test_video_key_prefers_aweme_id():
    assert run_full_flow.video_key("https://www.douyin.com/video/7123456789012345678") \
        == "7123456789012345678"
    # share URLs keep the id in a query param
    assert run_full_flow.video_key(
        "https://www.douyin.com/user/x?modal_id=7123456789012345678") == "7123456789012345678"
    assert run_full_flow.video_key("https://example.com/clip").startswith("manual_")


def test_tail_returns_sentinel_line(tmp_path, capsys):
    log = tmp_path / "video_1.log"
    log.write_text("boot\nwork\n" f"{flow_runner.SENTINEL} status=PUBLISHED exit=0 elapsed=9.5\n",
                   encoding="utf-8")
    result = run_full_flow.tail(log, timeout=5)
    assert result == f"{flow_runner.SENTINEL} status=PUBLISHED exit=0 elapsed=9.5"
    out = capsys.readouterr().out
    assert "boot" in out and "work" in out


def test_tail_reports_timeout(tmp_path, capsys):
    log = tmp_path / "video_2.log"
    log.write_text("still working\n", encoding="utf-8")
    assert run_full_flow.tail(log, timeout=0.2) is None
    assert "tail timeout" in capsys.readouterr().out


def test_target_accounts_filters_by_platform():
    db = _session()
    db.add_all([
        DestinationAccount(platform="tiktok", handle="tt", active=True),
        DestinationAccount(platform="youtube", handle="yt", active=True),
        DestinationAccount(platform="facebook", handle="fb", active=False),
    ])
    db.commit()

    assert [a.handle for a in worker._target_accounts(db)] == ["tt", "yt"]
    picked = worker._target_accounts(db, ["youtube"])
    assert [a.handle for a in picked] == ["yt"]
    assert worker._target_accounts(db, ["instagram"]) == []


def test_resolve_platforms_validates_accounts():
    db = _session()
    db.add(DestinationAccount(platform="tiktok", handle="tt", active=True))
    db.commit()

    assert run_full_flow.resolve_platforms(db, ["tiktok"]) == ["tiktok"]
    assert run_full_flow.resolve_platforms(db, None) is None
    with pytest.raises(SystemExit):
        run_full_flow.resolve_platforms(db, ["youtube"])
    with pytest.raises(SystemExit):
        run_full_flow.resolve_platforms(db, ["myspace"])


def test_find_or_create_video_is_idempotent_and_respects_terminal_state():
    db = _session()
    url = "https://www.douyin.com/video/7123456789012345678"
    first = run_full_flow.find_or_create_video(db, url, None, None, force=False)
    assert first.status == "QUEUED"

    again = run_full_flow.find_or_create_video(db, url, None, None, force=False)
    assert again.id == first.id

    first.status = "PUBLISHED"
    db.commit()
    with pytest.raises(SystemExit):
        run_full_flow.find_or_create_video(db, url, None, None, force=False)

    rerun = run_full_flow.find_or_create_video(db, url, None, None, force=True)
    assert rerun.id == first.id
    assert rerun.status == "QUEUED"


def test_find_or_create_video_allow_repeat_creates_fresh_row():
    db = _session()
    url = "https://www.douyin.com/video/7123456789012345678"
    first = run_full_flow.find_or_create_video(db, url, None, None, force=False)
    first.status = "PUBLISHED"
    db.commit()

    # an intentional second reup of the same Douyin id gets its own row
    repeat = run_full_flow.find_or_create_video(db, url, None, None, force=False,
                                                allow_repeat=True)
    assert repeat.id != first.id
    assert repeat.source_video_id == first.source_video_id
    assert repeat.status == "QUEUED"


def test_write_job_records_pid(monkeypatch, tmp_path):
    monkeypatch.setattr(run_full_flow.config, "LOG_DIR", tmp_path)
    run_full_flow.write_job(7, 4242, ["tiktok"], "https://example.com/v")
    import json
    info = json.loads((tmp_path / "video_7.pid").read_text(encoding="utf-8"))
    assert info["pid"] == 4242 and info["platforms"] == ["tiktok"]
    assert info["log"].endswith("video_7.log")


def test_video_model_missing_guarded(monkeypatch):
    """flow_runner exits non-zero (and prints the sentinel) for an unknown id."""
    monkeypatch.setattr(flow_runner, "Session", lambda: _session())
    monkeypatch.setattr(flow_runner, "init_db", lambda: None)
    code = flow_runner.main(["--video-id", "999", "--log", "/dev/null"])
    assert code == 1
