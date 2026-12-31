"""Next-run arithmetic for user jobs, in the machine's local time zone."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Final, Literal

Recurrence = Literal["once", "daily", "weekdays", "weekly"]
RECURRENCES: Final = frozenset({"once", "daily", "weekdays", "weekly"})

WEEKDAYS: Final = {
    "monday": 0,
    "tuesday": 1,
    "wednesday": 2,
    "thursday": 3,
    "friday": 4,
    "saturday": 5,
    "sunday": 6,
}

DEFAULT_HOUR: Final = 9
DEFAULT_MINUTE: Final = 0
GRACE_MS: Final = 12 * 60 * 60 * 1000  # missed one-shots still run inside this window
MIN_INTERVAL_MS: Final = 15 * 60 * 1000


def local_now(now: datetime | None = None) -> datetime:
    stamp = now if now is not None else datetime.now().astimezone()
    if stamp.tzinfo is None:
        return stamp.astimezone()
    return stamp


def at_local(day: datetime, hour: int, minute: int) -> datetime:
    return day.replace(hour=hour, minute=minute, second=0, microsecond=0)


def next_run_at(
    now: datetime,
    *,
    recurrence: Recurrence,
    hour: int,
    minute: int,
    weekday: int | None = None,
    after_run: bool = False,
) -> datetime:
    """The next local instant this job should fire.

    ``after_run`` skips today's slot even if it is still ahead, so a finished run cannot fire twice.
    """
    now = local_now(now)
    slot = at_local(now, hour, minute)
    if recurrence == "once":
        if weekday is None:
            if after_run or slot <= now:
                slot += timedelta(days=1)
            return slot
        return _next_weekday(now, weekday, hour, minute, after_run=after_run, inclusive_today=not after_run)
    if recurrence == "daily":
        if after_run or slot <= now:
            slot += timedelta(days=1)
        return slot
    if recurrence == "weekdays":
        if not after_run and slot > now and now.weekday() < 5:
            return slot
        return _next_weekday_set(now, hour, minute, {0, 1, 2, 3, 4})
    if weekday is None:
        raise ValueError("weekly jobs need a weekday")
    return _next_weekday(now, weekday, hour, minute, after_run=after_run, inclusive_today=not after_run)


def skip_missed_recurring(
    now: datetime,
    due: datetime,
    *,
    recurrence: Recurrence,
    hour: int,
    minute: int,
    weekday: int | None,
) -> datetime:
    """If a recurring slot was missed, jump to the next future occurrence. One-shots are unchanged."""
    if recurrence == "once" or due > now:
        return due
    return next_run_at(now, recurrence=recurrence, hour=hour, minute=minute, weekday=weekday, after_run=False)


def _next_weekday(
    now: datetime, weekday: int, hour: int, minute: int, *, after_run: bool, inclusive_today: bool
) -> datetime:
    slot = at_local(now, hour, minute)
    days = (weekday - now.weekday()) % 7
    if days == 0 and (after_run or not inclusive_today or slot <= now):
        days = 7
    return at_local(now + timedelta(days=days), hour, minute)


def _next_weekday_set(after: datetime, hour: int, minute: int, days: set[int]) -> datetime:
    cursor = after
    for _ in range(8):
        cursor = cursor + timedelta(days=1)
        slot = at_local(cursor, hour, minute)
        if slot.weekday() in days and slot > after:
            return slot
    raise RuntimeError("no weekday slot in the next week")


def describe_repeat(recurrence: Recurrence, weekday: int | None) -> str | None:
    """Say "every day", "every weekday" or "every Friday"; ``None`` for a one-off."""
    if recurrence == "daily":
        return "every day"
    if recurrence == "weekdays":
        return "every weekday"
    if recurrence == "weekly" and weekday is not None:
        return "every " + next(name for name, day in WEEKDAYS.items() if day == weekday).capitalize()
    return None


def to_ms(stamp: datetime) -> int:
    return int(stamp.timestamp() * 1000)
