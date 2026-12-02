"""FFmpeg/ffprobe helpers shared by dub, edit and QC."""
from __future__ import annotations

import json
import subprocess
from pathlib import Path
from . import config


def run(args: list[str], timeout: int = 1800) -> subprocess.CompletedProcess:
    proc = subprocess.run(args, capture_output=True, text=True, timeout=timeout)
    if proc.returncode != 0:
        raise RuntimeError(f"{args[0]} failed: {proc.stderr.strip()[-800:]}")
    return proc


def run_ffmpeg(args: list[str], timeout: int = 1800) -> subprocess.CompletedProcess:
    return run([config.FFMPEG_BIN, "-nostdin", "-y", *args], timeout=timeout)


def probe(path: str | Path) -> dict:
    out = subprocess.run(
        [config.FFPROBE_BIN, "-v", "error", "-print_format", "json",
         "-show_format", "-show_streams", str(path)],
        capture_output=True, text=True, timeout=60,
    )
    if out.returncode != 0:
        raise RuntimeError(f"ffprobe failed: {out.stderr.strip()}")
    return json.loads(out.stdout or "{}")


def trim(src: str | Path, dst: str | Path, seconds: float, precise: bool = False) -> Path:
    """Cut `src` to `seconds` and write `dst`.

    The default path remuxes (`-c copy`), which finishes in milliseconds but
    cuts on the nearest keyframe. `precise=True` re-encodes, which is slower but
    lands exactly on the requested time (used when the remux overshoots).
    """
    args = ["-i", str(src), "-t", f"{seconds:.3f}"]
    if precise:
        args += ["-c:v", "libx264", "-preset", "veryfast", "-c:a", "aac"]
    else:
        args += ["-c", "copy"]
    args += ["-movflags", "+faststart", str(dst)]
    run_ffmpeg(args, timeout=1800)
    if not Path(dst).is_file():
        raise RuntimeError(f"trim produced no file at {dst}")
    return Path(dst)


def probe_duration(path: str | Path) -> float:
    info = probe(path)
    duration = info.get("format", {}).get("duration")
    return float(duration) if duration not in (None, "N/A") else 0.0


def has_audio_stream(path: str | Path) -> bool:
    return any(s.get("codec_type") == "audio" for s in probe(path).get("streams", []))


def mean_volume_db(path: str | Path) -> float | None:
    """Return mean volume in dBFS (very low = silent). None if undetectable."""
    proc = subprocess.run(
        [config.FFMPEG_BIN, "-nostdin", "-i", str(path), "-af", "volumedetect", "-f", "null", "-"],
        capture_output=True, text=True, timeout=120,
    )
    for line in proc.stderr.splitlines():
        if "mean_volume:" in line:
            try:
                return float(line.split("mean_volume:")[1].split("dB")[0].strip())
            except ValueError:
                return None
    return None


_filter_cache: dict[str, bool] = {}


def has_filter(name: str) -> bool:
    """Return True if this ffmpeg build provides the named filter."""
    if name not in _filter_cache:
        proc = subprocess.run([config.FFMPEG_BIN, "-hide_banner", "-filters"],
                              capture_output=True, text=True, timeout=60)
        _filter_cache[name] = any(
            line.split()[1:2] == [name] for line in proc.stdout.splitlines() if line.strip()
        )
    return _filter_cache[name]

