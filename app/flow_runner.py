"""Run the whole pipeline for ONE video as its own process.

This is the backend half of `spike/run_full_flow.py`: the launcher spawns it
detached (one process per video, so several flows can run concurrently), and it
writes everything it does to a dedicated log file that the launcher tails.

    python -m app.flow_runner --video-id 12 --platforms tiktok,youtube \
        --log data/logs/video_12.log

The last line of the log is a sentinel so tailers know the run finished:

    __FLOW_RESULT__ status=PUBLISHED exit=0 elapsed=812.4
"""
from __future__ import annotations

import argparse
import logging
import sys
import time
from pathlib import Path

from . import config
from .db import Session, init_db
from .models import Video
from .schedule import as_utc, to_iso8601_z
from .worker import process_video

SENTINEL = "__FLOW_RESULT__"
TERMINAL = ("PUBLISHED", "SCHEDULED", "QUARANTINED", "MISSING", "FAILED")
SUCCESS = ("PUBLISHED", "SCHEDULED")


def setup_logging(log_path: Path) -> None:
    """Log to the per-flow file *and* stdout, flushing every record (tailable)."""
    log_path.parent.mkdir(parents=True, exist_ok=True)
    fmt = logging.Formatter("%(asctime)s %(levelname)-5s %(name)s | %(message)s",
                            datefmt="%H:%M:%S")
    file_handler = logging.FileHandler(log_path, encoding="utf-8")
    file_handler.setFormatter(fmt)
    stream_handler = logging.StreamHandler(sys.stdout)
    stream_handler.setFormatter(fmt)
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    root.handlers[:] = [file_handler, stream_handler]
    # Third-party request logs are noisy and can leak tokens in URLs.
    for noisy in ("httpx", "httpcore", "urllib3", "yt_dlp"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


def parse_platforms(value: str | None) -> list[str] | None:
    """'TikTok, youtube ,,' -> ['tiktok', 'youtube']; empty/None -> None (=all)."""
    if not value:
        return None
    platforms = [p.strip().lower() for p in value.split(",") if p.strip()]
    return platforms or None


def emit_sentinel(log: logging.Logger, status: str, code: int, elapsed: float) -> None:
    """Write the end-of-run marker to the log (tailers stop here) and stdout."""
    line = f"{SENTINEL} status={status} exit={code} elapsed={elapsed:.1f}"
    log.info(line)          # lands in the log file -> launcher's tail sees it
    print(line, flush=True)  # visible when the runner is invoked directly


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Run the full pipeline for one video id")
    ap.add_argument("--video-id", type=int, required=True)
    ap.add_argument("--platforms", default=None, help="comma separated; empty = all active")
    ap.add_argument("--log", default=None, help="log file path (default data/logs/video_<id>.log)")
    args = ap.parse_args(argv)

    video_id = args.video_id
    platforms = parse_platforms(args.platforms)
    log_path = Path(args.log) if args.log else config.LOG_DIR / f"video_{video_id}.log"
    setup_logging(log_path)
    log = logging.getLogger("flow")

    init_db()
    db = Session()
    try:
        video = db.get(Video, video_id)
        if video is None:
            log.error("video %s not found", video_id)
            emit_sentinel(log, "MISSING", 1, 0.0)
            return 1
        url, status = video.url, video.status
        scheduled = video.publish_scheduled_at
    finally:
        db.close()

    log.info("flow start video=%s status=%s platforms=%s", video_id, status,
             ",".join(platforms) if platforms else "all active")
    log.info("source url: %s", url)
    if scheduled:
        log.info("scheduled publish at %s (native platform scheduling)",
                 to_iso8601_z(as_utc(scheduled)))
    started = time.monotonic()
    if status in TERMINAL:
        log.warning("video %s is already %s; nothing to do", video_id, status)
        emit_sentinel(log, status, 0, 0.0)
        return 0

    code = 0
    try:
        final = process_video(video_id, platforms)
    except Exception as exc:  # noqa: BLE001 - surface it in the log, not a traceback dump
        log.exception("flow crashed: %s", exc)
        final, code = "CRASHED", 1
    if final not in SUCCESS:
        code = 1
    elapsed = time.monotonic() - started
    log.info("flow done video=%s status=%s in %.1fs", video_id, final, elapsed)
    emit_sentinel(log, final, code, elapsed)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
