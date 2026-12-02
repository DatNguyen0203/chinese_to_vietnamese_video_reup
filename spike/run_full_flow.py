"""Launch a full Douyin -> translated/re-dubbed -> published flow in the background.

One detached process per video, so you can fire several flows at once:

    # one video, pick the platforms
    python -m spike.run_full_flow --url "https://www.douyin.com/video/7..." \
        --platforms tiktok,youtube

    # fire-and-forget (don't follow the log)
    python -m spike.run_full_flow --url "..." --platforms facebook --no-tail

    # see what is running / tail a flow started earlier
    python -m spike.run_full_flow --jobs
    python -m spike.run_full_flow --follow 12

The flow itself runs as `python -m app.flow_runner` in a new session (survives
Ctrl-C on the launcher), writing everything to data/logs/video_<id>.log. The
launcher streams that file until the runner writes its __FLOW_RESULT__ sentinel.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import config, ingest  # noqa: E402
from app.db import Session, init_db  # noqa: E402
from app.flow_runner import SENTINEL  # noqa: E402
from app.models import DestinationAccount, Video  # noqa: E402
from app.schedule import describe, parse_schedule  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
KNOWN_PLATFORMS = ("tiktok", "facebook", "instagram", "youtube")
TERMINAL = ("PUBLISHED", "QUARANTINED", "FAILED")


def video_key(url: str) -> str:
    """Stable id for a Douyin URL (the numeric aweme id when present)."""
    match = re.search(r"/video/(\d+)", ingest.normalize_url(url))
    if match:
        return match.group(1)
    match = re.search(r"(\d{8,})", url)
    return match.group(1) if match else f"manual_{abs(hash(url))}"


def pid_path(video_id: int) -> Path:
    return config.LOG_DIR / f"video_{video_id}.pid"


def log_path(video_id: int) -> Path:
    return config.LOG_DIR / f"video_{video_id}.log"


def write_job(video_id: int, pid: int, platforms: list[str] | None, url: str,
              scheduled_at=None) -> None:
    pid_path(video_id).write_text(json.dumps({
        "video_id": video_id,
        "pid": pid,
        "platforms": platforms or [],
        "url": url,
        "started_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "scheduled_at": scheduled_at.isoformat(timespec="seconds") if scheduled_at else None,
        "log": str(log_path(video_id)),
    }, ensure_ascii=False, indent=2), encoding="utf-8")


def _is_zombie(pid: int) -> bool:
    """True when the kernel reports ``pid`` as defunct (exited, not yet reaped)."""
    try:
        out = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)],
                             capture_output=True, text=True, timeout=5).stdout
    except (OSError, subprocess.SubprocessError):
        return False
    return out.strip().startswith("Z")


def alive(pid: int) -> bool:
    """True while ``pid`` is actually *running* - a zombie counts as dead.

    Each flow is spawned as our child, so when it exits it stays a zombie until
    it is reaped, and the kernel still accepts ``kill(pid, 0)``. A naive check
    therefore reports "running" forever and ``run_batch --max-parallel`` never
    frees the slot (the batch hung 30+ min on a dead flow). Reap our own
    children here and inspect the state for pids that are not ours.
    """
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:  # exists, but owned by someone else
        return not _is_zombie(pid)
    except OSError:
        return False
    try:  # our child? this also reaps it if it already exited
        reaped, _ = os.waitpid(pid, os.WNOHANG)
    except ChildProcessError:
        return not _is_zombie(pid)
    return reaped != pid


def tail(path: Path, timeout: float | None = None) -> str | None:
    """Stream a growing log file until the sentinel line appears."""
    deadline = time.monotonic() + timeout if timeout else None
    if not path.exists():
        path.touch()
    with path.open("r", encoding="utf-8", errors="replace") as fh:
        while True:
            line = fh.readline()
            if line:
                print(line, end="", flush=True)
                if SENTINEL in line:
                    return line.rstrip("\n")
                continue
            if deadline is not None and time.monotonic() > deadline:
                print(f"\n[tail timeout after {timeout:.0f}s - the flow keeps running]",
                      flush=True)
                return None
            time.sleep(0.4)


def list_jobs() -> None:
    jobs = sorted(config.LOG_DIR.glob("video_*.pid"))
    if not jobs:
        print("no flows launched yet")
        return
    print(f"{'video':>5}  {'pid':>7}  {'state':<8} {'started':<20} "
          f"{'scheduled (UTC)':<20} platforms  url")
    for job in jobs:
        try:
            info = json.loads(job.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        state = "running" if alive(int(info.get("pid") or 0)) else "finished"
        print(f"{info.get('video_id'):>5}  {info.get('pid'):>7}  {state:<8} "
              f"{info.get('started_at', '')[:19]:<20} "
              f"{(info.get('scheduled_at') or '-')[:19]:<20} "
              f"{','.join(info.get('platforms') or []) or 'all':<10} {info.get('url', '')}")


def resolve_platforms(db, requested: list[str] | None) -> list[str] | None:
    """Fail fast when a requested platform has no active account."""
    rows = db.query(DestinationAccount).filter_by(active=True).all()
    available = {r.platform for r in rows}
    if not requested:
        return None
    unknown = [p for p in requested if p not in KNOWN_PLATFORMS]
    if unknown:
        raise SystemExit(f"unknown platform(s): {', '.join(unknown)}; "
                         f"choose from {', '.join(KNOWN_PLATFORMS)}")
    missing = [p for p in requested if p not in available]
    if missing:
        raise SystemExit(f"no active account for: {', '.join(missing)}; "
                         f"available: {', '.join(sorted(available)) or 'none'}")
    return requested


def find_or_create_video(db, url: str, niche_id: int | None,
                         voice_preset_id: int | None, force: bool,
                         allow_repeat: bool = False) -> Video:
    key = video_key(url)
    if allow_repeat:
        # Deliberate second/third reup of the same Douyin id -> a fresh row so
        # it does not share pipeline state with the earlier attempt.
        video = Video(source_channel_id=None, source_video_id=key, url=url,
                      niche_id=niche_id, voice_preset_id=voice_preset_id,
                      status="QUEUED")
        db.add(video)
        db.commit()
        return video
    video = (db.query(Video).filter_by(source_video_id=key)
             .order_by(Video.id.desc()).first())
    if video and video.status in TERMINAL and not force:
        raise SystemExit(f"video {video.id} is already {video.status}; "
                         f"pass --force to run it again")
    if video is None:
        video = Video(source_channel_id=None, source_video_id=key, url=url,
                      niche_id=niche_id, voice_preset_id=voice_preset_id,
                      status="QUEUED")
        db.add(video)
        db.commit()
    else:
        if niche_id is not None:
            video.niche_id = niche_id
        if voice_preset_id is not None:
            video.voice_preset_id = voice_preset_id
        if force:
            video.status = "QUEUED"
            video.retries = 0
            video.error = None
        db.commit()
    return video


def launch_one(*, url: str, platforms: list[str] | None = None,
               scheduled_utc: datetime | None = None,
               niche_id: int | None = None,
               voice_preset_id: int | None = None,
               force: bool = False,
               allow_repeat: bool = False) -> dict:
    """Create/reuse the Video row and spawn its detached flow process.

    Shared by the single-video CLI and the batch launcher. Raises SystemExit
    (from find_or_create_video / resolve_platforms) on bad input so the caller
    can decide whether to abort or skip the entry.
    """
    url = ingest.normalize_url(url)
    db = Session()
    try:
        resolved = resolve_platforms(db, platforms)
        video = find_or_create_video(db, url, niche_id, voice_preset_id, force,
                                     allow_repeat=allow_repeat)
        if scheduled_utc is not None:
            video.publish_scheduled_at = scheduled_utc
            db.commit()
        video_id, status = video.id, video.status
    finally:
        db.close()

    # Detach: new session (survives Ctrl-C / terminal close), output -> per-flow log.
    cmd = [sys.executable, "-m", "app.flow_runner", "--video-id", str(video_id),
           "--log", str(log_path(video_id))]
    if resolved:
        cmd += ["--platforms", ",".join(resolved)]
    proc = subprocess.Popen(cmd, cwd=str(ROOT), stdin=subprocess.DEVNULL,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            start_new_session=True)
    write_job(video_id, proc.pid, resolved, url, scheduled_utc)
    return {"video_id": video_id, "pid": proc.pid, "status": status,
            "platforms": resolved or [], "scheduled_utc": scheduled_utc, "url": url}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description="Launch a Douyin -> Vietnamese reup flow in the background")
    ap.add_argument("--url", default=None, help="Douyin video/share URL")
    ap.add_argument("--platforms", default=None,
                    help="comma separated subset of tiktok,facebook,instagram,youtube "
                         "(default: every active account)")
    ap.add_argument("--niche-id", type=int, default=None)
    ap.add_argument("--voice-preset-id", type=int, default=None)
    ap.add_argument("--at", default=None, metavar="TIME",
                    help="publish at this local time: '15:00' (today/tomorrow) or "
                         "'2026-11-20 15:00'. Native scheduling on Facebook + YouTube; "
                         "TikTok still needs a manual schedule in the app.")
    ap.add_argument("--timezone", default=config.TIMEZONE, metavar="IANA",
                    help=f"timezone for --at (default {config.TIMEZONE})")
    ap.add_argument("--force", action="store_true",
                    help="re-run a video that already finished (resets it to QUEUED)")
    ap.add_argument("--no-tail", action="store_true", help="return immediately after launching")
    ap.add_argument("--tail-timeout", type=float, default=7200,
                    help="max seconds to follow the log (default 7200)")
    ap.add_argument("--follow", type=int, default=None, metavar="VIDEO_ID",
                    help="tail an existing flow's log instead of launching")
    ap.add_argument("--jobs", action="store_true", help="list launched flows and exit")
    args = ap.parse_args(argv)

    init_db()

    if args.jobs:
        list_jobs()
        return 0

    if args.follow is not None:
        path = log_path(args.follow)
        if not path.exists():
            raise SystemExit(f"no log for video {args.follow} ({path})")
        print(f"following {path}", flush=True)
        tail(path, args.tail_timeout)
        return 0

    if not args.url:
        raise SystemExit("--url is required (or use --jobs / --follow)")

    requested = None
    if args.platforms:
        requested = [p.strip().lower() for p in args.platforms.split(",") if p.strip()]
    scheduled_utc = parse_schedule(args.at, args.timezone) if args.at else None

    job = launch_one(url=args.url, platforms=requested, scheduled_utc=scheduled_utc,
                     niche_id=args.niche_id, voice_preset_id=args.voice_preset_id,
                     force=args.force)
    video_id, platforms, status = job["video_id"], job["platforms"], job["status"]

    print(f"launched video={video_id} pid={job['pid']} status={status} "
          f"platforms={','.join(platforms) if platforms else 'all active'}")
    if scheduled_utc is not None:
        print(f"scheduled publish: {describe(scheduled_utc, args.timezone)}")
        print("  -> Facebook + YouTube are scheduled natively on the platform;")
        print("     TikTok has no scheduling API here, so post it manually from the app.")
    print(f"log: {log_path(video_id)}")
    if args.no_tail:
        print("(running in the background; follow with "
              f"--follow {video_id} or tail -f the log)")
        return 0

    print("-" * 70, flush=True)
    try:
        result = tail(log_path(video_id), args.tail_timeout)
    except KeyboardInterrupt:
        print(f"\n[stopped following - flow {video_id} keeps running in the background]")
        return 0
    print("-" * 70)
    if result and "exit=0" in result:
        print(f"flow {video_id} finished successfully")
        return 0
    print(f"flow {video_id} did not succeed - inspect {log_path(video_id)}")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
