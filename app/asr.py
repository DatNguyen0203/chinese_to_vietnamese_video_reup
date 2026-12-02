"""Chinese ASR with word-level timestamps.

Backends (set REUP_ASR_BACKEND):
  whisper    - faster-whisper, default pilot backend, word timestamps built in.
  paraformer - FunASR Paraformer-zh, usually the most accurate Mandarin option.
  sensevoice - FunASR SenseVoice-small, fast and strong for Mandarin.

The pipeline only consumes [{start, end, text}] word rows, so swapping backends
is a drop-in change.
"""
from __future__ import annotations

import logging
import re
import unicodedata
from pathlib import Path

from . import config

log = logging.getLogger(__name__)

_whisper_model = None


def _get_whisper():
    global _whisper_model
    if _whisper_model is None:
        from faster_whisper import WhisperModel

        _whisper_model = WhisperModel(
            config.WHISPER_MODEL,
            device=config.WHISPER_DEVICE,
            compute_type=config.WHISPER_COMPUTE,
        )
    return _whisper_model


def _transcribe_whisper(path: str, language: str) -> list[dict]:
    model = _get_whisper()
    segments, _info = model.transcribe(
        path,
        language=language,
        word_timestamps=True,
        vad_filter=True,
        beam_size=5,
    )
    words: list[dict] = []
    for seg in segments:
        for w in seg.words or []:
            text = (w.word or "").strip()
            if not text:
                continue
            words.append({"start": round(w.start, 3), "end": round(w.end, 3), "text": text})
    return words


def _is_punct(ch: str) -> bool:
    return unicodedata.category(ch).startswith("P")


def _align_funasr_item(text: str, pairs: list) -> list[dict]:
    """Map FunASR char-level [start_ms, end_ms] stamps onto the recognised text.

    Paraformer emits one timestamp per recognised character, but the punc_model
    adds punctuation to ``text``. Stripping whitespace/punctuation restores 1:1
    alignment; when the counts still differ we fall back to one sentence-level
    row with the correct span instead of duplicating the full text per token.
    """
    chars = [c for c in re.sub(r"\s+", "", text) if not _is_punct(c)]
    if chars and len(chars) == len(pairs):
        return [{"start": s / 1000.0, "end": e / 1000.0, "text": c}
                for c, (s, e) in zip(chars, pairs)]
    log.warning("FunASR misalignment (chars=%d, stamps=%d); using sentence-level row",
                len(chars), len(pairs))
    return [{"start": pairs[0][0] / 1000.0, "end": pairs[-1][1] / 1000.0,
             "text": text.strip()}]


def _transcribe_funasr(path: str, kind: str) -> list[dict]:
    """Paraformer-zh / SenseVoice via FunASR. Requires `pip install funasr`."""
    try:
        from funasr import AutoModel
    except ImportError as exc:  # pragma: no cover - optional dependency
        raise RuntimeError(
            f"ASR backend '{kind}' needs funasr. Install with: pip install funasr"
        ) from exc

    if kind == "paraformer":
        model = AutoModel(model="paraformer-zh", vad_model="fsmn-vad", punc_model="ct-punc")
    elif kind == "sensevoice":
        model = AutoModel(model="iic/SenseVoiceSmall", trust_remote_code=True, vad_model="fsmn-vad")
    else:  # pragma: no cover - guarded by config
        raise RuntimeError(f"Unknown ASR backend {kind}")

    result = model.generate(input=str(path), return_raw_text=False)
    words: list[dict] = []
    missing_ts = False
    for item in result or []:
        text = str(item.get("text", "")).strip()
        pairs = [ts for ts in (item.get("timestamp") or [])
                 if isinstance(ts, (list, tuple)) and len(ts) == 2]
        if pairs and text:
            words.extend(_align_funasr_item(text, pairs))
        elif text:
            missing_ts = True
    if not words and missing_ts:
        raise RuntimeError(
            f"ASR backend '{kind}' returned text but no timestamps. SenseVoice-small "
            "does not provide word-level timing with this harness; use "
            "REUP_ASR_BACKEND=paraformer or whisper for timestamped output."
        )
    return words


def transcribe(path: str | Path, language: str = "zh") -> list[dict]:
    """Return monotonic word rows: [{start, end, text}] in seconds."""
    path = str(path)
    if not Path(path).is_file():
        raise FileNotFoundError(path)

    backend = config.ASR_BACKEND
    if backend == "whisper":
        words = _transcribe_whisper(path, language)
    elif backend in ("paraformer", "sensevoice"):
        words = _transcribe_funasr(path, backend)
    else:
        raise RuntimeError(f"Unknown REUP_ASR_BACKEND={backend!r}")

    words = [w for w in words if w["text"] and w["end"] > w["start"]]
    if not words:
        raise ValueError("ASR returned no words (empty or non-speech audio)")
    words.sort(key=lambda w: w["start"])
    log.info("ASR %s: %d words via %s", Path(path).name, len(words), backend)
    return words
