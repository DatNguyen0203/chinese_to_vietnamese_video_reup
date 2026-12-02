"""Generate ASS subtitles from dub segments (Vietnamese diacritics, mobile-readable)."""
from __future__ import annotations

from pathlib import Path

ASS_HEADER = """[Script Info]
ScriptType: v4.00+
PlayResX: 1080
PlayResY: 1920
WrapStyle: 0

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, OutlineColour, BackColour, Bold, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: VN,{font},{size},&H00FFFFFF,&H00000000,&H64000000,-1,4,1,2,70,70,{margin_v},1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""


def _ass_time(seconds: float) -> str:
    seconds = max(0.0, seconds)
    h = int(seconds // 3600)
    m = int((seconds % 3600) // 60)
    s = seconds % 60
    return f"{h}:{m:02d}:{s:05.2f}"


def _wrap(text: str, max_chars: int = 28) -> str:
    """Break a line into at most two balanced ASS lines."""
    words = text.split()
    if len(text) <= max_chars or len(words) < 2:
        return text
    lines, current = [], ""
    for word in words:
        if current and len(current) + 1 + len(word) > max_chars:
            lines.append(current)
            current = word
        else:
            current = f"{current} {word}".strip()
    if current:
        lines.append(current)
    return "\\N".join(lines[:3])


def _escape(text: str) -> str:
    return text.replace("{", "(").replace("}", ")").replace("\n", " ").strip()


def build_ass(segments: list[dict], path: str | Path, font: str = "Noto Sans",
              size: int = 64, margin_v: int = 260) -> Path:
    path = Path(path)
    body = [ASS_HEADER.format(font=font, size=size, margin_v=margin_v)]
    for seg in segments:
        start, end = float(seg["start"]), float(seg["end"])
        if end - start < 0.15:
            continue
        raw = seg.get("text") or seg.get("vi_text") or ""
        if not raw.strip():
            continue
        text = _wrap(_escape(raw))
        body.append(
            f"Dialogue: 0,{_ass_time(start)},{_ass_time(end)},VN,,0,0,0,,{text}"
        )
    path.write_text("\n".join(body) + "\n", encoding="utf-8")
    return path
