"""``python -m atlas.integrations.market``: Pi market quotes + encrypted portfolio service.

Runs ``PortfolioService``, ``MarketServer`` (``/run/atlas/market.sock``), and ``MarketPoller`` (Twelve Data via
``atlas-egress`` port 3135). Quote cache lives in ``$RUNTIME_DIRECTORY`` (tmpfs) to avoid microSD writes.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import logging
import os
import signal
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Final

from atlas.integrations.market import requestset
from atlas.integrations.market.poller import MarketPoller
from atlas.integrations.market.portfolio.__main__ import vault_path
from atlas.integrations.market.portfolio.service import MarketServer, PortfolioService
from atlas.integrations.market.portfolio.vault import Vault
from atlas.integrations.market.twelvedata import Watchlist, fetch_quotes
from atlas.service_runtime import (
    DEFAULT_CONFIG_DIR,
    DEFAULT_CORE_SOCKET,
    CoreBridge,
    ServiceError,
    credentials_dir,
    read_secret_text,
    systemd_socket,
)
from atlas.uipeer import KernelPeer

log = logging.getLogger("atlas.market")

DEFAULT_STATE_DIR: Final = Path("/var/lib/atlas/market")
DEFAULT_MARKET_SOCKET: Final = Path("/run/atlas/market.sock")
DEFAULT_RUNTIME_DIR: Final = Path("/run/atlas-market")
API_KEY_CRED: Final = "twelvedata-api-key"
CACHE_FILE: Final = "market-cache.json"
WATCH_FILE: Final = "market-watch.json"


def _load_watch_symbols(config_dir: Path) -> list[str] | None:
    path = config_dir / WATCH_FILE
    if not path.is_file():
        return None
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ServiceError(f"{path} unreadable: {exc}") from None
    symbols = doc.get("symbols") if isinstance(doc, dict) else doc
    if not isinstance(symbols, list) or not all(isinstance(s, str) for s in symbols):
        raise ServiceError(f"{path} must hold a list of ticker symbols")
    return [s.strip().upper() for s in symbols if s.strip()]


async def _run(args: argparse.Namespace) -> int:
    sock = systemd_socket()
    creds = credentials_dir(Path(args.credentials_dir) if args.credentials_dir else None)
    api_key = read_secret_text(creds, API_KEY_CRED)
    state_dir = Path(args.state_dir)
    config_dir = Path(args.config_dir)
    runtime_dir = Path(args.runtime_dir or os.environ.get("RUNTIME_DIRECTORY") or DEFAULT_RUNTIME_DIR)
    await asyncio.to_thread(runtime_dir.mkdir, parents=True, exist_ok=True)

    portfolio_holder: list[PortfolioService] = []

    async def on_reconnect() -> None:
        if portfolio_holder:
            await portfolio_holder[0].publish()

    bridge = CoreBridge(Path(args.core_socket), on_reconnect=on_reconnect)
    await bridge.start()

    pollers: list[MarketPoller] = []

    def on_holdings(symbols: tuple[str, ...]) -> None:
        for p in pollers:
            missing = set(symbols) - set(p.watchlist.requested)
            if missing:
                log.warning("%d holding(s) added to request set", len(missing))
                requestset.add_extra(state_dir, tuple(sorted(missing)))
                p.set_watchlist(p.watchlist.with_extra(tuple(sorted(missing))))

    portfolio = PortfolioService(
        Vault(vault_path(state_dir)),
        bridge.publish_panel,
        on_holdings=on_holdings,
        publish_figures=bridge.publish_portfolio_figures,
        request_dir=state_dir,
    )
    portfolio_holder.append(portfolio)
    await portfolio.start()

    watch = _load_watch_symbols(config_dir)
    if watch is not None:
        requestset.set_symbols(state_dir, watch)
    shown, extra = requestset.load(state_dir)
    watchlist = Watchlist.with_indices(shown, extra)

    async def fetch(symbols: tuple[str, ...]) -> bytes:
        return await fetch_quotes(symbols, api_key)

    poller = MarketPoller(
        watchlist,
        fetch,
        bridge.publish_panel,
        on_quotes=portfolio.on_quotes,
        cache=runtime_dir / CACHE_FILE,
    )
    pollers.append(poller)

    server = MarketServer(portfolio, KernelPeer(), refresh=poller.refresh_now)
    if sock is not None:
        await server.start(sock=sock)
    else:
        await server.start(Path(args.market_socket))

    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        with contextlib.suppress(NotImplementedError):
            loop.add_signal_handler(sig, stop.set)

    poller_task = asyncio.create_task(poller.run(), name="market-poller")
    try:
        return await _until_stopped(stop, poller_task)
    finally:
        await server.stop()
        await bridge.stop()


async def _until_stopped(stop: asyncio.Event, poller_task: asyncio.Task[None]) -> int:
    """Wait for a stop signal; if the poller task ends first, return 1 so systemd restarts the service.

    ``MarketPoller.run`` loops forever and survives a failed round, so the task ending means something escaped it.
    Carrying on would leave a live socket with no quotes and no recorded close.
    """
    stopper = asyncio.create_task(stop.wait(), name="market-stop")
    try:
        await asyncio.wait({stopper, poller_task}, return_when=asyncio.FIRST_COMPLETED)
        if stop.is_set():
            return 0
        exc = None if poller_task.cancelled() else poller_task.exception()
        log.error(
            "market poller ended (%s); exiting so systemd restarts atlas-market",
            type(exc).__name__ if exc is not None else "cancelled" if poller_task.cancelled() else "returned",
        )
        return 1
    finally:
        for task in (stopper, poller_task):
            task.cancel()
        await asyncio.gather(stopper, poller_task, return_exceptions=True)


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m atlas.integrations.market")
    ap.add_argument("--core-socket", default=str(DEFAULT_CORE_SOCKET))
    ap.add_argument("--market-socket", default=str(DEFAULT_MARKET_SOCKET))
    ap.add_argument("--credentials-dir", default=None)
    ap.add_argument("--state-dir", default=str(DEFAULT_STATE_DIR))
    ap.add_argument("--config-dir", default=str(DEFAULT_CONFIG_DIR))
    ap.add_argument("--runtime-dir", default=None)
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(name)s %(levelname)s %(message)s")
    try:
        return asyncio.run(_run(args))
    except ServiceError as exc:
        print(f"atlas-market: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
