"""The development Mac's own ``host.status`` figures (``atlas.core.macmetrics``, owner's decision 2026-11-28)."""

from __future__ import annotations

import asyncio
import subprocess
import sys
from typing import Any

import pytest

from atlas.core import macmetrics
from atlas.core.hoststatus import HostStatusPublisher
from atlas.core.macmetrics import MacMetrics
from tests.core_support import validate_event

GIB = 1024**3


def fake(**overrides: Any) -> MacMetrics:
    ticks = iter([(100, 1000), (150, 1100)])
    readers: dict[str, Any] = {
        "cpu": lambda: next(ticks),
        "memory": lambda: (6 * GIB, 24 * GIB),
        "temps": lambda: [-9201.1, 41.27, 39.0, 160.0],
        "write_bytes": lambda: 2_500_000_000,
        "uptime": lambda: 3600.0,
        "clock": lambda: 0.0,
    }
    readers.update(overrides)
    return MacMetrics(**readers)


def test_figures_are_this_machines_own_measurements() -> None:
    m = fake(cpu=lambda: (100, 1000))
    assert m.available()
    assert m.read() == {
        "cpu_pct": 10.0,
        "ram_pct": 25.0,
        "temp_c": 41.3,
        "disk_write_mb_24h": 2500.0,
        "disk_write_window": "since_boot",
    }


def test_cpu_is_the_busy_share_between_reads() -> None:
    m = fake()
    assert m.read()["cpu_pct"] == 10.0  # since boot: 100 of 1000 ticks
    assert m.read()["cpu_pct"] == 50.0  # then 50 of 100


def test_unused_sensors_are_ignored_and_no_plausible_reading_means_unavailable() -> None:
    assert fake(cpu=lambda: (1, 2), temps=lambda: [-9201.1, 33.0])._temp() == 33.0
    assert fake(cpu=lambda: (1, 2), temps=lambda: [-9201.1, 151.0]).available() is False
    assert fake(cpu=lambda: (1, 2), temps=list).available() is False


@pytest.mark.parametrize("reader", ["memory", "write_bytes", "uptime"])
def test_any_unreadable_counter_means_unavailable(reader: str) -> None:
    def broken() -> Any:
        raise OSError("nope")

    assert fake(cpu=lambda: (1, 2), **{reader: broken}).available() is False


def test_host_status_from_mac_figures_is_valid_events_v1() -> None:
    publisher = HostStatusPublisher(lambda t, p: asyncio.sleep(0), fake(cpu=lambda: (1, 2)))
    snapshot = asyncio.run(publisher.snapshot())
    validate_event("host.status", snapshot)
    assert snapshot["llm"] == {"power": "unknown", "link": "down", "service": "unknown"}


def test_ioreg_write_counters_are_summed(monkeypatch: pytest.MonkeyPatch) -> None:
    out = b'+-o IOBlockStorageDriver\n  {"Statistics"={"Bytes (Write)"=7000,"Bytes (Read)"=9}}\n'
    out += b'+-o IOBlockStorageDriver\n  {"Statistics"={"Bytes (Write)"=0}}\n  {"Statistics"={"Bytes (Write)"=500}}\n'
    seen: list[list[str]] = []

    def run(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        seen.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, out, b"")

    monkeypatch.setattr(macmetrics.subprocess, "run", run)
    assert macmetrics.ioreg_write_bytes() == 7500
    assert seen[0][0] == "/usr/sbin/ioreg"
    monkeypatch.setattr(macmetrics.subprocess, "run", lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0, b"", b""))
    with pytest.raises(LookupError):
        macmetrics.ioreg_write_bytes()


def test_off_a_mac_there_is_nothing_to_read(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(macmetrics.sys, "platform", "linux")
    with pytest.raises(OSError):
        MacMetrics()


@pytest.mark.skipif(sys.platform != "darwin", reason="reads this Mac's real counters")
def test_this_mac_can_be_read() -> None:
    m = MacMetrics()
    assert m.available()
    first = m.read()
    assert 0 <= first["cpu_pct"] <= 100 and 0 < first["ram_pct"] <= 100
    assert 0 < first["temp_c"] < 150 and first["disk_write_mb_24h"] >= 0
    publisher = HostStatusPublisher(lambda t, p: asyncio.sleep(0), m)
    validate_event("host.status", asyncio.run(publisher.snapshot()))
