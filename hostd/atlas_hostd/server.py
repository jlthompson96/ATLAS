"""Wires the app to its two listeners and runs the lease sweeper."""

from __future__ import annotations

import asyncio
import contextlib
import errno
import logging
import socket
from dataclasses import dataclass

from atlas_hostd.config import Config
from atlas_hostd.http import HttpServer
from atlas_hostd.platform.base import Platform
from atlas_hostd.service import HostdApp, Listener

log = logging.getLogger("atlas_hostd.server")

SWEEP_INTERVAL_S = 1.0
ADDRESS_POLL_S = 2.0


@dataclass(slots=True)
class RunningHostd:
    app: HostdApp
    main: HttpServer
    helper: HttpServer
    _sweeper: asyncio.Task[None]
    _platform: Platform

    async def stop(self) -> None:
        self._sweeper.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await self._sweeper
        await self.main.stop()
        await self.helper.stop()
        await self.app.shutdown()
        self._platform.close()


async def _sweep(app: HostdApp) -> None:
    while True:
        await asyncio.sleep(SWEEP_INTERVAL_S)
        try:
            await app.tick()
        except Exception:
            log.exception("lease sweep failed")


async def start(config: Config, platform: Platform) -> RunningHostd:
    app = HostdApp(platform, config)
    main = HttpServer(
        "main",
        config.listener.address,
        config.listener.port,
        app.checker(Listener.MAIN),
        app.handler(Listener.MAIN),
    )
    helper = HttpServer(
        "helper",
        config.helper_listener.address,
        config.helper_listener.port,
        app.checker(Listener.HELPER),
        app.handler(Listener.HELPER),
    )
    await main.start()
    try:
        await helper.start()
    except OSError:
        await main.stop()
        raise
    sweeper = asyncio.get_running_loop().create_task(_sweep(app))
    return RunningHostd(app, main, helper, sweeper, platform)


def address_available(address: str) -> bool:
    """False only when no interface on this machine has ``address`` (the WireGuard tunnel is not up yet).

    Checked with a throwaway bind because ``asyncio.start_server`` drops the errno for this case. Any other error
    counts as available, so the real bind reports it.
    """
    family = socket.AF_INET6 if ":" in address else socket.AF_INET
    with socket.socket(family, socket.SOCK_STREAM) as probe:
        try:
            probe.bind((address, 0))
        except OSError as exc:
            return exc.errno != errno.EADDRNOTAVAIL
    return True


async def wait_for_address(address: str) -> None:
    """Wait, without a limit, until ``address`` exists: at boot hostd can start before WireGuard does.

    Never falls back to another address: the main listener is only ever bound inside the tunnel.
    """
    if address_available(address):
        return
    log.warning("address %s does not exist yet; waiting for the WireGuard tunnel", address)
    while not address_available(address):  # noqa: ASYNC110 - nothing signals a new interface address
        await asyncio.sleep(ADDRESS_POLL_S)
    log.info("address %s is up", address)


async def run_forever(config: Config, platform: Platform) -> None:
    await wait_for_address(config.listener.address)
    running = await start(config, platform)
    try:
        await asyncio.Event().wait()
    finally:
        await running.stop()
