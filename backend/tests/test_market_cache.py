"""The Markets restart cache: a restart reuses the last round, keeps the day's credit count and the per-minute gap,
and never trusts a cache it can't fully check. Everything here is fake (CLAUDE.md)."""

from __future__ import annotations

import asyncio
import json
import logging
import stat
from pathlib import Path
from typing import Any

import pytest

from atlas.integrations.market.poller import CHECK_EVERY_S, MarketPoller
from atlas.integrations.market.twelvedata import RawQuote, Watchlist
from tests.test_market import EXTRA, Clock, Provider, et, validate_event

Json = dict[str, Any]


class Stop(Exception):
    pass


def make(clock: Clock, provider: Provider, cache: Path) -> tuple[MarketPoller, list[Json], list[int]]:
    published: list[Json] = []
    portfolio_rounds: list[int] = []

    async def publish(payload: Json) -> None:
        published.append(payload)

    async def on_quotes(raw: dict[str, RawQuote], now_ms: int) -> None:
        portfolio_rounds.append(now_ms)

    async def sleep(seconds: float) -> None:
        if seconds == CHECK_EVERY_S:  # run() finished its first pass
            raise Stop
        await clock.sleep(seconds)

    poller = MarketPoller(
        Watchlist.with_indices(["AMD"], EXTRA),
        provider,
        publish,
        clock=clock,
        sleep=sleep,
        on_quotes=on_quotes,
        cache=cache,
    )
    return poller, published, portfolio_rounds


def first_pass(poller: MarketPoller) -> None:
    with pytest.raises(Stop):
        asyncio.run(poller.run())


def test_a_restart_within_the_half_hour_spends_nothing(tmp_path: Path) -> None:
    cache, provider = tmp_path / "market-cache.json", Provider()
    clock = Clock(et(2026, 11, 30, 10))
    first, published, _ = make(clock, provider, cache)
    first_pass(first)
    calls, used = len(provider.calls), published[-1]["data"]["credits"]["used_today"]
    assert calls >= 3 and stat.S_IMODE(cache.stat().st_mode) == 0o600

    clock.now += 10 * 60_000  # restarted 10 minutes later
    second, published2, portfolio = make(clock, provider, cache)
    first_pass(second)
    assert len(provider.calls) == calls  # no new round
    (restored,) = published2
    validate_event("panel.update", restored)
    assert restored["data"]["quotes"] == published[-1]["data"]["quotes"]
    assert restored["updated_at"] == published[-1]["updated_at"]
    assert restored["data"]["credits"]["used_today"] == used  # the day's count survived
    assert portfolio == [published[-1]["updated_at"]]  # the portfolio got the quotes too

    clock.now += 21 * 60_000  # 31 minutes after the round: due again
    third, _, _ = make(clock, provider, cache)
    first_pass(third)
    assert len(provider.calls) == 2 * calls


def test_a_new_symbol_or_a_close_since_the_round_means_a_round_now(tmp_path: Path) -> None:
    cache, provider = tmp_path / "market-cache.json", Provider()
    clock = Clock(et(2026, 11, 30, 15, 40))
    first, _, _ = make(clock, provider, cache)
    first_pass(first)
    calls = len(provider.calls)
    doc = json.loads(cache.read_text())
    doc["quotes"].pop("AMD")  # as if AMD were a holding added since
    cache.write_text(json.dumps(doc))
    clock.now += 5 * 60_000
    second, published2, portfolio2 = make(clock, provider, cache)
    first_pass(second)
    assert len(provider.calls) == 2 * calls
    # Partial cache still restores quotes for the Markets panel / portfolio before the new round.
    assert published2[0]["data"]["quotes"] and portfolio2

    clock.now += 20 * 60_000  # about 16:10: the close came after the last round started
    third, _, _ = make(clock, provider, cache)
    first_pass(third)
    assert len(provider.calls) == 3 * calls


def test_the_first_call_after_a_quick_restart_waits_out_the_minute(tmp_path: Path) -> None:
    cache, provider = tmp_path / "market-cache.json", Provider()
    clock = Clock(et(2026, 11, 30, 10))
    doc = {"v": 1, "credits": {"day": "2026-11-30", "used": 40}, "last_call_ms": clock.now - 20_000}
    cache.write_text(json.dumps(doc))
    poller, published, _ = make(clock, provider, cache)
    start = clock.now
    first_pass(poller)
    assert provider.calls and clock.now - start >= 41_000  # waited until 61 s after the earlier call
    assert published[-1]["data"]["credits"]["used_today"] == 40 + len(poller.watchlist.requested)


@pytest.mark.parametrize(
    "content",
    [
        b"not json",
        b"[]",
        b'{"v": 2}',
        b'{"v": 1, "credits": {"day": "yesterday", "used": 1}}',
        b'{"v": 1, "credits": {"day": "2026-11-30", "used": -1}}',
        b'{"v": 1, "credits": {"day": "2026-11-30", "used": 1}, "fetched_at": 99999999999999, "quotes": {}}',
        b'{"v": 1, "credits": {"day": "2026-11-30", "used": 1}, "fetched_at": 1, "quotes": {"bad sym": {}}}',
        b'{"v": 1, "credits": {"day": "2026-11-30", "used": 1}, "fetched_at": 1,'
        b' "quotes": {"SPY": {"price": "NaN", "change_pct": "1", "as_of_ms": 1}}}',
        b" " * (600 * 1024),
    ],
)
def test_a_bad_cache_is_ignored_and_never_logged(
    tmp_path: Path, content: bytes, caplog: pytest.LogCaptureFixture
) -> None:
    cache, provider = tmp_path / "market-cache.json", Provider()
    cache.write_bytes(content)
    clock = Clock(et(2026, 11, 30, 10))
    poller, published, _ = make(clock, provider, cache)
    with caplog.at_level(logging.DEBUG):
        first_pass(poller)
    assert provider.calls  # a normal round instead
    assert "bad sym" not in caplog.text and "NaN" not in caplog.text
    validate_event("panel.update", published[-1])


def test_yesterdays_credits_dont_count_today(tmp_path: Path) -> None:
    cache, provider = tmp_path / "market-cache.json", Provider()
    cache.write_text(json.dumps({"v": 1, "credits": {"day": "2026-11-29", "used": 790}}))
    clock = Clock(et(2026, 11, 30, 10))
    poller, published, _ = make(clock, provider, cache)
    first_pass(poller)
    assert published[-1]["data"]["credits"]["used_today"] == len(poller.watchlist.requested)


def test_without_a_cache_nothing_is_written(tmp_path: Path) -> None:
    clock, provider = Clock(et(2026, 11, 30, 10)), Provider()

    async def publish(payload: Json) -> None:
        pass

    poller = MarketPoller(Watchlist.with_indices(["AMD"], EXTRA), provider, publish, clock=clock, sleep=clock.sleep)
    assert asyncio.run(poller.round())
    assert list(tmp_path.iterdir()) == []


def test_a_round_that_straddles_the_close_still_gets_the_closing_round_after_a_restart(tmp_path: Path) -> None:
    cache, provider = tmp_path / "market-cache.json", Provider()
    clock = Clock(et(2026, 11, 30, 15, 59))  # its chunks run past 16:00
    first, _, _ = make(clock, provider, cache)
    first_pass(first)
    calls = len(provider.calls)
    assert json.loads(cache.read_text())["fetched_at"] > et(2026, 11, 30, 16).timestamp() * 1000
    clock.now += 5 * 60_000
    second, _, _ = make(clock, provider, cache)
    first_pass(second)
    assert len(provider.calls) == 2 * calls  # quotes from before the close: the after-close round still runs
