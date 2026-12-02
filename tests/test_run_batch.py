"""Batch manifest: CSV parsing, per-row scheduling and duplicate resolution."""
from __future__ import annotations

from datetime import datetime, timezone

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.db import Base
from app.models import Video
from spike import run_batch as rb

URL_A = "https://www.douyin.com/video/7111111111111111111"
URL_B = "https://www.douyin.com/video/7222222222222222222"
KEY_A = "7111111111111111111"


def _session():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    return sessionmaker(engine, expire_on_commit=False)()


def _write(tmp_path, text, name="batch.csv"):
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return path


def test_parse_csv_manifest_skips_blanks_and_normalizes(tmp_path):
    path = _write(tmp_path, (
        "url,at,platforms,niche_id,voice_preset_id\n"
        f"{URL_A},2030-01-02 16:00,\"tiktok, facebook\",3,4\n"
        ",2030-01-03 09:00,,,\n"
        "https://v.douyin.com/abc/,,,\n"
    ))
    rows = rb.parse_manifest(path)
    assert [r.url for r in rows] == [URL_A, "https://v.douyin.com/abc/"]
    assert rows[0].at == "2030-01-02 16:00"
    assert rows[0].platforms == ["tiktok", "facebook"]
    assert rows[0].niche_id == 3 and rows[0].voice_preset_id == 4
    assert rows[0].line == 2 and rows[1].line == 4
    assert rows[1].at is None and rows[1].platforms == []


def test_parse_json_manifest(tmp_path):
    path = _write(tmp_path, (
        f'[{{"url": "{URL_B}", "at": "2030-01-02 16:00",'
        ' "platforms": ["YouTube"], "niche_id": 2}]'
    ), name="batch.json")
    rows = rb.parse_manifest(path)
    assert len(rows) == 1
    assert rows[0].platforms == ["youtube"] and rows[0].niche_id == 2


def test_example_csv_round_trips(tmp_path):
    rows = rb.parse_manifest(_write(tmp_path, rb.EXAMPLE_CSV))
    assert len(rows) == 3


def test_build_plan_parses_each_schedule():
    rows = [rb.ManifestRow(url=URL_A, at="2030-01-02 16:00"),
            rb.ManifestRow(url=URL_B),
            rb.ManifestRow(url="https://www.douyin.com/video/7333333333333333333",
                           at="2020-01-01 10:00")]
    plan = rb.build_plan(rows, "Asia/Ho_Chi_Minh")
    assert plan[0].scheduled_utc == datetime(2030, 1, 2, 9, tzinfo=timezone.utc)
    assert plan[1].scheduled_utc is None and plan[1].error is None
    assert plan[2].scheduled_utc is None and "past" in (plan[2].error or "")


def test_within_duplicates_groups_repeats():
    rows = [rb.ManifestRow(url=URL_A, line=2), rb.ManifestRow(url=URL_B, line=3),
            rb.ManifestRow(url=URL_A, line=4)]
    plan = rb.build_plan(rows, "UTC")
    groups = rb.within_duplicates(plan)
    assert groups == {KEY_A: [0, 2]}


def test_history_matches_keeps_latest_attempt():
    db = _session()
    for status in ("PUBLISHED", "SCHEDULED"):
        db.add(Video(source_video_id=KEY_A, url=URL_A, status=status))
        db.commit()
    plan = rb.build_plan([rb.ManifestRow(url=URL_A)], "UTC")
    info = rb.history_matches(db, plan)[KEY_A]
    assert info["video_id"] == 2 and info["status"] == "SCHEDULED"


def test_resolve_keep_first_drops_repeats():
    rows = [rb.ManifestRow(url=URL_A, line=2), rb.ManifestRow(url=URL_A, line=3)]
    plan = rb.build_plan(rows, "UTC")
    kept = rb.resolve_duplicates(plan, rb.within_duplicates(plan), {}, ask=None)
    assert [e.row.line for e in kept] == [2]
    assert kept[0].allow_repeat is False


def test_resolve_keep_all_flags_repeats_for_distinct_rows():
    rows = [rb.ManifestRow(url=URL_A, line=2), rb.ManifestRow(url=URL_A, line=3),
            rb.ManifestRow(url=URL_A, line=4)]
    plan = rb.build_plan(rows, "UTC")
    kept = rb.resolve_duplicates(plan, rb.within_duplicates(plan), {},
                                 dup_within="keep-all", ask=None)
    assert [e.allow_repeat for e in kept] == [False, True, True]


def test_resolve_history_skip_and_reup():
    history = {KEY_A: {"video_id": 1, "status": "PUBLISHED"}}
    plan = rb.build_plan([rb.ManifestRow(url=URL_A)], "UTC")
    assert rb.resolve_duplicates(plan, {}, history, dup_history="skip", ask=None) == []
    kept = rb.resolve_duplicates(plan, {}, history, dup_history="reup", ask=None)
    assert len(kept) == 1 and kept[0].allow_repeat is True


def test_resolve_ask_prompts_for_count_and_reup():
    rows = [rb.ManifestRow(url=URL_A, line=2), rb.ManifestRow(url=URL_A, line=3),
            rb.ManifestRow(url=URL_A, line=4)]
    plan = rb.build_plan(rows, "UTC")
    answers = iter(["2", "y", "y"])

    def ask(prompt, default=""):
        return next(answers)

    history = {KEY_A: {"video_id": 9, "status": "PUBLISHED"}}
    kept = rb.resolve_duplicates(plan, rb.within_duplicates(plan), history,
                                 ask=ask, out=lambda *a: None)
    assert [e.row.line for e in kept] == [2, 3]
    assert [e.allow_repeat for e in kept] == [True, True]


def test_launch_plan_reports_invalid_rows_without_launching(monkeypatch):
    monkeypatch.setattr(rb, "launch_one", lambda **kw: pytest.fail("must not launch"))
    plan = rb.build_plan([rb.ManifestRow(url=URL_A, at="2020-01-01 10:00", line=7)],
                         "UTC")
    result = rb.launch_plan(plan, "UTC", out=lambda *a: None)
    assert result["launched"] == [] and len(result["failed"]) == 1


def test_launch_plan_dry_run_launches_nothing(monkeypatch):
    monkeypatch.setattr(rb, "launch_one", lambda **kw: pytest.fail("must not launch"))
    plan = rb.build_plan([rb.ManifestRow(url=URL_A, at="2030-01-02 16:00")],
                         "Asia/Ho_Chi_Minh")
    result = rb.launch_plan(plan, "Asia/Ho_Chi_Minh", dry_run=True, out=lambda *a: None)
    assert len(result["launched"]) == 1 and result["failed"] == []


def test_launch_plan_forwards_schedule_and_repeat_flag(monkeypatch):
    captured = {}

    def fake_launch(**kw):
        captured.update(kw)
        return {"video_id": 5, "pid": 6, "status": "QUEUED", "platforms": [],
                "scheduled_utc": kw["scheduled_utc"], "url": kw["url"]}

    monkeypatch.setattr(rb, "launch_one", fake_launch)
    plan = rb.build_plan([rb.ManifestRow(url=URL_A, at="2030-01-02 16:00",
                                         platforms=["youtube"])], "Asia/Ho_Chi_Minh")
    plan[0].allow_repeat = True
    result = rb.launch_plan(plan, "Asia/Ho_Chi_Minh", out=lambda *a: None)
    assert len(result["launched"]) == 1
    assert captured["allow_repeat"] is True
    assert captured["platforms"] == ["youtube"]
    assert captured["scheduled_utc"] == datetime(2030, 1, 2, 9, tzinfo=timezone.utc)


def _fake_batch_env(monkeypatch, count):
    state = {"running": set(), "max_seen": 0, "launched": []}

    def fake_launch(**kw):
        pid = 100 + len(state["launched"])
        state["launched"].append(pid)
        state["running"].add(pid)
        state["max_seen"] = max(state["max_seen"], len(state["running"]))
        return {"video_id": pid, "pid": pid, "status": "QUEUED", "platforms": [],
                "scheduled_utc": None, "url": kw["url"]}

    def fake_sleep(_seconds):
        # pretend the oldest flow finishes, freeing a slot
        if state["running"]:
            state["running"].pop()

    monkeypatch.setattr(rb, "launch_one", fake_launch)
    rows = [rb.ManifestRow(url=f"https://www.douyin.com/video/71111111111111111{i}", line=i)
            for i in range(count)]
    plan = rb.build_plan(rows, "UTC")
    return state, plan, fake_sleep


def test_launch_plan_default_is_sequential(monkeypatch):
    state, plan, fake_sleep = _fake_batch_env(monkeypatch, 3)

    result = rb.launch_plan(plan, "UTC", out=lambda *a: None,
                            alive_fn=lambda pid: pid in state["running"],
                            sleep_fn=fake_sleep)

    assert len(result["launched"]) == 3
    assert state["max_seen"] == 1          # never two flows at once


def test_launch_plan_max_parallel_allows_two(monkeypatch):
    state, plan, fake_sleep = _fake_batch_env(monkeypatch, 4)

    rb.launch_plan(plan, "UTC", out=lambda *a: None, max_parallel=2,
                   alive_fn=lambda pid: pid in state["running"], sleep_fn=fake_sleep)

    assert state["max_seen"] <= 2


def test_interactive_requires_foreground_tty(monkeypatch):
    # tty but backgrounded (nohup ... &) -> must NOT prompt (SIGTTIN otherwise)
    monkeypatch.setattr(rb.sys.stdin, "isatty", lambda: True, raising=False)
    monkeypatch.setattr(rb.sys.stdin, "fileno", lambda: 0, raising=False)
    monkeypatch.setattr(rb.os, "tcgetpgrp", lambda _fd: 999)
    monkeypatch.setattr(rb.os, "getpgrp", lambda: 111)
    assert rb._interactive() is False

    # foreground tty -> prompt allowed
    monkeypatch.setattr(rb.os, "tcgetpgrp", lambda _fd: 111)
    assert rb._interactive() is True

    # no tty at all -> no prompt
    monkeypatch.setattr(rb.sys.stdin, "isatty", lambda: False, raising=False)
    assert rb._interactive() is False

    # tcgetpgrp blowing up (closed stdin) -> no prompt
    monkeypatch.setattr(rb.sys.stdin, "isatty", lambda: True, raising=False)
    monkeypatch.setattr(rb.os, "tcgetpgrp",
                        lambda _fd: (_ for _ in ()).throw(OSError("no tty")))
    assert rb._interactive() is False

