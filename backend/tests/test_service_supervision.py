"""Pi service background loops: they survive their own errors, and a service whose loop ends exits for a restart.

Each service starts its reader or poller with ``asyncio.create_task`` and awaits it only at shutdown, so an error
escaping the loop used to end it silently while the process stayed up and looked healthy.
"""

from __future__ import annotations

import asyncio
import logging
import re
from pathlib import Path
from typing import Any

import pytest

from atlas.integrations.google.reader import GoogleReader
from atlas.integrations.health import __main__ as health_main
from atlas.integrations.panels.__main__ import _poller_ended
from atlas.integrations.panels.poller import WeatherPoller
from atlas.integrations.panels.weather import Location
from atlas.service_runtime import log_crash, until_stopped

CRASH_RE = re.compile(r"crashed: RuntimeError at \w+\.py:\d+; the loop goes on")
PRIVATE_TEXT = "https://example.org/private?token=abc"  # stands in for a URL or content an exception might carry


async def _nothing(*_: Any, **__: Any) -> None:
    return None


def _crash_lines(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [r.getMessage() for r in caplog.records if "crashed" in r.getMessage()]


def test_log_crash_names_the_type_and_line_but_never_the_message(caplog: pytest.LogCaptureFixture) -> None:
    try:
        raise RuntimeError(PRIVATE_TEXT)
    except RuntimeError as exc:
        with caplog.at_level("ERROR"):
            log_crash(logging.getLogger("atlas.test"), "test loop", exc)
    (line,) = _crash_lines(caplog)
    assert CRASH_RE.search(line) and "test_service_supervision.py:" in line
    assert "example.org" not in caplog.text


def test_until_stopped_returns_1_when_the_task_ends_first(caplog: pytest.LogCaptureFixture) -> None:
    async def dies() -> None:
        raise SystemError(PRIVATE_TEXT)

    async def scenario() -> int:
        return await until_stopped(
            asyncio.Event(), asyncio.create_task(dies()), service="atlas-test", logger=logging.getLogger("atlas.test")
        )

    with caplog.at_level("ERROR"):
        assert asyncio.run(scenario()) == 1
    assert "atlas-test: background task ended (SystemError)" in caplog.text
    assert "example.org" not in caplog.text


def test_until_stopped_returns_0_on_a_stop_and_cancels_the_task() -> None:
    async def scenario() -> tuple[int, bool]:
        stop = asyncio.Event()
        task = asyncio.create_task(asyncio.sleep(3600))
        asyncio.get_running_loop().call_later(0.01, stop.set)
        code = await until_stopped(stop, task, service="atlas-test", logger=logging.getLogger("atlas.test"))
        return code, task.cancelled()

    assert asyncio.run(scenario()) == (0, True)


def test_google_reader_loop_survives_a_failed_reauth_alert(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """``reauth_alert`` ran outside the loop's try: an error there ended the reader for good."""
    from atlas.integrations.google import reader as reader_mod

    monkeypatch.setattr(reader_mod, "MAIL_EVERY_S", 0)
    reader = GoogleReader(None, _nothing, _nothing)  # type: ignore[arg-type]
    monkeypatch.setattr(reader, "poll_mail", _nothing)
    monkeypatch.setattr(reader, "poll_calendar", _nothing)
    calls = 0

    async def reauth_alert() -> None:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise RuntimeError(PRIVATE_TEXT)
        raise asyncio.CancelledError  # the second pass happened: stop like a shutdown

    monkeypatch.setattr(reader, "reauth_alert", reauth_alert)
    with caplog.at_level("ERROR"), pytest.raises(asyncio.CancelledError):
        asyncio.run(reader.run())
    assert calls == 2
    (line,) = _crash_lines(caplog)
    assert line.startswith("google: reauth alert crashed") and CRASH_RE.search(line)
    assert "example.org" not in caplog.text


def test_weather_poller_survives_an_unexpected_error(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    poller = WeatherPoller(Location(40.0, -74.0, "Home"), _nothing, refresh_s=0, retry_s=0)
    calls = 0

    async def refresh() -> bool:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise RuntimeError(PRIVATE_TEXT)
        raise asyncio.CancelledError

    monkeypatch.setattr(poller, "refresh", refresh)
    with caplog.at_level("ERROR"), pytest.raises(asyncio.CancelledError):
        asyncio.run(poller.run())
    assert calls == 2
    (line,) = _crash_lines(caplog)
    assert line.startswith("weather refresh crashed") and CRASH_RE.search(line)
    assert "example.org" not in caplog.text


def test_panels_notices_a_weather_poller_that_ended(caplog: pytest.LogCaptureFixture) -> None:
    async def dies() -> None:
        raise SystemError(PRIVATE_TEXT)

    async def scenario() -> tuple[bool, bool, bool, bool]:
        stop = asyncio.Event()
        dead = asyncio.create_task(dies())
        ended = await _poller_ended(stop, dead, wait_s=5.0)
        alive = asyncio.create_task(asyncio.sleep(3600))
        still_running = await _poller_ended(stop, alive, wait_s=0.01)
        no_poller = await _poller_ended(stop, None, wait_s=0.01)
        stop.set()
        stopping = await _poller_ended(stop, alive, wait_s=5.0)
        alive.cancel()
        await asyncio.gather(alive, return_exceptions=True)
        return ended, still_running, no_poller, stopping

    with caplog.at_level("ERROR"):
        assert asyncio.run(scenario()) == (True, False, False, False)
    assert "weather poller ended (SystemError)" in caplog.text and "example.org" not in caplog.text


def test_health_refresh_loop_survives_an_unexpected_error(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """``_client_json``, ``_refresh_token`` and ``_token_from_cred`` ran outside any try in the refresh loop."""
    monkeypatch.setattr(health_main, "REFRESH_S", 0)
    stop = asyncio.Event()
    calls = 0

    async def refresh_once(*_: Any) -> None:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise RuntimeError(PRIVATE_TEXT)
        stop.set()

    monkeypatch.setattr(health_main, "_refresh_once", refresh_once)
    with caplog.at_level("ERROR"):
        asyncio.run(health_main._refresh_loop(None, Path("/nonexistent"), Path("/nonexistent"), stop))  # type: ignore[arg-type]
    assert calls == 2
    (line,) = _crash_lines(caplog)
    assert line.startswith("health refresh crashed") and CRASH_RE.search(line)
    assert "example.org" not in caplog.text
