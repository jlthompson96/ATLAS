"""``PORTFOLIO_LOCKED``: warn before a trading day's close while the portfolio is locked (services.md 1.16.0).

The value history records a close only while the portfolio is unlocked, and every restart of atlas-market locks it.
From 30 minutes before that day's regular close (early closes included) until the close, a locked portfolio raises
one ``warn`` alert per trading day through ``alert.publish`` on ``core.sock``. The message is fixed: no figures,
holdings or symbols. The HUD hides it while the Portfolio panel is unlocked. Nothing is raised after the close:
whether that close was recorded lives in the encrypted history, which a locked process cannot read.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Any, Final

from atlas.integrations.market.calendar import EASTERN, trading_day
from atlas.service_runtime import log_crash

log = logging.getLogger("atlas.market")

WARN_BEFORE: Final = timedelta(minutes=30)
CHECK_EVERY_S: Final = 60.0
CODE: Final = "PORTFOLIO_LOCKED"
MESSAGE: Final = "Portfolio is locked: unlock it to record today's close."

Json = dict[str, Any]
PublishAlert = Callable[[Json], Awaitable[None]]


def _now_ms() -> int:
    return time.time_ns() // 1_000_000


def lock_alert(moment: datetime) -> Json | None:
    """The alert due at ``moment`` if the portfolio is locked then, or None outside the pre-close window."""
    local = moment.astimezone(EASTERN)
    close = trading_day(local.date()).close_at
    if close is None or not close - WARN_BEFORE <= local < close:
        return None
    return {
        "alert_id": f"portfolio-locked-{local.date().isoformat()}",
        "level": "warn",
        "code": CODE,
        "message": MESSAGE,
    }


class LockedCloseWarner:
    """Checks once a minute; raises the day's alert at most once per process (a failed publish is retried)."""

    def __init__(
        self,
        is_unlocked: Callable[[], bool],
        has_portfolio: Callable[[], bool],
        publish_alert: PublishAlert,
        *,
        clock: Callable[[], int] = _now_ms,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._is_unlocked = is_unlocked
        self._has_portfolio = has_portfolio
        self._publish_alert = publish_alert
        self._clock = clock
        self._sleep = sleep
        self._sent: str | None = None  # the alert_id raised last; one trading day at a time

    async def check(self) -> bool:
        """Raise the alert if it is due now. Returns whether it was raised."""
        if self._is_unlocked() or not self._has_portfolio():
            return False
        alert = lock_alert(datetime.fromtimestamp(self._clock() / 1000, UTC))
        if alert is None or alert["alert_id"] == self._sent:
            return False
        await self._publish_alert(alert)
        self._sent = alert["alert_id"]
        log.info("portfolio locked before the close: alert raised")
        return True

    async def run(self) -> None:
        while True:
            try:
                await self.check()
            except Exception as exc:  # core.sock down, for one: try again next minute
                log_crash(log, "portfolio lock alert", exc)
            await self._sleep(CHECK_EVERY_S)
