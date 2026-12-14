"""The weather refresh loop: every 30 minutes (48 calls a day, R-WX), last good result in RAM only.

When a fetch fails, the last good forecast is published again with ``stale_since`` (the time of the first
failure), so the HUD shows the data as stale instead of silently old (events.v1 ``stale_since``, FI-12). Until
the first success nothing is published. Failures retry sooner than the normal interval.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from typing import Any, Final

from atlas.integrations.panels.weather import Location, WeatherError, fetch_forecast, panel_update, parse_forecast
from atlas.service_runtime import log_crash

log = logging.getLogger("atlas.panels.weather")

REFRESH_S: Final = 30 * 60
RETRY_S: Final = 5 * 60

Publish = Callable[[dict[str, Any]], Awaitable[None]]
Fetch = Callable[[Location], Awaitable[bytes]]


def _now_ms() -> int:
    return time.time_ns() // 1_000_000


class WeatherPoller:
    def __init__(
        self,
        location: Location,
        publish: Publish,
        *,
        fetch: Fetch = fetch_forecast,
        clock: Callable[[], int] = _now_ms,
        refresh_s: float = REFRESH_S,
        retry_s: float = RETRY_S,
    ) -> None:
        self._location = location
        self._publish = publish
        self._fetch = fetch
        self._clock = clock
        self._refresh_s = refresh_s
        self._retry_s = retry_s
        self._last_good: tuple[dict[str, Any], int] | None = None  # (data, updated_at)
        self._failing_since: int | None = None

    async def refresh(self) -> bool:
        """One fetch and publish. Returns whether the fetch succeeded."""
        started = self._clock()
        try:
            data = parse_forecast(await self._fetch(self._location), self._location)
        except (WeatherError, OSError, TimeoutError) as exc:
            # Never log the response or the URL (it carries the coordinates): the kind of failure is enough.
            log.warning("weather fetch failed: %s", type(exc).__name__)
            if self._failing_since is None:
                self._failing_since = started
            if self._last_good is not None:
                data, updated_at = self._last_good
                await self._publish(panel_update(data, updated_at=updated_at, stale_since=self._failing_since))
            return False
        self._failing_since = None
        self._last_good = (data, started)
        await self._publish(panel_update(data, updated_at=started))
        return True

    async def run(self) -> None:
        """Loop forever. An unexpected error in one refresh is logged and retried like a failed fetch."""
        while True:
            try:
                ok = await self.refresh()
            except Exception as exc:
                log_crash(log, "weather refresh", exc)
                ok = False
            await asyncio.sleep(self._refresh_s if ok else self._retry_s)
