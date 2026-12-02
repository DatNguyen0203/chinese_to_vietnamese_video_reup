"""Final render: strip original audio, add dub, burn subs, 9:16, cover overlays.

Extension point: append FFmpeg filters/inputs in `render()` for music, intro,
brand frame, etc. Keep v1 to the four required effects only.
"""
from __future__ import annotations

from pathlib import Path

from . import config
from .media import has_filter, run_ffmpeg


def _escape_filter_path(path: str) -> str:
    # ffmpeg filter args need ':' and '\' escaped, and the whole value single-quoted.
    return path.replace("\\", "\\\\").replace(":", "\\:").replace("'", "\\'")


def render(
    video_path: str | Path,
    dub_wav: str | Path,
    ass_path: str | Path,
    out_path: str | Path,
    cover_bottom_frac: float = 0.20,
    crf: int = 20,
    preset: str = "",
    burn_subtitles: bool = True,
) -> Path:
    out_path = Path(out_path)
    preset = preset or config.X264_PRESET
    w, h = config.TARGET_W, config.TARGET_H
    band = int(h * cover_bottom_frac)

    filters = [
        f"scale={w}:{h}:force_original_aspect_ratio=increase",
        f"crop={w}:{h}",
    ]
    if band > 0:
        # Solid band over the bottom (Douyin handle/watermark + hardcoded subs).
        filters.append(f"drawbox=x=0:y={h - band}:w={w}:h={band}:color=black@0.92:t=fill")
    if burn_subtitles:
        if not has_filter("subtitles"):
            raise RuntimeError(
                "This ffmpeg build has no 'subtitles' filter (libass missing). "
                "Install an ffmpeg with libass, e.g. `brew install ffmpeg-full` and set "
                "REUP_FFMPEG_BIN to its keg-only path, then verify: "
                "$(brew --prefix ffmpeg-full)/bin/ffmpeg -filters | grep subtitles"
            )
        filters.append(
            "subtitles=filename='{}':fontsdir='{}'".format(
                _escape_filter_path(str(ass_path)),
                _escape_filter_path(str(config.FONTS_DIR)),
            )
        )


    run_ffmpeg([
        "-i", str(video_path),
        "-i", str(dub_wav),
        "-vf", ",".join(filters),
        "-map", "0:v:0", "-map", "1:a:0",
        "-c:v", "libx264", "-crf", str(crf), "-preset", preset,
        "-pix_fmt", "yuv420p", "-movflags", "+faststart",
        # apad makes the audio stream effectively endless so `-shortest` bounds
        # the output to the *video* length (padding silent audio) instead of
        # truncating the video when the dub track is slightly shorter.
        "-af", "apad",
        "-c:a", "aac", "-b:a", "128k", "-ar", "48000", "-ac", "2",
        "-shortest", str(out_path),
    ])
    return out_path
