"""Rolling LM Studio latency from real turns. No probe, no wake."""

from __future__ import annotations

from collections import deque
from typing import Final

WINDOW: Final = 50

_samples: deque[float] = deque(maxlen=WINDOW)


def record_turn_ms(ms: float) -> None:
    """Record one successful model call. Failed calls are not latency samples."""
    if ms < 0 or ms > 600_000:
        return
    _samples.append(float(ms))


def reset_for_tests() -> None:
    _samples.clear()


def percentile(values: list[float], pct: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    rank = (len(ordered) - 1) * pct
    low = int(rank)
    high = min(low + 1, len(ordered) - 1)
    weight = rank - low
    return ordered[low] * (1.0 - weight) + ordered[high] * weight


class LatencyWindow:
    """A process-wide window. Tests may replace the samples through ``reset_for_tests``."""

    def snapshot(self) -> tuple[int | None, int | None, int]:
        values = list(_samples)
        p50 = percentile(values, 0.50)
        p95 = percentile(values, 0.95)
        return (
            None if p50 is None else round(p50),
            None if p95 is None else round(p95),
            len(values),
        )
