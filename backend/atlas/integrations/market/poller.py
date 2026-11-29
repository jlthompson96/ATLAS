"""The Markets refresh loop: when to fetch, the credit budget, and what is published (R-MKT, PLAN.md §2.16).

- Schedule: one round at start (so the panel isn't empty on a weekend), then every 30 min while the market is
  open and one round after each close. Nothing else on weekends and holidays.
- Budget (code, never the model): one credit per symbol; at most ``per_minute`` credits a minute (the request set
  goes out in chunks a minute apart) and ``per_day`` a day (UTC day, as the provider counts). A round that would
  overrun the day's budget is not started.
- A round publishes only when every chunk came back; a failed round republishes the last good quotes with
  ``stale_since``. Decoys are dropped before publishing (D22).
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any, Final

from atlas.integrations.market.calendar import last_close_before, session_at
from atlas.integrations.market.requestset import MIN_DECOYS
from atlas.integrations.market.twelvedata import QuoteError, RawQuote, Watchlist, display_quotes, parse_quotes

log = logging.getLogger("atlas.market")

ROUND_EVERY_S: Final = 30 * 60
CHECK_EVERY_S: Final = 60.0
PER_MINUTE: Final = 8
PER_DAY: Final = 800
DELAYED_AFTER_MS: Final = 20 * 60 * 1000  # an "open" price older than this is labelled delayed

Publish = Callable[[dict[str, Any]], Awaitable[None]]
Fetch = Callable[[tuple[str, ...]], Awaitable[bytes]]
OnQuotes = Callable[[dict[str, RawQuote], int], Awaitable[None]]  # every quote of a good round (the portfolio)


def _now_ms() -> int:
    return time.time_ns() // 1_000_000


def _require_cover(watchlist: Watchlist) -> None:
    """D22 in code: never poll with the displayed symbols alone (a config mistake would otherwise go unnoticed)."""
    if len(set(watchlist.extra) - {e.symbol for e in watchlist.display}) < MIN_DECOYS:
        raise ValueError(f"the request set needs at least {MIN_DECOYS} decoys (requestset.load)")


class CreditBudget:
    def __init__(self, per_day: int = PER_DAY) -> None:
        self.per_day = per_day
        self._day: str | None = None
        self._used = 0

    def used(self, now_ms: int) -> int:
        self._roll(now_ms)
        return self._used

    def can_spend(self, credits: int, now_ms: int) -> bool:
        return self.used(now_ms) + credits <= self.per_day

    def spend(self, credits: int, now_ms: int) -> None:
        self._roll(now_ms)
        self._used += credits

    def _roll(self, now_ms: int) -> None:
        day = datetime.fromtimestamp(now_ms / 1000, UTC).strftime("%Y-%m-%d")
        if day != self._day:
            self._day, self._used = day, 0


class MarketPoller:
    def __init__(
        self,
        watchlist: Watchlist,
        fetch: Fetch,
        publish: Publish,
        *,
        clock: Callable[[], int] = _now_ms,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        per_minute: int = PER_MINUTE,
        per_day: int = PER_DAY,
        on_quotes: OnQuotes | None = None,
    ) -> None:
        _require_cover(watchlist)
        self._watchlist = watchlist
        self._on_quotes = on_quotes
        self._fetch = fetch
        self._publish = publish
        self._clock = clock
        self._sleep = sleep
        self._per_minute = per_minute
        self.budget = CreditBudget(per_day)
        self._last_round_ms: int | None = None
        self._last_good: tuple[list[dict[str, Any]], int] | None = None  # (quotes, updated_at)
        self._failing_since: int | None = None

    @property
    def watchlist(self) -> Watchlist:
        return self._watchlist

    def set_watchlist(self, watchlist: Watchlist) -> None:
        """Takes effect at the next round."""
        _require_cover(watchlist)
        self._watchlist = watchlist

    def due(self, now_ms: int) -> bool:
        if self._last_round_ms is None:
            return True
        moment = datetime.fromtimestamp(now_ms / 1000, UTC)
        if session_at(moment) == "open":
            return now_ms - self._last_round_ms >= ROUND_EVERY_S * 1000
        close = last_close_before(moment)
        return close is not None and self._last_round_ms < close.timestamp() * 1000

    async def round(self) -> bool:
        """Fetch the whole request set and publish. Returns whether it succeeded."""
        requested = self._watchlist.requested
        started = self._clock()
        if not self.budget.can_spend(len(requested), started):
            log.warning("market round skipped: the day's credit budget is spent")
            await self._publish_stale(started)
            return False
        self._last_round_ms = started
        raw: dict[str, RawQuote] = {}
        chunks = [requested[i : i + self._per_minute] for i in range(0, len(requested), self._per_minute)]
        try:
            for n, chunk in enumerate(chunks):
                if n:
                    await self._sleep(61.0)  # the per-minute limit is a rolling minute: stay clear of it
                self.budget.spend(len(chunk), self._clock())
                raw.update(parse_quotes(await self._fetch(chunk), chunk))
        except (QuoteError, OSError, TimeoutError) as exc:
            # Never log the URL (it lists the symbols), the response or the key: the kind of failure is enough.
            log.warning("market round failed: %s", type(exc).__name__)
            await self._publish_stale(started)
            return False
        now = self._clock()
        quotes = display_quotes(self._watchlist, raw, delayed_after_ms=self._delay_rule(now), now_ms=now)
        self._failing_since = None
        self._last_good = (quotes, now)
        await self._publish(self._payload(quotes, updated_at=now, now=now))
        if self._on_quotes is not None:
            try:
                await self._on_quotes(raw, now)
            except Exception as exc:  # the portfolio must never stop the market loop (review S2)
                log.error("portfolio update failed: %s", type(exc).__name__)
        return True

    async def run(self) -> None:
        while True:
            if self.due(self._clock()):
                await self.round()
            await self._sleep(CHECK_EVERY_S)

    def _delay_rule(self, now_ms: int) -> int | None:
        """Prices are labelled delayed only while the market is open; a closing price is just the close."""
        return DELAYED_AFTER_MS if session_at(datetime.fromtimestamp(now_ms / 1000, UTC)) == "open" else None

    async def _publish_stale(self, failed_at: int) -> None:
        if self._failing_since is None:
            self._failing_since = failed_at
        if self._last_good is not None:
            quotes, updated_at = self._last_good
            await self._publish(
                self._payload(quotes, updated_at=updated_at, now=failed_at, stale_since=self._failing_since)
            )

    def _payload(
        self, quotes: list[dict[str, Any]], *, updated_at: int, now: int, stale_since: int | None = None
    ) -> dict[str, Any]:
        session = session_at(datetime.fromtimestamp(now / 1000, UTC))
        data = {
            "session": session,
            "quotes": quotes,
            "credits": {"used_today": self.budget.used(now), "limit_today": self.budget.per_day},
        }
        payload: dict[str, Any] = {
            "panel_id": "markets",
            "sensitivity": "personal",
            "redacted": False,
            "updated_at": updated_at,
            "data": data,
        }
        if stale_since is not None:
            payload["stale_since"] = stale_since
        return payload
