"""events.v1 1.9.0: markets.refresh — one quote round when credits allow."""

from __future__ import annotations

import asyncio

from atlas.integrations.market.poller import MarketPoller
from atlas.integrations.market.twelvedata import Watchlist
from tests.test_market import EXTRA, Clock, Provider, et


def test_refresh_now_spends_credits_then_rate_limits() -> None:
    provider = Provider()
    clock = Clock(et(2026, 11, 30, 10))
    published: list[dict] = []

    async def publish(payload: dict) -> None:
        published.append(payload)

    poller = MarketPoller(
        Watchlist.with_indices(["AMD"], EXTRA),
        provider,
        publish,
        clock=clock,
        sleep=clock.sleep,
        per_minute=50,
    )
    assert asyncio.run(poller.refresh_now()) is None
    assert provider.calls and published
    used = published[-1]["data"]["credits"]["used_today"]
    assert used == len(Watchlist.with_indices(["AMD"], EXTRA).requested)
    # Still inside the provider's minute: refuse without another fetch.
    calls = len(provider.calls)
    assert asyncio.run(poller.refresh_now()) == "RATE_LIMITED"
    assert len(provider.calls) == calls


def test_refresh_now_refuses_when_day_budget_spent() -> None:
    provider = Provider()
    clock = Clock(et(2026, 11, 30, 10))

    async def publish(_payload: dict) -> None:
        return None

    poller = MarketPoller(
        Watchlist.with_indices(["AMD"], EXTRA),
        provider,
        publish,
        clock=clock,
        sleep=clock.sleep,
        per_day=1,  # request set is much larger
    )
    assert asyncio.run(poller.refresh_now()) == "RATE_LIMITED"
    assert provider.calls == []
