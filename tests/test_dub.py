"""Dub assembly: segments must keep their original timeline (not be concatenated)."""
from __future__ import annotations

from pathlib import Path

from app import dub


class _TTS:
    def synthesize(self, text: str, voice: str, speed: float = 1.0) -> bytes:
        return b"RIFF" + b"0" * 600


def _patch(monkeypatch, tmp_path, windows):
    calls: list[list[str]] = []

    def fake_run(args, timeout=1800):
        calls.append(args)
        # the concat/mix step is the one that writes the final dub track
        target = Path(args[-1])
        if target.name == "dub.wav":
            target.write_bytes(b"RIFF" + b"0" * 4096)
        else:
            target.write_bytes(b"RIFF" + b"0" * 1024)
        return None

    monkeypatch.setattr(dub, "run_ffmpeg", fake_run)
    # each synthesized clip is exactly as long as the beat window
    durations = {f"seg_{i:03d}_raw.wav": w for i, w in enumerate(windows)}
    monkeypatch.setattr(dub, "probe_duration",
                        lambda p: durations.get(Path(p).name, 1.0))
    return calls


def test_segments_are_placed_at_their_start_times(monkeypatch, tmp_path):
    beats = [{"start": 0.0, "end": 2.0, "text": "a"},
             {"start": 30.0, "end": 32.0, "text": "b"}]
    calls = _patch(monkeypatch, tmp_path, [2.0, 2.0])

    result = dub.build_dub(beats, ["một", "hai"], _TTS(), "Adam bựa", _llm(),
                           tmp_path, total_duration=40.0)

    graph = calls[-1][calls[-1].index("-filter_complex") + 1]
    assert "adelay=0|0" in graph          # first beat at 0s
    assert "adelay=30000|30000" in graph  # second beat keeps its 30s offset
    assert "amix=inputs=3" in graph       # silent bed + 2 segments
    assert "concat=" not in graph
    assert "-t" in calls[-1] and "40.000" in calls[-1]
    assert Path(result["path"]).name == "dub.wav"
    assert [s["start"] for s in result["segments"]] == [0.0, 30.0]


def test_bed_covers_the_whole_video_even_with_silence(monkeypatch, tmp_path):
    """A mostly-silent clip (39s of speech in a 315s video) must stay 315s long."""
    beats = [{"start": 0.0, "end": 3.0, "text": "a"},
             {"start": 36.0, "end": 39.0, "text": "b"}]
    calls = _patch(monkeypatch, tmp_path, [3.0, 3.0])

    dub.build_dub(beats, ["một", "hai"], _TTS(), "Adam bựa", _llm(),
                  tmp_path, total_duration=314.9)

    assert "314.900" in calls[-1]


def test_bed_never_shorter_than_the_speech(monkeypatch, tmp_path):
    beats = [{"start": 0.0, "end": 5.0, "text": "a"}]
    calls = _patch(monkeypatch, tmp_path, [5.0])

    dub.build_dub(beats, ["một"], _TTS(), "Adam bựa", _llm(),
                  tmp_path, total_duration=2.0)

    assert "5.000" in calls[-1]


class _CountingTTS:
    def __init__(self) -> None:
        self.calls = 0

    def synthesize(self, text: str, voice: str, speed: float = 1.0) -> bytes:
        self.calls += 1
        return b"RIFF" + b"0" * 600


def test_rerun_reuses_cached_segments(monkeypatch, tmp_path):
    """A retry after a 429 must not re-synthesize what already exists."""
    beats = [{"start": 0.0, "end": 2.0, "text": "a"},
             {"start": 2.0, "end": 4.0, "text": "b"}]
    _patch(monkeypatch, tmp_path, [2.0, 2.0])
    tts = _CountingTTS()

    first = dub.build_dub(beats, ["một", "hai"], tts, "Adam bựa", _llm(),
                          tmp_path, total_duration=4.0)
    assert tts.calls == 2
    assert (tmp_path / "seg_000.json").is_file()

    second = dub.build_dub(beats, ["một", "hai"], tts, "Adam bựa", _llm(),
                           tmp_path, total_duration=4.0)
    assert tts.calls == 2                      # no new TTS work
    assert second["segments"] == first["segments"]


def test_cache_is_invalidated_when_the_line_changes(monkeypatch, tmp_path):
    beats = [{"start": 0.0, "end": 2.0, "text": "a"}]
    _patch(monkeypatch, tmp_path, [2.0])
    tts = _CountingTTS()

    dub.build_dub(beats, ["một"], tts, "Adam bựa", _llm(), tmp_path, total_duration=2.0)
    dub.build_dub(beats, ["hai"], tts, "Adam bựa", _llm(), tmp_path, total_duration=2.0)

    assert tts.calls == 2                      # re-synthesized the new line


def test_cache_is_invalidated_by_voice_or_window(monkeypatch, tmp_path):
    beats = [{"start": 0.0, "end": 2.0, "text": "a"}]
    _patch(monkeypatch, tmp_path, [2.0])
    tts = _CountingTTS()

    dub.build_dub(beats, ["một"], tts, "Adam bựa", _llm(), tmp_path, total_duration=2.0)
    dub.build_dub(beats, ["một"], tts, "Mai Anh", _llm(), tmp_path, total_duration=2.0)
    assert tts.calls == 2                      # different voice -> new audio

    # different window (1.9s vs 2.0s) but the same 2.0s clip -> stays inside the
    # normal speed band, so exactly one extra synthesis is expected
    moved = [{"start": 0.5, "end": 2.4, "text": "a"}]
    dub.build_dub(moved, ["một"], tts, "Mai Anh", _llm(), tmp_path, total_duration=2.5)
    assert tts.calls == 3                      # same voice, different window


class _llm:
    """Bare-bones LLM stub: fit_beat only calls it on a big duration mismatch."""
    cost_usd = 0.0

    def rewrite_for_duration(self, text, target_sec, spoken_chars_per_sec=14.0):
        return text
