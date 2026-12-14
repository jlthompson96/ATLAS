"""The Markets refresh loop: when to fetch, the credit budget, and what is published (R-MKT, PLAN.md §2.16).

- Schedule: one round at start (so the panel isn't empty on a weekend), then every 30 min while the market is
  open and one round after each close. Nothing else on weekends and holidays.
- Budget (code, never the model): one credit per symbol; at most ``per_minute`` credits a minute (the request set
  goes out in chunks a minute apart) and ``per_day`` a day (UTC day, as the provider counts). A round that would
  overrun the day's budget is not started.
- A round publishes only when every chunk came back; a failed round republishes the last good quotes with
  ``stale_since``. Decoys are dropped before publishing (D22).
- **Restarts don't refetch** (``cache``): after every round the last good quotes, the day's credit count and the
  time of the last provider call are saved (0600, atomic). At start they are loaded back: the panel and the
  portfolio get those quotes at once, the credit budget knows what today already cost, and the first round waits
  until it is due, as if the process had never stopped. A cache counts only if it covers every requested symbol
  (a new holding still triggers a round) and isn't from the future; anything unreadable or out of range is ignored.
  It holds the same unlabelled symbols as ``market.json`` plus public prices, never quantities. On the Pi it
  belongs on tmpfs (a preserved ``RuntimeDirectory=``) so it costs no card writes; decide when atlas-market is
  wired as a service.
- A round never starts within a minute of the last provider call (that minute's credits may be spent, so the
  provider would refuse it: a quick restart did, 2026-11-30).
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import tempfile
import time
import traceback
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Final

from atlas.integrations.market.calendar import last_close_before, session_at
from atlas.integrations.market.requestset import MIN_DECOYS
from atlas.integrations.market.twelvedata import (
    SYMBOL_RE,
    QuoteError,
    RawQuote,
    Watchlist,
    _decimal,
    _pct,
    display_quotes,
    parse_quotes,
)

log = logging.getLogger("atlas.market")


def _log_crash(what: str, exc: BaseException) -> None:
    """Log an unexpected error by type and innermost source line only.

    Never the message: an exception from the fetch or the portfolio can carry the URL (which lists the symbols),
    the response or figures.
    """
    frames = traceback.extract_tb(exc.__traceback__)
    where = f"{Path(frames[-1].filename).name}:{frames[-1].lineno}" if frames else "unknown"
    log.error("%s crashed: %s at %s; the loop goes on", what, type(exc).__name__, where)


ROUND_EVERY_S: Final = 30 * 60
CHECK_EVERY_S: Final = 60.0
PER_MINUTE: Final = 8
PER_DAY: Final = 800
DELAYED_AFTER_MS: Final = 20 * 60 * 1000  # an "open" price older than this is labelled delayed
MINUTE_MS: Final = 61_000  # the provider's per-minute limit is a rolling minute: stay clear of it
CACHE_VERSION: Final = 1
MAX_CACHE_BYTES: Final = 512 * 1024
MAX_CACHED: Final = 500
_DAY_RE: Final = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")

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

    def restore(self, day: str, used: int, now_ms: int) -> None:
        """What an earlier process spent today (from the cache); another day's count is ignored."""
        self._roll(now_ms)
        if day == self._day:
            self._used = max(self._used, used)

    def snapshot(self, now_ms: int) -> dict[str, Any]:
        self._roll(now_ms)
        return {"day": self._day, "used": self._used}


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
        cache: Path | None = None,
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
        self._cache = cache
        self._raw: dict[str, RawQuote] = {}  # every quote of the last good round (what the cache keeps)
        self._last_call_ms: int | None = None
        self._restored = False
        self._good_started: int | None = None  # when the last good round started (what decides the next one)
        if cache is not None:
            self._load_cache(cache)
        self._failing_since: int | None = None
        self._round_lock = asyncio.Lock()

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

    async def refresh_now(self) -> str | None:
        """HUD ``markets.refresh``: one round now if credits and the per-minute gap allow.

        Returns None on success, else a ``request.result`` code: ``RATE_LIMITED`` (day budget or
        provider minute), ``BUSY`` (a round already running), ``NOT_AVAILABLE`` (fetch failed).
        """
        now = self._clock()
        n = len(self._watchlist.requested)
        if not self.budget.can_spend(n, now):
            return "RATE_LIMITED"
        if self._last_call_ms is not None and now < self._last_call_ms + MINUTE_MS:
            return "RATE_LIMITED"
        if self._round_lock.locked():
            return "BUSY"
        async with self._round_lock:
            now = self._clock()
            if not self.budget.can_spend(n, now):
                return "RATE_LIMITED"
            if self._last_call_ms is not None and now < self._last_call_ms + MINUTE_MS:
                return "RATE_LIMITED"
            return None if await self._round_unlocked() else "NOT_AVAILABLE"

    async def round(self) -> bool:
        """Fetch the whole request set and publish. Returns whether it succeeded."""
        async with self._round_lock:
            return await self._round_unlocked()

    async def _round_unlocked(self) -> bool:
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
            for chunk in chunks:
                if self._last_call_ms is not None:
                    wait_ms = self._last_call_ms + MINUTE_MS - self._clock()
                    if wait_ms > 0:
                        await self._sleep(wait_ms / 1000)
                self._last_call_ms = self._clock()
                self.budget.spend(len(chunk), self._last_call_ms)
                raw.update(parse_quotes(await self._fetch(chunk), chunk))
        except (QuoteError, OSError, TimeoutError) as exc:
            # Never log the URL (it lists the symbols), the response or the key: the kind of failure is enough.
            log.warning("market round failed: %s", type(exc).__name__)
            await self._save_cache()
            await self._publish_stale(started)
            return False
        now = self._clock()
        quotes = display_quotes(self._watchlist, raw, delayed_after_ms=self._delay_rule(now), now_ms=now)
        self._failing_since = None
        self._last_good = (quotes, now)
        self._raw, self._good_started = raw, started
        await self._save_cache(now)
        await self._publish(self._payload(quotes, updated_at=now, now=now))
        if self._on_quotes is not None:
            try:
                await self._on_quotes(raw, now)
            except Exception as exc:  # the portfolio must never stop the market loop (review S2)
                log.error("portfolio update failed: %s", type(exc).__name__)
        return True

    async def run(self) -> None:
        """Loop forever. An unexpected error in one round is logged and the loop goes on.

        The task running this is never awaited until shutdown, so an exception escaping here would end it without a
        word: the panel would stop updating and no close would be recorded while the process looked healthy.
        """
        if self._restored:
            try:
                await self._publish_restored()
            except Exception as exc:
                _log_crash("market cache publish", exc)
        while True:
            try:
                if self.due(self._clock()):
                    await self.round()
            except Exception as exc:
                _log_crash("market round", exc)
            await self._sleep(CHECK_EVERY_S)

    # --- the restart cache ---------------------------------------------------------------------------------------

    def _load_cache(self, path: Path) -> None:
        now = self._clock()
        try:
            if path.stat().st_size > MAX_CACHE_BYTES:
                raise ValueError("too large")
            doc = json.loads(path.read_bytes())
            if not isinstance(doc, dict) or doc.get("v") != CACHE_VERSION:
                raise ValueError("not a market cache")
            credits, last_call = doc["credits"], doc.get("last_call_ms")
            if not isinstance(credits, dict) or not _DAY_RE.fullmatch(str(credits.get("day"))):
                raise ValueError("credits")
            used = credits.get("used")
            if not isinstance(used, int) or isinstance(used, bool) or not 0 <= used <= 10 * self.budget.per_day:
                raise ValueError("credits")
            if last_call is not None and (not isinstance(last_call, int) or not 0 < last_call <= now):
                raise ValueError("last call")
            self.budget.restore(str(credits["day"]), used, now)
            self._last_call_ms = last_call
            fetched, started, quotes = doc.get("fetched_at"), doc.get("started_at"), doc.get("quotes")
            if fetched is None:
                return
            if not isinstance(fetched, int) or not 0 < fetched <= now or not isinstance(quotes, dict):
                raise ValueError("quotes")
            if not isinstance(started, int) or not 0 < started <= fetched:
                raise ValueError("started_at")
            if len(quotes) > MAX_CACHED:
                raise ValueError("quotes")
            raw = {sym: _cached_quote(sym, q) for sym, q in quotes.items()}
        except FileNotFoundError:
            return
        except (OSError, ValueError, KeyError, TypeError, QuoteError) as exc:  # never the content
            log.warning("market cache ignored: %s", type(exc).__name__)
            return
        quotes_shown = display_quotes(self._watchlist, raw, delayed_after_ms=self._delay_rule(now), now_ms=now)
        self._raw, self._good_started, self._last_good, self._restored = raw, started, (quotes_shown, fetched), True
        if not set(self._watchlist.requested) <= set(raw):
            # Keep what we have so unlock still shows day-change; leave _last_round_ms unset so a round runs.
            log.info(
                "market cache covers %d/%d symbols: restoring quotes; a round runs for the rest",
                len(raw),
                len(self._watchlist.requested),
            )
            return
        self._last_round_ms = started
        log.info("market cache: quotes from %d s ago; next round when due", (now - fetched) // 1000)

    async def _publish_restored(self) -> None:
        if self._last_good is None:
            return
        quotes, fetched = self._last_good
        await self._publish(self._payload(quotes, updated_at=fetched, now=self._clock()))
        if self._on_quotes is not None:
            try:
                await self._on_quotes(dict(self._raw), fetched)
            except Exception as exc:
                log.error("portfolio update failed: %s", type(exc).__name__)

    async def _save_cache(self, fetched_at: int | None = None) -> None:
        if self._cache is None:
            return
        now = self._clock()
        doc: dict[str, Any] = {
            "v": CACHE_VERSION,
            "credits": self.budget.snapshot(now),
            "last_call_ms": self._last_call_ms,
        }
        if self._raw and self._last_good is not None and self._good_started is not None:
            doc["fetched_at"] = fetched_at if fetched_at is not None else self._last_good[1]
            doc["started_at"] = self._good_started
            doc["quotes"] = {sym: _quote_json(q) for sym, q in self._raw.items()}
        try:
            await asyncio.to_thread(_atomic_write, self._cache, json.dumps(doc, separators=(",", ":")).encode())
        except OSError as exc:  # the cache is a convenience: the next restart just fetches
            log.warning("market cache not saved: %s", type(exc).__name__)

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


def _quote_json(q: RawQuote) -> dict[str, Any]:
    out: dict[str, Any] = {"price": str(q.price), "change_pct": repr(q.change_pct), "as_of_ms": q.as_of_ms}
    if q.previous_close is not None:
        out["previous_close"] = str(q.previous_close)
    return out


def _cached_quote(symbol: Any, q: Any) -> RawQuote:
    """One cached quote, checked like a provider quote (``twelvedata`` bounds); ValueError/QuoteError otherwise."""
    if not isinstance(symbol, str) or not SYMBOL_RE.fullmatch(symbol) or not isinstance(q, dict):
        raise ValueError("symbol")
    as_of = q.get("as_of_ms")
    if not isinstance(as_of, int) or isinstance(as_of, bool) or as_of <= 0:
        raise ValueError("as_of_ms")
    prev = q.get("previous_close")
    return RawQuote(
        _decimal(q.get("price"), "price"),
        _pct(q.get("change_pct"), "change_pct"),
        as_of,
        None if prev is None else _decimal(prev, "previous_close"),
    )


def _atomic_write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix="." + path.name + ".")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        Path(tmp).chmod(0o600)
        Path(tmp).replace(path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
