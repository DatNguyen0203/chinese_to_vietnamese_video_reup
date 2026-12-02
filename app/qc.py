"""Automated quality gates. Return a list of failure reason codes (empty = pass)."""
from __future__ import annotations

from pathlib import Path

from . import config
from .media import has_audio_stream, mean_volume_db, probe, probe_duration


def gate_transcript(words: list[dict] | None) -> list[str]:
    if not words:
        return ["empty_transcript"]
    if sum(max(0.0, w["end"] - w["start"]) for w in words) < 0.5:
        return ["transcript_too_short"]
    return []


def gate_translation(texts: list[str] | None) -> list[str]:
    if not texts:
        return ["empty_translation"]
    if any(not t.strip() for t in texts):
        return ["empty_segment_translation"]
    return []


def gate_duration(dub_sec: float, video_sec: float, tol: float | None = None) -> list[str]:
    tol = config.DURATION_TOLERANCE if tol is None else tol
    if video_sec <= 0:
        return ["bad_video_duration"]
    if dub_sec <= 0:
        return ["bad_dub_duration"]
    drift = abs(dub_sec - video_sec) / video_sec
    return [] if drift <= tol else [f"duration_drift_{drift:.2f}"]


def gate_output(path: str | Path) -> list[str]:
    path = Path(path)
    if not path.is_file() or path.stat().st_size < 50_000:
        return ["missing_or_tiny_output"]
    info = probe(path)
    streams = info.get("streams", [])
    if not any(s.get("codec_type") == "video" for s in streams):
        return ["no_video_stream"]
    if not has_audio_stream(path):
        return ["no_audio_stream"]
    volume = mean_volume_db(path)
    if volume is None or volume < -45:
        return ["silent_output"]
    if probe_duration(path) < 0.5:
        return ["too_short_output"]
    return []
