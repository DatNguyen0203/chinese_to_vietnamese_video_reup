"""Phase 0 spike: compare Chinese ASR backends on real Douyin clips.

Usage:
  python -m spike.asr_ab <video_path_or_url> [--backend whisper|paraformer|sensevoice|all] [--segment]

Reports wall-clock time, word count, first words, and (with --segment) the
sentence beats produced by DeepSeek. Does not write to the DB.
"""
from __future__ import annotations

import argparse
import importlib
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import config, ingest  # noqa: E402


def _resolve(target: str) -> Path:
    if target.startswith("http"):
        try:
            return ingest.download(target)
        except Exception as exc:  # noqa: BLE001
            raise SystemExit(f"download failed: {exc}")
    path = Path(target)
    if not path.is_file():
        raise SystemExit(f"not found: {path}")
    return path


def run_backend(name: str, path: Path) -> list[dict]:
    import app.asr as asr_mod

    origin = asr_mod.config.ASR_BACKEND
    asr_mod.config.ASR_BACKEND = name
    try:
        start = time.time()
        words = asr_mod.transcribe(path, language="zh")
        elapsed = time.time() - start
    finally:
        asr_mod.config.ASR_BACKEND = origin
    dur = max((w["end"] for w in words), default=0.0)
    print(f"\n=== {name} ===")
    print(f"words={len(words)} audio_sec={dur:.1f} wall_sec={elapsed:.1f} "
          f"realtime_factor={elapsed / dur if dur else 0:.2f}x")
    for w in words[:20]:
        print(f"  {w['start']:6.2f}-{w['end']:6.2f}  {w['text']}")
    return words


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("target")
    ap.add_argument("--backend", default="all",
                    choices=["whisper", "paraformer", "sensevoice", "all"])
    ap.add_argument("--segment", action="store_true", help="also run beat segmentation")
    args = ap.parse_args()

    path = _resolve(args.target)
    names = ["whisper", "paraformer", "sensevoice"] if args.backend == "all" else [args.backend]
    results = {}
    for name in names:
        try:
            results[name] = run_backend(name, path)
        except Exception as exc:  # noqa: BLE001 - A/B comparison should continue
            print(f"\n=== {name} ===\nFAILED: {exc}")

    if args.segment and results:
        from app.segment import segment_words
        from app.translate import DeepSeekClient

        best = max(results, key=lambda k: len(results[k]))
        words = results[best]
        beats = segment_words(words, DeepSeekClient())
        print(f"\n=== beats from {best} ({len(beats)}) ===")
        for b in beats:
            print(f"  {b['start']:6.2f}-{b['end']:6.2f}  {b['text']}")
        _ = config  # keep import for env loading side-effects


if __name__ == "__main__":
    main()
