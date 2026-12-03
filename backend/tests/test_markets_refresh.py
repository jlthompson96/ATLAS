"""events.v1 1.9.0: markets.refresh — one quote round when credits allow."""

from __future__ import annotations

import asyncio
import shutil
import tempfile
from collections.abc import Iterator
from pathlib import Path

import pytest

from atlas.integrations.market.poller import MarketPoller
from atlas.integrations.market.portfolio.link import MarketClient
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


@pytest.fixture
def sock_dir() -> Iterator[Path]:
    """A short directory for Unix sockets: macOS caps the path at 104 bytes, and pytest's tmp_path is longer."""
    base = Path(tempfile.mkdtemp(prefix="atlas-mr-", dir="/tmp"))
    try:
        yield base
    finally:
        shutil.rmtree(base, ignore_errors=True)


def test_socket_timeout_while_a_round_runs_is_not_unavailable(sock_dir: Path) -> None:
    """Owner 2026-12-02: the 120 s wait must not report NOT_AVAILABLE for a round still running."""

    async def go() -> None:
        path = sock_dir / "market.sock"
        started = asyncio.Event()
        release = asyncio.Event()

        async def hold(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            await reader.readline()
            started.set()
            await release.wait()
            writer.write(b'{"ok":false,"code":"NOT_AVAILABLE"}\n')
            await writer.drain()
            writer.close()

        server = await asyncio.start_unix_server(hold, path=path)
        try:
            code, _message = await MarketClient(path).markets_refresh(timeout_s=0.2)
            assert started.is_set()
            assert code is None
        finally:
            release.set()
            server.close()
            await server.wait_closed()

    asyncio.run(go())


def test_socket_reports_a_refusal_and_an_unreachable_service(sock_dir: Path) -> None:
    async def go() -> None:
        missing, _message = await MarketClient(sock_dir / "absent.sock").markets_refresh(timeout_s=0.05)
        assert missing == "NOT_AVAILABLE"

        path = sock_dir / "market.sock"

        async def refuse(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            await reader.readline()
            writer.write(b'{"ok":false,"code":"NOT_AVAILABLE","message":"Market data isn\'t running"}\n')
            await writer.drain()
            writer.close()

        server = await asyncio.start_unix_server(refuse, path=path)
        try:
            code, message = await MarketClient(path).markets_refresh(timeout_s=0.5)
            assert code == "NOT_AVAILABLE"
            assert message == "Market data isn't running"
        finally:
            server.close()
            await server.wait_closed()

    asyncio.run(go())
