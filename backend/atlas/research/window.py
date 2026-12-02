"""Off-hours research window helpers (PLAN.md §5.5; default 01:00-06:00 local)."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Final

# Inclusive start hour, exclusive end hour (same convention as PowerConfig.research_window).
DEFAULT_RESEARCH_WINDOW: Final[tuple[int, int]] = (1, 6)


def in_research_window(now: datetime, window: tuple[int, int] = DEFAULT_RESEARCH_WINDOW) -> bool:
    start, end = window
    hour = now.hour
    return start <= hour < end if start <= end else hour >= start or hour < end


def next_window_open(now: datetime, window: tuple[int, int] = DEFAULT_RESEARCH_WINDOW) -> datetime:
    """Next local datetime at ``window[0]:00:00`` strictly after ``now`` if already inside/past today's open."""
    start, _end = window
    candidate = now.replace(hour=start, minute=0, second=0, microsecond=0)
    if candidate <= now:
        candidate += timedelta(days=1)
    return candidate


def seconds_until(target: datetime, now: datetime) -> float:
    return max(0.0, (target - now).total_seconds())
