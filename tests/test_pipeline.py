"""Lightweight tests that avoid model downloads and network calls."""
import json

from app import qc, subtitles
from app.segment import segment_words


class FakeLLM:
    def __init__(self, ranges):
        self.ranges = ranges

    def parse_boundaries(self, instructions, payload, model_cls):
        return model_cls.model_validate(
            {"beats": [{"first_word": a, "last_word": b} for a, b in self.ranges]}
        )


def test_ass_time_and_build(tmp_path):
    segs = [{"start": 0.0, "end": 4.2, "text": "Sản phẩm này rất tốt"},
            {"start": 4.2, "end": 8.0, "text": "Mua ngay hôm nay"}]
    out = subtitles.build_ass(segs, tmp_path / "s.ass")
    text = out.read_text(encoding="utf-8")
    assert "0:00:00.00,0:00:04.20" in text
    assert "Sản phẩm này rất tốt" in text
    assert text.count("Dialogue:") == 2


def test_segment_words_midpoint_boundaries():
    words = [{"start": 0.0, "end": 0.5, "text": "a"},
             {"start": 0.5, "end": 1.0, "text": "b"},
             {"start": 1.2, "end": 1.6, "text": "c"}]
    beats = segment_words(words, FakeLLM([(0, 1), (2, 2)]))
    assert len(beats) == 2
    # boundary = midpoint(prev.end=1.0, next.start=1.2) = 1.1
    assert beats[0]["end"] == 1.1
    assert beats[0]["text"] == "a b"
    assert beats[1]["start"] == 1.1
    assert beats[1]["text"] == "c"


def test_segment_rejects_missing_words():
    words = [{"start": 0, "end": 1, "text": "a"}, {"start": 1, "end": 2, "text": "b"}]
    try:
        segment_words(words, FakeLLM([(0, 0)]))
    except ValueError as exc:
        assert "omitted" in str(exc)
    else:  # pragma: no cover
        raise AssertionError("expected ValueError")


def test_transcript_gate():
    assert qc.gate_transcript([]) == ["empty_transcript"]
    assert qc.gate_transcript([{"start": 0, "end": 1, "text": "x"}]) == []


def test_duration_gate():
    assert qc.gate_duration(60.0, 60.0) == []
    assert qc.gate_duration(30.0, 60.0)  # drift > 15%
    assert qc.gate_duration(0, 60.0) == ["bad_dub_duration"]


def test_translation_gate():
    assert qc.gate_translation(["ok"]) == []
    assert qc.gate_translation(["ok", "  "]) == ["empty_segment_translation"]
    assert qc.gate_translation([]) == ["empty_translation"]
