from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo

import pytest

from services.scheduling import SchedulingError, available_starts, plan_booking


UTC = timezone.utc
WEEKDAYS = {
    "0": [{"start": "09:00", "end": "17:00"}],
    "1": [{"start": "09:00", "end": "17:00"}],
    "2": [{"start": "09:00", "end": "17:00"}],
    "3": [{"start": "09:00", "end": "17:00"}],
    "4": [{"start": "09:00", "end": "17:00"}],
}


def plan(start: str, duration: int, **overrides):
    values = {
        "start_utc": datetime.fromisoformat(start.replace("Z", "+00:00")),
        "duration_minutes": duration,
        "buffer_minutes": 0,
        "timezone_name": "Europe/Warsaw",
        "working_hours": WEEKDAYS,
        "slot_minutes": 30,
    }
    values.update(overrides)
    return plan_booking(**values)


def test_multi_day_job_skips_closed_days_and_buffer_uses_open_time():
    result = plan(
        "2026-01-02T15:00:00Z",
        120,
        buffer_minutes=30,
    )

    assert result.end_utc == datetime(2026, 1, 5, 9, tzinfo=UTC)
    assert result.occupied_until_utc == datetime(2026, 1, 5, 9, 30, tzinfo=UTC)
    assert [slot.partition_date for slot in result.slots] == [
        "2026-01-02",
        "2026-01-02",
        "2026-01-05",
        "2026-01-05",
        "2026-01-05",
    ]


def test_partial_final_slot_is_rounded_up():
    result = plan("2026-01-05T08:00:00Z", 20)
    assert [slot.row_key for slot in result.slots] == ["0900"]


def test_booking_start_must_be_on_slot_grid_and_inside_open_hours():
    with pytest.raises(SchedulingError, match="invalid_slot"):
        plan("2026-01-05T08:15:00Z", 30)
    with pytest.raises(SchedulingError, match="outside_hours"):
        plan("2026-01-05T07:30:00Z", 30)


def test_custom_hours_exception_replaces_the_facility_schedule():
    exception = {
        "startDate": "2026-01-05",
        "endDate": "2026-01-05",
        "bayId": None,
        "kind": "custom_hours",
        "customHours": {"0": [{"start": "12:00", "end": "14:00"}]},
    }
    result = plan(
        "2026-01-05T11:00:00Z",
        30,
        exceptions=[exception],
    )
    assert result.end_utc == datetime(2026, 1, 5, 11, 30, tzinfo=UTC)


def test_spring_dst_gap_is_handled_using_utc_elapsed_working_time():
    result = plan(
        "2026-03-28T23:00:00Z",
        180,
        working_hours={"6": [{"start": "00:00", "end": "04:00"}]},
    )
    assert result.end_utc == datetime(2026, 3, 29, 2, tzinfo=UTC)
    assert len(result.slots) == 6


def test_fall_dst_repeated_wall_time_has_distinct_slot_keys():
    result = plan(
        "2026-10-24T23:00:00Z",
        240,
        working_hours={"6": [{"start": "01:00", "end": "04:00"}]},
    )
    assert result.end_utc == datetime(2026, 10, 25, 3, tzinfo=UTC)
    assert len({(slot.partition_date, slot.row_key) for slot in result.slots}) == 8
    assert "0200b" in [slot.row_key for slot in result.slots]


def test_availability_excludes_closed_bay_and_respects_date():
    exception = {
        "startDate": "2026-01-05",
        "endDate": "2026-01-05",
        "bayId": "bay-1",
        "kind": "closed",
    }
    plans = available_starts(
        day=date(2026, 1, 5),
        duration_minutes=60,
        buffer_minutes=0,
        timezone_name="Europe/Warsaw",
        working_hours=WEEKDAYS,
        slot_minutes=30,
        exceptions=[exception],
        bay_id="bay-1",
    )
    assert plans == []


def test_slot_grid_is_relative_to_local_midnight_for_non_hour_slots():
    result = plan(
        "2026-01-05T09:30:00Z",
        30,
        slot_minutes=90,
    )
    assert result.start_utc.astimezone(ZoneInfo("Europe/Warsaw")).strftime("%H:%M") == "10:30"

    starts = available_starts(
        day=date(2026, 1, 5),
        duration_minutes=30,
        buffer_minutes=0,
        timezone_name="Europe/Warsaw",
        working_hours=WEEKDAYS,
        slot_minutes=90,
    )
    assert [
        item.start_utc.astimezone(ZoneInfo("Europe/Warsaw")).strftime("%H:%M")
        for item in starts[:2]
    ] == ["09:00", "10:30"]


def test_unaligned_working_hours_reserve_overlapping_grid_slots():
    hours = {"0": [{"start": "09:15", "end": "12:00"}]}
    first = plan(
        "2026-01-05T08:30:00Z",
        45,
        working_hours=hours,
    )
    second = plan(
        "2026-01-05T09:00:00Z",
        30,
        working_hours=hours,
    )

    assert [slot.row_key for slot in first.slots] == ["0930", "1000"]
    assert {slot.row_key for slot in first.slots} & {
        slot.row_key for slot in second.slots
    } == {"1000"}
