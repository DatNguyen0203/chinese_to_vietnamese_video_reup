"""Regression tests for the worker state machine and FunASR alignment.

These avoid model downloads / network by monkeypatching the heavy stage
dependencies while exercising the real transitions and persistence logic.
"""
import json

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app import asr, worker
from app.db import Base


def _session():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    return sessionmaker(engine, expire_on_commit=False)()


class FakeLLM:
    def __init__(self, cost=0.0):
        self.cost_usd = cost

    def rewrite_for_duration(self, text, target_sec, spoken_chars_per_sec=14.0):
        return text


def _make_video(db, **kw):
    from app.models import Video

    video = Video(source_video_id="abc", url="http://example/v", **kw)
    db.add(video)
    db.commit()
    return video


def test_do_dub_persists_and_advances(monkeypatch):
    db = _session()
    beats = [{"start": 0.0, "end": 4.0, "text": "你好"}]
    video = _make_video(
        db,
        duration=4.0,
        status="TRANSLATED",
        beats_json=json.dumps(beats),
        translation_json=json.dumps([{"start": 0.0, "end": 4.0, "vi_text": "xin chào"}]),
    )

    monkeypatch.setattr(worker, "_llm", lambda: FakeLLM(cost=0.0123))
    monkeypatch.setattr(worker, "load_presets",
                        lambda: {"p": {"provider": "vieneu", "voice": "v1"}})
    monkeypatch.setattr(worker, "get_provider", lambda name: object())
    monkeypatch.setattr(worker.dub, "build_dub",
                        lambda *a, **k: {"path": "/tmp/dub.wav", "segments": []})
    monkeypatch.setattr(worker, "probe_duration", lambda p: 4.0)

    worker.do_dub(db, video)

    # The bug this guards: do_dub used to leave dub_audio_path unset and status
    # stuck on TRANSLATED, so the pipeline looped forever.
    assert video.dub_audio_path == "/tmp/dub.wav"
    assert video.status == "DUBBED"
    assert video.cost_usd == pytest.approx(0.0123)


def test_do_dub_requires_configured_voice(monkeypatch):
    db = _session()
    video = _make_video(
        db, duration=4.0, status="TRANSLATED",
        beats_json=json.dumps([{"start": 0.0, "end": 4.0, "text": "你好"}]),
        translation_json=json.dumps([{"start": 0.0, "end": 4.0, "vi_text": "xin chào"}]),
    )
    monkeypatch.setattr(worker, "_llm", lambda: FakeLLM())
    monkeypatch.setattr(worker, "load_presets", lambda: {})  # no voices configured

    with pytest.raises(RuntimeError, match="no_voice_configured"):
        worker.do_dub(db, video)


def test_edit_then_gate_transitions(monkeypatch):
    db = _session()
    video = _make_video(
        db, status="DUBBED", raw_path="/tmp/raw.mp4", dub_audio_path="/tmp/dub.wav",
        translation_json=json.dumps([{"start": 0.0, "end": 1.0, "vi_text": "a"}]),
    )
    monkeypatch.setattr(worker.subtitles, "build_ass", lambda segs, path: path)
    monkeypatch.setattr(worker.edit, "render", lambda *a, **k: None)

    worker.do_edit(db, video)
    assert video.status == "EDITED"
    assert video.final_path and video.subtitles_path

    monkeypatch.setattr(worker.qc, "gate_output", lambda p: [])
    worker.do_gate(db, video)
    assert video.status == "PASSED"


def test_stage_functions_cover_full_state_machine():
    assert worker.STAGE_FN["EDITED"] is worker.do_gate
    assert worker.STAGE_FN["DUBBED"] is worker.do_edit
    assert worker.STAGE_FN["PASSED"] is worker.do_publish


def test_funasr_align_char_level():
    pairs = [[0, 100], [100, 200], [200, 300]]
    # whitespace + punctuation are stripped so chars line up 1:1 with stamps
    rows = asr._align_funasr_item("你 好，吗", pairs)
    assert [r["text"] for r in rows] == ["你", "好", "吗"]
    assert rows[0]["start"] == 0.0
    assert rows[-1]["end"] == pytest.approx(0.3)


def test_funasr_align_falls_back_to_sentence_row():
    pairs = [[0, 100], [100, 200]]
    rows = asr._align_funasr_item("你好吗", pairs)  # 3 chars vs 2 stamps
    assert len(rows) == 1
    assert rows[0]["text"] == "你好吗"
    assert rows[0]["start"] == 0.0
    assert rows[0]["end"] == pytest.approx(0.2)
