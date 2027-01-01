"""hostd starts before WireGuard at boot: it waits for the tunnel address instead of exiting."""

from __future__ import annotations

import asyncio
import errno
import logging
import socket

import pytest

from atlas_hostd import server
from atlas_hostd.config import Config, HelperListenerConfig, ListenerConfig
from atlas_hostd.platform.fake import FakePlatform

MISSING = "192.0.2.1"  # RFC 5737: never assigned to an interface


def test_probe_tells_a_missing_address_from_a_present_one() -> None:
    assert server.address_available("127.0.0.1")
    assert not server.address_available(MISSING)


def test_probe_leaves_other_bind_errors_to_the_real_bind(monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(self: socket.socket, address: object) -> None:
        raise OSError(errno.EACCES, "denied")

    monkeypatch.setattr(socket.socket, "bind", refuse)
    assert server.address_available("127.0.0.1")


def test_run_forever_binds_only_once_the_address_exists(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger="atlas_hostd")
    answers = iter([False, False, False])
    bound_early: list[bool] = []

    def available(address: str) -> bool:
        assert address == "127.0.0.1"
        bound_early.append("bound on" in caplog.text)
        return next(answers, True)

    monkeypatch.setattr(server, "address_available", available)
    monkeypatch.setattr(server, "ADDRESS_POLL_S", 0.001)
    config = Config(listener=ListenerConfig(address="127.0.0.1", port=0), helper_listener=HelperListenerConfig(port=0))

    async def scenario() -> None:
        task = asyncio.create_task(server.run_forever(config, FakePlatform()))
        try:
            async with asyncio.timeout(5):
                while "listener main bound" not in caplog.text:
                    assert not task.done()
                    await asyncio.sleep(0.001)
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    asyncio.run(scenario())
    assert bound_early == [False] * 4
    assert caplog.text.count("waiting for the WireGuard tunnel") == 1


def test_waiting_can_be_cancelled(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(server, "address_available", lambda address: False)

    async def scenario() -> None:
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(server.wait_for_address(MISSING), 0.05)

    asyncio.run(scenario())
