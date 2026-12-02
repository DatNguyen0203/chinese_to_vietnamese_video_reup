"""Per-beat TTS, duration fit and assembly.

For each beat we synthesize the Vietnamese line, compare its duration to the
beat window, rewrite once if the mismatch is large, then normalize the segment
to exactly the window (atempo <= 1.15x, apad/atrim) and lay every segment at its
original timestamp on a silent bed the length of the video.

Segments are cached on disk (`seg_NNN.json` + the two wavs), so a retry after a
TTS 429 storm resumes where it stopped instead of re-synthesizing all of them.
"""
from __future__ import annotations

import json
import logging
from pathlib import Path

from . import config
from .media import probe_duration, run_ffmpeg
from .tts.base import TTSProvider

log = logging.getLogger(__name__)

SAMPLE_RATE = 48000


def _clamp(value: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, value))


def _synthesize_to(path: Path, tts: TTSProvider, text: str, voice: str, speed: float) -> float:
    path.write_bytes(tts.synthesize(text, voice, speed=speed))
    return probe_duration(path)


def fit_beat(
    text: str,
    window: float,
    tts: TTSProvider,
    voice: str,
    llm,
    seg_path: Path,
) -> tuple[str, float]:
    """Synthesize `text` into `seg_path`; return (final_text, atempo_for_window)."""
    if window <= 0:
        raise ValueError("Beat window must be positive")
    dur = _synthesize_to(seg_path, tts, text, voice, 1.0)
    ratio = dur / window
    if not (config.NORMAL_MIN_SPEED <= ratio <= config.NORMAL_MAX_SPEED):
        text = llm.rewrite_for_duration(text, window)
        dur = _synthesize_to(seg_path, tts, text, voice, 1.0)
        ratio = dur / window
    return text, _clamp(ratio, config.NORMAL_MIN_SPEED, config.NORMAL_MAX_SPEED)


def _normalize_to_window(src: Path, dst: Path, window: float, atempo: float) -> None:
    # atempo>1 shortens; apad fills silence; atrim cuts to exact window.
    run_ffmpeg([
        "-i", str(src),
        "-filter:a", f"atempo={atempo:.4f},apad,atrim=0:{window:.3f}",
        "-ar", str(SAMPLE_RATE), "-ac", "1", "-c:a", "pcm_s16le", str(dst),
    ])


def _assemble_timeline(parts: list[tuple[Path, float]], total: float, out: Path) -> None:
    """Lay every segment at its own start time on a silent bed of `total` seconds.

    Concatenating the segments (the old behaviour) assumed the speech runs from
    second 0 to the end. A clip with music/silence - or any long pause - then
    produced a dub far shorter than the video ("duration_drift_0.71") and lost
    sync with the subtitles. Mixing them onto a silent bed keeps both the
    timeline and the total length correct.
    """
    if not parts:
        raise ValueError("No dub segments to assemble")
    bed = ["-f", "lavfi", "-t", f"{total:.3f}", "-i", f"anullsrc=r={SAMPLE_RATE}:cl=mono"]
    inputs: list[str] = []
    chains: list[str] = []
    labels = ["[0:a]"]
    for i, (path, start) in enumerate(parts, start=1):
        inputs += ["-i", str(path)]
        delay_ms = max(0, int(round(start * 1000)))
        chains.append(f"[{i}:a]adelay={delay_ms}|{delay_ms}[a{i}]")
        labels.append(f"[a{i}]")
    # normalize=0: mixing must not attenuate the voice; duration=first keeps the bed.
    chains.append("".join(labels) + f"amix=inputs={len(labels)}:duration=first:normalize=0[out]")
    run_ffmpeg([*bed, *inputs, "-filter_complex", ";".join(chains), "-map", "[out]",
                "-ar", str(SAMPLE_RATE), "-ac", "1", "-c:a", "pcm_s16le", str(out)])


def _cache_paths(workdir: Path, index: int) -> tuple[Path, Path, Path]:
    return (workdir / f"seg_{index:03d}_raw.wav",
            workdir / f"seg_{index:03d}.wav",
            workdir / f"seg_{index:03d}.json")


def _cached_beat(meta: Path, raw: Path, norm: Path, text: str, voice: str,
                 window: float) -> dict | None:
    """Return the cached {text, atempo} when the segment is still valid."""
    if not (meta.is_file() and raw.is_file() and norm.is_file()):
        return None
    try:
        data = json.loads(meta.read_text(encoding="utf-8"))
        if data.get("source") != text or data.get("voice") != voice:
            return None
        if abs(float(data.get("window")) - window) > 1e-3:
            return None
        return {"text": str(data["text"]), "atempo": float(data["atempo"])}
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _write_cache(meta: Path, text: str, voice: str, window: float,
                 final_text: str, atempo: float) -> None:
    meta.write_text(json.dumps({
        "source": text,
        "voice": voice,
        "window": round(window, 3),
        "text": final_text,
        "atempo": round(atempo, 4),
    }, ensure_ascii=False), encoding="utf-8")


def build_dub(beats: list[dict], vi_texts: list[str], tts: TTSProvider, voice: str,
              llm, workdir: Path, total_duration: float | None = None) -> dict:
    """Return {"path", "segments": [{start,end,text,atempo}]} for the full dub track."""
    if len(beats) != len(vi_texts):
        raise ValueError("beats/translations length mismatch")
    workdir.mkdir(parents=True, exist_ok=True)
    normalized: list[Path] = []
    offsets: list[float] = []
    segments: list[dict] = []
    reused = 0
    for i, (beat, text) in enumerate(zip(beats, vi_texts)):
        window = beat["end"] - beat["start"]
        raw, norm, meta = _cache_paths(workdir, i)
        cached = _cached_beat(meta, raw, norm, text, voice, window)
        if cached is not None:  # a previous attempt already synthesized this line
            final_text, atempo = cached["text"], cached["atempo"]
            reused += 1
        else:
            final_text, atempo = fit_beat(text, window, tts, voice, llm, raw)
            _normalize_to_window(raw, norm, window, atempo)
            _write_cache(meta, text, voice, window, final_text, atempo)
        normalized.append(norm)
        offsets.append(float(beat["start"]))
        segments.append({"start": beat["start"], "end": beat["end"],
                         "text": final_text, "atempo": round(atempo, 4)})
    if reused:
        log.info("dub: reused %d/%d cached segment(s)", reused, len(normalized))
    out = workdir / "dub.wav"
    speech_end = max((float(b["end"]) for b in beats), default=0.0)
    total = max(float(total_duration or 0.0), speech_end)
    _assemble_timeline(list(zip(normalized, offsets)), total, out)
    return {"path": str(out), "segments": segments}
