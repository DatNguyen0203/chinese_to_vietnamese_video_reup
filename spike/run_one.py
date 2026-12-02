"""Phase-0 walking skeleton: drive ONE video end-to-end, publishing in dry-run.

Usage:
  python -m spike.run_one <douyin_url | local_video_path> [--voice PRESET]

Runs download -> ASR -> translate -> dub -> edit -> gate -> dry-run publish and
prints the final status plus the artefacts on disk. No real posting happens: if
there is no active destination account it creates a token-less TikTok account so
the (dry-run) publisher writes a manifest under data/out/tiktok/.
"""
from __future__ import annotations

import argparse
import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import config  # noqa: E402
from app.db import Session, init_db  # noqa: E402
from app.media import probe_duration  # noqa: E402
from app.models import DestinationAccount, Video, VoicePreset  # noqa: E402
from app.worker import process_video  # noqa: E402


def _seed(target: str, voice: str) -> int:
    db = Session()
    try:
        preset = db.query(VoicePreset).filter_by(name=voice).one_or_none()
        source_id = uuid.uuid4().hex[:12]
        local = Path(target)
        if local.is_file():
            video = Video(source_video_id=source_id, url=str(local.resolve()),
                          raw_path=str(local.resolve()),
                          duration=probe_duration(local),
                          status="DOWNLOADED",
                          voice_preset_id=preset.id if preset else None)
        else:
            video = Video(source_video_id=source_id, url=target, status="QUEUED",
                          voice_preset_id=preset.id if preset else None)
        db.add(video)
        if db.query(DestinationAccount).filter_by(active=True).count() == 0:
            db.add(DestinationAccount(platform="tiktok", handle="pilot_dryrun", active=True))
            print("created dry-run TikTok destination (no token -> dry-run publish)")
        db.commit()
        return video.id
    finally:
        db.close()


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("target", help="Douyin video URL, or a local video file path")
    ap.add_argument("--voice", default="male_soft_sell", help="preset from voices.yaml")
    args = ap.parse_args()

    init_db()
    if not config.DEEPSEEK_API_KEY:
        raise SystemExit("DEEPSEEK_API_KEY is not set (see .env)")
    if not (Path(args.target).is_file() or args.target.startswith("http")):
        raise SystemExit(f"not a file or http(s) URL: {args.target}")

    vid = _seed(args.target, args.voice)
    print(f"seeded video id={vid} -> {args.target}")
    status = process_video(vid)

    db = Session()
    try:
        v = db.get(Video, vid)
        print(f"\nFINAL STATUS: {status}")
        print(f"  duration:       {v.duration}")
        print(f"  raw_path:       {v.raw_path}")
        print(f"  dub_audio_path: {v.dub_audio_path}")
        print(f"  final_path:     {v.final_path}")
        print(f"  error:          {v.error}")
        print(f"  cost_usd:       {v.cost_usd}")
    finally:
        db.close()


if __name__ == "__main__":
    main()
