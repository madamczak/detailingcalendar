from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from typing import Any, Iterable
from zoneinfo import ZoneInfo


UTC = timezone.utc
WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")


class SchedulingError(ValueError):
    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


@dataclass(frozen=True)
class Slot:
    partition_date: str
    row_key: str
    start_utc: datetime


@dataclass(frozen=True)
class BookingPlan:
    start_utc: datetime
    end_utc: datetime
    occupied_until_utc: datetime
    slots: tuple[Slot, ...]


def _day_hours(
    hours: dict[str, list[dict[str, str]]], day: date
) -> list[tuple[time, time]]:
    entries = hours.get(str(day.weekday()), hours.get(WEEKDAYS[day.weekday()], []))
    result: list[tuple[time, time]] = []
    for entry in entries:
        start = time.fromisoformat(entry["start"])
        end = time.fromisoformat(entry["end"])
        if start >= end:
            raise SchedulingError("invalid_working_hours")
        result.append((start, end))
    return sorted(result)


def _localize(value: datetime, zone: ZoneInfo) -> datetime:
    candidate = value.replace(tzinfo=zone, fold=0)
    # A configured wall time inside a DST gap is moved to the first valid minute.
    for _ in range(181):
        round_trip = candidate.astimezone(UTC).astimezone(zone)
        if round_trip.replace(tzinfo=None) == candidate.replace(tzinfo=None):
            return candidate
        candidate += timedelta(minutes=1)
    raise SchedulingError("invalid_local_time")


def _as_utc_windows(
    day: date,
    hours: dict[str, list[dict[str, str]]],
    zone: ZoneInfo,
    exceptions: Iterable[dict[str, Any]],
    bay_id: str | None,
) -> list[tuple[datetime, datetime]]:
    applicable = [
        item
        for item in exceptions
        if item.get("startDate", "") <= day.isoformat() <= item.get("endDate", "")
        and item.get("bayId") in (None, bay_id)
    ]
    if any(item.get("kind") == "closed" for item in applicable):
        return []
    custom_rules = [
        item for item in applicable if item.get("kind") == "custom_hours"
    ]
    custom_rules.sort(key=lambda item: item.get("bayId") is None)
    custom = custom_rules[0].get("customHours", {}) if custom_rules else None
    local_hours = _day_hours(custom if custom is not None else hours, day)
    result = []
    for start, end in local_hours:
        begin = _localize(datetime.combine(day, start), zone).astimezone(UTC)
        finish = _localize(datetime.combine(day, end), zone).astimezone(UTC)
        if begin < finish:
            result.append((begin, finish))
    return result


def _occupancy_slots(
    intervals: list[tuple[datetime, datetime]], zone: ZoneInfo, slot_minutes: int
) -> tuple[Slot, ...]:
    size = timedelta(minutes=slot_minutes)
    slots: dict[tuple[str, str], Slot] = {}
    for begin, finish in intervals:
        for start, local in _grid_starts(begin - size, finish, zone, slot_minutes):
            if start + size <= begin or start >= finish:
                continue
            # The suffix distinguishes the repeated wall-clock hour at a DST fall-back.
            row_key = local.strftime("%H%M") + ("b" if local.fold else "")
            slot = Slot(local.date().isoformat(), row_key, start)
            slots[(slot.partition_date, slot.row_key)] = slot
    return tuple(sorted(slots.values(), key=lambda item: item.start_utc))


def _grid_starts(
    begin: datetime, finish: datetime, zone: ZoneInfo, slot_minutes: int
) -> list[tuple[datetime, datetime]]:
    first_day = begin.astimezone(zone).date()
    last_day = (finish - timedelta(microseconds=1)).astimezone(zone).date()
    result: dict[datetime, datetime] = {}
    day = first_day
    while day <= last_day:
        for minute in range(0, 24 * 60, slot_minutes):
            wall_time = datetime.combine(
                day, time(hour=minute // 60, minute=minute % 60)
            )
            for fold in (0, 1):
                local = wall_time.replace(tzinfo=zone, fold=fold)
                round_trip = local.astimezone(UTC).astimezone(zone)
                if (
                    round_trip.replace(tzinfo=None) != wall_time
                    or round_trip.fold != fold
                ):
                    continue
                start = local.astimezone(UTC)
                if begin <= start < finish:
                    result[start] = local
        day += timedelta(days=1)
    return sorted(result.items())


def plan_booking(
    *,
    start_utc: datetime,
    duration_minutes: int,
    buffer_minutes: int,
    timezone_name: str,
    working_hours: dict[str, list[dict[str, str]]],
    slot_minutes: int,
    exceptions: Iterable[dict[str, Any]] = (),
    bay_id: str | None = None,
    max_days: int = 370,
) -> BookingPlan:
    if start_utc.tzinfo is None:
        raise SchedulingError("invalid_start_time")
    if duration_minutes <= 0 or buffer_minutes < 0 or slot_minutes <= 0:
        raise SchedulingError("invalid_duration")

    zone = ZoneInfo(timezone_name)
    start = start_utc.astimezone(UTC)
    start_local = start.astimezone(zone)
    minute_of_day = start_local.hour * 60 + start_local.minute
    if minute_of_day % slot_minutes or start_local.second or start_local.microsecond:
        raise SchedulingError("invalid_slot")

    exceptions = tuple(exceptions)
    windows: list[tuple[datetime, datetime]] = []
    for offset in range(max_days):
        day = start_local.date() + timedelta(days=offset)
        windows.extend(
            _as_utc_windows(day, working_hours, zone, exceptions, bay_id)
        )
    windows.sort()

    job_remaining = timedelta(minutes=duration_minutes)
    buffer_remaining = timedelta(minutes=buffer_minutes)
    cursor = start
    found_start = False
    job_end: datetime | None = None
    occupancy: list[tuple[datetime, datetime]] = []
    for begin, finish in windows:
        if finish <= cursor:
            continue
        segment_start = max(begin, cursor)
        if not found_start:
            if not (begin <= start < finish):
                continue
            segment_start = start
            found_start = True
        available = finish - segment_start
        if available <= timedelta(0):
            continue
        if job_remaining:
            used = min(available, job_remaining)
            occupancy.append((segment_start, segment_start + used))
            job_remaining -= used
            segment_start += used
            if not job_remaining:
                job_end = segment_start
        if buffer_remaining and segment_start < finish:
            used = min(finish - segment_start, buffer_remaining)
            occupancy.append((segment_start, segment_start + used))
            buffer_remaining -= used
            segment_start += used
        cursor = finish
        if not job_remaining and not buffer_remaining:
            break
    if not found_start:
        raise SchedulingError("outside_hours")
    if job_remaining or buffer_remaining or job_end is None:
        raise SchedulingError("outside_hours")

    slots = _occupancy_slots(occupancy, zone, slot_minutes)
    if not slots:
        raise SchedulingError("outside_hours")
    return BookingPlan(start, job_end, occupancy[-1][1], slots)


def available_starts(
    *,
    day: date,
    duration_minutes: int,
    buffer_minutes: int,
    timezone_name: str,
    working_hours: dict[str, list[dict[str, str]]],
    slot_minutes: int,
    exceptions: Iterable[dict[str, Any]] = (),
    bay_id: str | None = None,
    min_start_utc: datetime | None = None,
    max_start_utc: datetime | None = None,
    is_slot_free: Any = None,
) -> list[BookingPlan]:
    zone = ZoneInfo(timezone_name)
    exceptions = tuple(exceptions)
    starts: list[BookingPlan] = []
    for begin, finish in _as_utc_windows(day, working_hours, zone, exceptions, bay_id):
        for cursor, _ in _grid_starts(begin, finish, zone, slot_minutes):
            if min_start_utc and cursor < min_start_utc.astimezone(UTC):
                continue
            if max_start_utc and cursor > max_start_utc.astimezone(UTC):
                continue
            try:
                plan = plan_booking(
                    start_utc=cursor,
                    duration_minutes=duration_minutes,
                    buffer_minutes=buffer_minutes,
                    timezone_name=timezone_name,
                    working_hours=working_hours,
                    slot_minutes=slot_minutes,
                    exceptions=exceptions,
                    bay_id=bay_id,
                )
            except SchedulingError:
                plan = None
            if plan and (is_slot_free is None or is_slot_free(plan.slots)):
                starts.append(plan)
    return starts
