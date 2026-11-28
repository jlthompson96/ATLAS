"""US equity sessions (NYSE/Nasdaq regular hours, Eastern time) for the Markets panel and the polling schedule.

A static holiday and early-close table, updated yearly (PLAN.md §2.16). Outside the table's years weekdays count
as trading days and ``covered()`` is False, so the caller can say the table needs updating.

Sessions: pre-market 04:00-09:30, open 09:30-16:00 (13:00 on early-close days), after hours until 20:00 (17:00 on
early-close days), otherwise closed; weekends closed; full holidays "holiday".
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from typing import Final, Literal
from zoneinfo import ZoneInfo

EASTERN: Final = ZoneInfo("America/New_York")
Session = Literal["pre", "open", "after", "closed", "holiday"]

# NYSE holiday and early-close calendars. Verify against nyse.com each December.
HOLIDAYS: Final[frozenset[date]] = frozenset(
    {
        # 2026
        date(2026, 1, 1),
        date(2026, 1, 19),
        date(2026, 2, 16),
        date(2026, 4, 3),
        date(2026, 5, 25),
        date(2026, 6, 19),
        date(2026, 7, 3),
        date(2026, 9, 7),
        date(2026, 11, 26),
        date(2026, 12, 25),
        # 2027
        date(2027, 1, 1),
        date(2027, 1, 18),
        date(2027, 2, 15),
        date(2027, 3, 26),
        date(2027, 5, 31),
        date(2027, 6, 18),
        date(2027, 7, 5),
        date(2027, 9, 6),
        date(2027, 11, 25),
        date(2027, 12, 24),
    }
)
EARLY_CLOSES: Final[frozenset[date]] = frozenset({date(2026, 11, 27), date(2026, 12, 24), date(2027, 11, 26)})
COVERED_YEARS: Final = frozenset({2026, 2027})

PRE_OPEN: Final = time(4, 0)
OPEN: Final = time(9, 30)
CLOSE: Final = time(16, 0)
EARLY_CLOSE: Final = time(13, 0)
AFTER_HOURS: Final = timedelta(hours=4)


@dataclass(frozen=True)
class Day:
    trading: bool
    holiday: bool
    open_at: datetime | None = None
    close_at: datetime | None = None


def covered(day: date) -> bool:
    return day.year in COVERED_YEARS


def trading_day(day: date) -> Day:
    if day.weekday() >= 5:
        return Day(trading=False, holiday=False)
    if day in HOLIDAYS:
        return Day(trading=False, holiday=True)
    close = EARLY_CLOSE if day in EARLY_CLOSES else CLOSE
    return Day(
        trading=True,
        holiday=False,
        open_at=datetime.combine(day, OPEN, EASTERN),
        close_at=datetime.combine(day, close, EASTERN),
    )


def session_at(moment: datetime) -> Session:
    """The session at ``moment`` (any timezone-aware datetime)."""
    local = moment.astimezone(EASTERN)
    day = trading_day(local.date())
    if day.holiday:
        return "holiday"
    if not day.trading or day.open_at is None or day.close_at is None:
        return "closed"
    if datetime.combine(local.date(), PRE_OPEN, EASTERN) <= local < day.open_at:
        return "pre"
    if day.open_at <= local < day.close_at:
        return "open"
    if day.close_at <= local < day.close_at + AFTER_HOURS:
        return "after"
    return "closed"


def last_close_before(moment: datetime) -> datetime | None:
    """The most recent regular close at or before ``moment`` (within two weeks), for the after-close fetch."""
    local = moment.astimezone(EASTERN)
    for back in range(15):
        day = trading_day(local.date() - timedelta(days=back))
        if day.close_at is not None and day.close_at <= local:
            return day.close_at
    return None
