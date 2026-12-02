"""Launch many Douyin -> Vietnamese reup flows from a CSV manifest.

Compile your list once (spreadsheet-friendly), then fire the whole day:

    python -m spike.run_batch --manifest data/batch.csv

CSV header (extra columns are ignored, blank cells mean "use the default"):

    url,at,platforms,niche_id,voice_preset_id
    https://www.douyin.com/video/76...,2026-11-21 16:00,tiktok|facebook|youtube,,
    https://v.douyin.com/abcDEF/,16:00,,,

* `at` is a local wall-clock time: 'HH:MM' (today/tomorrow) or an explicit
  'YYYY-MM-DD HH:MM' for any future date. Blank = publish as soon as it renders.
* `platforms` is a subset of tiktok/facebook/youtube separated by '|' (or ';');
  blank = every active account.

Duplicates are detected twice before anything is launched: URLs repeated inside
the manifest, and URLs whose Douyin id already exists in the database. You are
asked what to keep (interactive), or pick a policy with --dup-within/--dup-history.

    python -m spike.run_batch --manifest data/batch.csv --dry-run
    python -m spike.run_batch --example > data/batch.csv
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import config  # noqa: E402
from app.db import Session, init_db  # noqa: E402
from app.models import Video  # noqa: E402
from app.schedule import describe, parse_schedule  # noqa: E402
from spike.run_full_flow import alive, launch_one, video_key  # noqa: E402

CSV_COLUMNS = ("url", "at", "platforms", "niche_id", "voice_preset_id")
EXAMPLE_CSV = """url,at,platforms,niche_id,voice_preset_id
https://www.douyin.com/video/7627045153513493499,2026-11-21 16:00,tiktok|facebook|youtube,,
https://v.douyin.com/abcDEF/,16:00,,,
https://www.douyin.com/video/7627045153513493500,2026-11-22 09:30,youtube,,
"""


@dataclass
class ManifestRow:
    url: str
    at: str | None = None
    platforms: list[str] = field(default_factory=list)
    niche_id: int | None = None
    voice_preset_id: int | None = None
    line: int = 0


@dataclass
class PlanEntry:
    row: ManifestRow
    key: str
    scheduled_utc: datetime | None = None
    error: str | None = None
    allow_repeat: bool = False


def _int(value) -> int | None:
    text = str(value).strip() if value is not None else ""
    return int(text) if text else None


def _platforms(value) -> list[str]:
    """Parse platforms from a cell: accepts '|', ';' or ',' separated (CSV-safe)."""
    if isinstance(value, (list, tuple)):
        items = [str(p) for p in value]
    else:
        items = str(value or "").replace("|", ",").replace(";", ",").split(",")
    return [p.strip().lower() for p in items if p.strip()]


def parse_manifest(path: str | Path) -> list[ManifestRow]:
    """Read a CSV (or JSON list) manifest into rows. Blank lines are skipped."""
    file = Path(path)
    if not file.exists():
        raise SystemExit(f"manifest not found: {file}")
    if file.suffix.lower() == ".json":
        return _parse_json_manifest(file)
    return _parse_csv_manifest(file)


def _parse_csv_manifest(file: Path) -> list[ManifestRow]:
    rows: list[ManifestRow] = []
    with file.open("r", encoding="utf-8-sig", newline="") as fh:
        reader = csv.DictReader(fh)
        if "url" not in (reader.fieldnames or []):
            raise SystemExit(f"{file}: CSV needs a 'url' column; "
                             f"found {reader.fieldnames}")
        for offset, raw in enumerate(reader, start=2):  # line 1 is the header
            url = (raw.get("url") or "").strip()
            if not url:
                continue
            rows.append(ManifestRow(
                url=url,
                at=(raw.get("at") or "").strip() or None,
                platforms=_platforms(raw.get("platforms")),
                niche_id=_int(raw.get("niche_id")),
                voice_preset_id=_int(raw.get("voice_preset_id")),
                line=offset,
            ))
    return rows


def _parse_json_manifest(file: Path) -> list[ManifestRow]:
    try:
        data = json.loads(file.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise SystemExit(f"{file}: cannot read JSON manifest ({exc})") from exc
    if not isinstance(data, list):
        raise SystemExit(f"{file}: JSON manifest must be a list of objects")
    rows: list[ManifestRow] = []
    for index, item in enumerate(data, start=1):
        if not isinstance(item, dict) or not item.get("url"):
            raise SystemExit(f"{file}: entry #{index} needs a 'url'")
        rows.append(ManifestRow(
            url=str(item["url"]).strip(),
            at=str(item.get("at") or "").strip() or None,
            platforms=_platforms(item.get("platforms")),
            niche_id=_int(item.get("niche_id")),
            voice_preset_id=_int(item.get("voice_preset_id")),
            line=index,
        ))
    return rows


def build_plan(rows: list[ManifestRow], timezone: str) -> list[PlanEntry]:
    """Resolve each row's schedule; keep parse errors on the entry instead of aborting."""
    plan: list[PlanEntry] = []
    for row in rows:
        entry = PlanEntry(row=row, key=video_key(row.url))
        try:
            entry.scheduled_utc = parse_schedule(row.at, timezone) if row.at else None
        except SystemExit as exc:  # past/bad date -> remember, skip at launch time
            entry.error = str(exc)
        plan.append(entry)
    return plan


def within_duplicates(plan: list[PlanEntry]) -> dict[str, list[int]]:
    """Map Douyin id -> indices (>1) of URLs repeated inside the manifest."""
    seen: dict[str, list[int]] = {}
    for index, entry in enumerate(plan):
        seen.setdefault(entry.key, []).append(index)
    return {key: idxs for key, idxs in seen.items() if len(idxs) > 1}


def history_matches(db, plan: list[PlanEntry]) -> dict[str, dict]:
    """Map Douyin id -> most recent existing Video summary for ids already in the DB."""
    keys = sorted({entry.key for entry in plan})
    if not keys:
        return {}
    found: dict[str, dict] = {}
    for video in db.query(Video).filter(Video.source_video_id.in_(keys)).all():
        prior = found.get(video.source_video_id)
        if prior is None or video.id > prior["video_id"]:
            found[video.source_video_id] = {
                "video_id": video.id,
                "status": video.status,
                "published_at": video.published_at,
                "created_at": video.created_at,
            }
    return found



def _ask_count(key: str, idxs: list[int], plan: list[PlanEntry], ask, out,
               timezone: str) -> int:
    first = plan[idxs[0]]
    preview = describe(first.scheduled_utc, timezone) if first.scheduled_utc else "no schedule"
    rows = ", ".join(str(plan[i].row.line) for i in idxs)
    out(f"\n  duplicate URL inside the manifest ({len(idxs)}x, rows {rows}):")
    out(f"    {key}  [{preview}]")
    answer = ask(f"    how many copies do you want to reup? "
                 f"[1-{len(idxs)}/all] (default 1): ", "1").strip().lower()
    if answer in ("all", "a"):
        return len(idxs)
    try:
        return max(1, min(len(idxs), int(answer)))
    except ValueError:
        return 1


def _ask_reup(entry: PlanEntry, info: dict, ask, out) -> bool:
    when = info.get("published_at") or info.get("created_at")
    stamp = when.strftime("%Y-%m-%d %H:%M") if hasattr(when, "strftime") else "?"
    out(f"\n  already uploaded: {entry.key} (video {info['video_id']}, "
        f"{info['status']}, {stamp})")
    answer = ask("    reup it anyway? [y/N] (default N): ", "n").strip().lower()
    return answer in ("y", "yes")


def resolve_duplicates(plan: list[PlanEntry], within: dict[str, list[int]],
                       history: dict[str, dict], *, dup_within: str = "ask",
                       dup_history: str = "ask", ask=None, out=print,
                       timezone: str = config.TIMEZONE) -> list[PlanEntry]:
    """Apply the dedup policy/prompt and return the entries that will be launched.

    The 2nd..Nth copy of a repeated URL is flagged ``allow_repeat`` so each gets
    its own Video row (otherwise they would all drive the same pipeline row).
    """
    drop: set[int] = set()

    for key, idxs in within.items():
        count = 1  # keep-first
        if dup_within == "keep-all":
            count = len(idxs)
        elif dup_within == "ask" and ask is not None:
            count = _ask_count(key, idxs, plan, ask, out, timezone)
        for position, index in enumerate(idxs):
            if position >= count:
                drop.add(index)
            elif position > 0:
                plan[index].allow_repeat = True

    for index, entry in enumerate(plan):
        if index in drop:
            continue
        info = history.get(entry.key)
        if not info:
            continue
        reup = dup_history == "reup"
        if dup_history == "ask" and ask is not None:
            reup = _ask_reup(entry, info, ask, out)
        if reup:
            entry.allow_repeat = True
        else:
            drop.add(index)

    return [entry for index, entry in enumerate(plan) if index not in drop]



def _out(*args, **kwargs) -> None:
    """print() that always flushes.

    The batch is usually started as ``nohup ... > batch.log &``: stdout is then a
    file (block-buffered) and the plan/launch lines would sit invisible in memory
    for the whole run.
    """
    kwargs.setdefault("flush", True)
    print(*args, **kwargs)


def _prompt(prompt: str, default: str = "") -> str:
    """input() that survives Ctrl-D / closed stdin by taking the default."""
    try:
        return input(prompt).strip() or default
    except EOFError:
        print()
        return default


def _interactive() -> bool:
    """True only when prompts can safely be asked.

    `sys.stdin.isatty()` alone is not enough: under `nohup ... &` stdin is still
    the terminal but the process is in a background process group, so reading it
    raises SIGTTIN and the shell suspends the job. Require that we own the
    foreground process group of stdin.
    """
    try:
        if not sys.stdin.isatty():
            return False
        return os.tcgetpgrp(sys.stdin.fileno()) == os.getpgrp()
    except (OSError, ValueError, AttributeError):
        return False


def _label(entry: PlanEntry, timezone: str) -> str:
    when = describe(entry.scheduled_utc, timezone) if entry.scheduled_utc else "publish now"
    flags = " [repeat]" if entry.allow_repeat else ""
    platforms = ",".join(entry.row.platforms) or "all"
    return f"at {when} via {platforms}{flags} <- {entry.row.url}"


def launch_plan(entries: list[PlanEntry], timezone: str, dry_run: bool = False,
                out=_out, max_parallel: int = 1, alive_fn=None,
                sleep_fn=time.sleep) -> dict:
    """Launch (or preview) every kept entry; never abort the batch on one failure.

    ``max_parallel`` caps how many flows run at the same time (default 1 =
    sequential). Each flow runs Whisper large-v3 + TTS + ffmpeg, so starting a
    whole day's batch at once exhausts RAM/CPU and every run gets slower.
    """
    alive_fn = alive_fn or alive
    launched: list[dict] = []
    failed: list[tuple[PlanEntry, str]] = []
    pids: list[int] = []
    for entry in entries:
        if entry.error:
            failed.append((entry, entry.error))
            continue
        if dry_run:
            launched.append({"entry": entry, "pid": None, "video_id": None})
            continue
        waited = False
        while sum(1 for pid in pids if alive_fn(pid)) >= max_parallel:
            if not waited:
                out(f"  waiting for a free slot (max {max_parallel} running)...")
                waited = True
            sleep_fn(5)
        try:
            job = launch_one(url=entry.row.url,
                             platforms=entry.row.platforms or None,
                             scheduled_utc=entry.scheduled_utc,
                             niche_id=entry.row.niche_id,
                             voice_preset_id=entry.row.voice_preset_id,
                             force=False, allow_repeat=entry.allow_repeat)
        except SystemExit as exc:  # bad url / no active account / already done
            failed.append((entry, str(exc)))
            continue
        job["entry"] = entry
        launched.append(job)
        pids.append(job["pid"])
        out(f"  launched video={job['video_id']} pid={job['pid']} "
            f"{_label(entry, timezone)}")
    return {"launched": launched, "failed": failed}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description="Launch many Douyin -> Vietnamese reup flows from a CSV manifest")
    ap.add_argument("--manifest", default=None, help="path to the CSV (or JSON) manifest")
    ap.add_argument("--timezone", default=config.TIMEZONE, metavar="IANA",
                    help=f"timezone for the 'at' column (default {config.TIMEZONE})")
    ap.add_argument("--dup-within", default="ask", choices=("ask", "keep-first", "keep-all"),
                    help="policy for URLs repeated inside the manifest")
    ap.add_argument("--dup-history", default="ask", choices=("ask", "skip", "reup"),
                    help="policy for URLs already uploaded before")
    ap.add_argument("--dry-run", action="store_true", help="show the plan, launch nothing")
    ap.add_argument("--max-parallel", type=int, default=1, metavar="N",
                    help="how many flows may run at once (default 1 = sequential; "
                         "each flow is RAM/CPU heavy)")
    ap.add_argument("--yes", action="store_true",
                    help="never prompt; use safe defaults (keep-first / skip)")
    ap.add_argument("--example", action="store_true", help="print a sample CSV and exit")
    args = ap.parse_args(argv)

    if args.example:
        print(EXAMPLE_CSV, end="")
        return 0
    if not args.manifest:
        raise SystemExit("--manifest is required (use --example to see the format)")

    init_db()
    rows = parse_manifest(args.manifest)
    if not rows:
        raise SystemExit(f"{args.manifest}: no usable rows")

    plan = build_plan(rows, args.timezone)
    db = Session()
    try:
        history = history_matches(db, plan)
    finally:
        db.close()
    within = within_duplicates(plan)

    ask = None
    if not args.yes:
        if _interactive():
            ask = _prompt
        else:
            print("(non-interactive shell: duplicates use safe defaults "
                  "keep-first / skip; pass --yes to silence this)")

    kept = resolve_duplicates(plan, within, history,
                              dup_within=args.dup_within, dup_history=args.dup_history,
                              ask=ask, out=_out, timezone=args.timezone)

    kept_ids = {id(entry) for entry in kept}
    valid = [entry for entry in kept if not entry.error]
    invalid = [entry for entry in plan if entry.error]
    dropped = [entry for entry in plan if id(entry) not in kept_ids]

    print(f"\nplan: {len(valid)} to launch | {len(dropped)} duplicate(s) skipped | "
          f"{len(invalid)} invalid row(s)")
    for entry in valid:
        print(f"  - {_label(entry, args.timezone)}")
    for entry in dropped:
        print(f"  ~ skipped duplicate: {_label(entry, args.timezone)}")
    for entry in invalid:
        print(f"  ! row {entry.row.line} {entry.row.url}: {entry.error}")

    if args.dry_run:
        print("\n(dry run - nothing launched)")
        return 0
    if not valid:
        print("nothing to launch")
        return 0

    print()
    result = launch_plan(valid, args.timezone, max_parallel=max(1, args.max_parallel))
    print(f"\nlaunched {len(result['launched'])} flow(s), {len(result['failed'])} failed")
    for entry, reason in result["failed"]:
        print(f"  ! row {entry.row.line} {entry.row.url}: {reason}")
    print("follow with: python -m spike.run_full_flow --jobs")
    return 0 if not result["failed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())

