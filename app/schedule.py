"""Scheduled-publish helpers: local wall clock + IANA timezone -> platform payloads.

Meta and Google both expect the schedule in UTC (Meta wants a unix timestamp,
YouTube an ISO 8601 `...Z` string), while humans think in local time. Everything
that parses/formatting a schedule lives here so the CLI, the worker and the
publishers agree on the rules:

  * `15:00`            -> today at 15:00 in the given timezone (tomorrow if past)
  * `2026-11-20 15:00` -> that wall-clock time in the given timezone
  * already past       -> SystemExit (never silently publish immediately)
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

TIME_FORMATS = (
    "%Y-%m-%d %H:%M:%S",
    "%Y-%m-%d %H:%M",
    "%Y-%m-%dT%H:%M:%S",
    "%Y-%m-%dT%H:%M",
    "%H:%M:%S",
    "%H:%M",
)
TIME_ONLY_MAX_LEN = 8  # "15:00:00"


def resolve_tz(name: str) -> ZoneInfo:
    try:
        return ZoneInfo(name)
    except ZoneInfoNotFoundError as exc:
        raise SystemExit(f"unknown timezone {name!r} (use an IANA name like "
                         f"Asia/Ho_Chi_Minh, UTC, Europe/Berlin)") from exc


def parse_schedule(at: str, tz_name: str) -> datetime:
    """Return an aware UTC datetime for a local `at` wall-clock string."""
    tz = resolve_tz(tz_name)
    text = at.strip().replace(" ", " ", 1)
    parsed = None
    for fmt in TIME_FORMATS:
        try:
            parsed = datetime.strptime(text, fmt)
            break
        except ValueError:
            continue
    if parsed is None:
        raise SystemExit(f"cannot parse --at {at!r}; use 'HH:MM' or 'YYYY-MM-DD HH:MM'")

    time_only = len(text) <= TIME_ONLY_MAX_LEN
    now_local = datetime.now(tz)
    if time_only:
        parsed = parsed.replace(year=now_local.year, month=now_local.month,
                                day=now_local.day)
    local = parsed.replace(tzinfo=tz)
    if local <= now_local:
        if time_only:
            local += timedelta(days=1)  # "15:00" already gone -> tomorrow
        else:
            raise SystemExit(f"--at {at!r} ({tz_name}) is in the past "
                             f"(now {now_local:%Y-%m-%d %H:%M})")
    return local.astimezone(timezone.utc)


def to_unix(value: datetime) -> int:
    """Unix seconds, as Meta expects for scheduled_publish_time."""
    return int(value.timestamp())


def to_iso8601_z(value: datetime) -> str:
    """'2026-11-20T08:00:00Z', as YouTube expects for status.publishAt."""
    return value.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def describe(value: datetime, tz_name: str) -> str:
    """Human summary used in CLI/log output, e.g. '15:00 UTC+7 (08:00 UTC)'."""
    local = value.astimezone(resolve_tz(tz_name))
    raw = local.strftime("%z") or "+0000"          # e.g. "+0700"
    hours, minutes = int(raw[1:3]), int(raw[3:5])
    offset = f"UTC{raw[0]}{hours}" + (f":{minutes:02d}" if minutes else "")
    return f"{local:%Y-%m-%d %H:%M} {offset} ({value:%H:%M} UTC)"


def as_utc(value: datetime | None) -> datetime | None:
    """Treat naive datetimes (SQLite) as UTC."""
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)
