"""Timezone-aware scheduling: local wall clock -> UTC for the platforms."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from app import schedule


def test_time_only_today_in_local_tz():
    when = schedule.parse_schedule("23:59", "Asia/Ho_Chi_Minh")
    local = when.astimezone(schedule.resolve_tz("Asia/Ho_Chi_Minh"))
    assert local.hour == 23 and local.minute == 59
    assert when.tzinfo is not None and when.utcoffset() == timedelta(0)


def test_full_datetime_is_converted_to_utc():
    # Vietnam is UTC+7, so 15:00 local == 08:00 UTC
    when = schedule.parse_schedule("2030-11-20 15:00", "Asia/Ho_Chi_Minh")
    assert when == datetime(2030, 11, 20, 8, 0, tzinfo=timezone.utc)


def test_same_wall_clock_different_timezones():
    hanoi = schedule.parse_schedule("2030-11-20 15:00", "Asia/Ho_Chi_Minh")
    berlin = schedule.parse_schedule("2030-11-20 15:00", "Europe/Berlin")
    assert hanoi != berlin
    assert hanoi.hour == 8 and berlin.hour == 14  # CET = UTC+1 in November


def test_past_datetime_is_rejected():
    with pytest.raises(SystemExit):
        schedule.parse_schedule("2020-01-01 10:00", "Asia/Ho_Chi_Minh")


def test_time_only_already_passed_rolls_to_tomorrow():
    tz = schedule.resolve_tz("UTC")
    past = (datetime.now(tz) - timedelta(hours=2)).strftime("%H:%M")
    when = schedule.parse_schedule(past, "UTC")
    assert when > datetime.now(timezone.utc)


def test_unparseable_and_unknown_timezone():
    with pytest.raises(SystemExit):
        schedule.parse_schedule("tomorrow-ish", "UTC")
    with pytest.raises(SystemExit):
        schedule.parse_schedule("15:00", "Mars/Olympus")


def test_platform_payload_formats():
    when = schedule.parse_schedule("2030-11-20 15:00", "Asia/Ho_Chi_Minh")
    assert schedule.to_iso8601_z(when) == "2030-11-20T08:00:00Z"
    assert schedule.to_unix(when) == int(datetime(2030, 11, 20, 8, tzinfo=timezone.utc).timestamp())


def test_describe_shows_local_and_utc():
    when = schedule.parse_schedule("2030-11-20 15:00", "Asia/Ho_Chi_Minh")
    text = schedule.describe(when, "Asia/Ho_Chi_Minh")
    assert "2030-11-20 15:00" in text and "08:00 UTC" in text


def test_as_utc_treats_naive_as_utc():
    naive = datetime(2030, 11, 20, 8, 0)
    assert schedule.as_utc(naive) == datetime(2030, 11, 20, 8, 0, tzinfo=timezone.utc)
    assert schedule.as_utc(None) is None
