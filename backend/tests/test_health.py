"""System health snapshot, debounce, Discord alerts, and RAM-only defaults."""

from __future__ import annotations

import asyncio
from pathlib import Path

from atlas.core.control import UI_OPS
from atlas.core.health.collect import collect_snapshot, expected_up, reduce_snapshot
from atlas.core.health.incidents import IncidentStore
from atlas.core.health.latency import LatencyWindow, record_turn_ms, reset_for_tests
from atlas.core.health.mock import mock_health_snapshot
from atlas.core.health.monitor import HealthMonitor
from atlas.core.health.settings import default_settings, load_health_settings, save_health_settings
from atlas.jobs.parse import JobDraft
from atlas.jobs.store import JobStore
from atlas.ui_server.protocol import Contract

NOW = 1_700_000_000_000


def _host(*, power: str = "asleep", link: str = "down", service: str = "unknown", temp: float = 55.0) -> dict:
    return {
        "pi": {"cpu_pct": 11.0, "ram_pct": 40.0, "temp_c": temp, "disk_write_mb_24h": 12.0},
        "llm": {"power": power, "link": link, "service": service, "model_loaded": "google/gemma-4-e4b"},
        "voice": {"status": "ok", "wake_word": "off"},
    }


def test_ops_are_ui_only() -> None:
    assert {"health.get", "health.settings"} <= UI_OPS


def test_latency_percentiles_from_real_samples_only() -> None:
    reset_for_tests()
    for ms in (100, 200, 300, 400, 1000):
        record_turn_ms(ms)
    p50, p95, n = LatencyWindow().snapshot()
    assert n == 5
    assert p50 == 300
    assert p95 is not None and p95 >= 400
    reset_for_tests()


def test_asleep_desktop_is_not_expected_up() -> None:
    assert expected_up(_host(power="asleep")) is False
    assert expected_up(_host(power="up", link="up", service="ready")) is True
    assert expected_up(_host(power="unknown"), last_power="up") is True
    assert expected_up(_host(power="unknown"), last_power="asleep") is False


def test_snapshot_omits_conversation_and_validates(tmp_path: Path) -> None:
    reset_for_tests()
    record_turn_ms(250)
    jobs = JobStore(":memory:", lambda: NOW)
    draft = JobDraft("reminder", "Call", "Call", "once", 9, 0, None, NOW + 1000, False, "Call")
    stored = jobs.insert_pending(draft)
    assert stored is not None
    jobs.approve(stored.job_id)
    jobs.mark_run(
        stored.job_id, now_ms=NOW, status="wake_failed", result="could not run", next_run_at_ms=None, done=True
    )
    incidents = IncidentStore(":memory:", lambda: NOW)
    incidents.open_incident("job_given_up")
    snap = collect_snapshot(
        now_ms=NOW,
        host=_host(),
        jobs=jobs,
        incidents=incidents.list_recent(),
        settings=default_settings(discord_configured=True),
        discord_configured=True,
        discord_last_ok=True,
        state_dir=tmp_path,
        reduced=False,
        disk_path=tmp_path,
    )
    assert "Call" not in str(snap)
    assert snap["jobs"]["given_up_count"] == 1
    assert snap["llm"]["latency_samples"] == 1
    Contract.load().validate(
        "server",
        {"v": 1, "type": "health.listed", "seq": 1, "ts": NOW, "payload": snap},
    )
    reduced = reduce_snapshot(snap)
    assert reduced["reduced"] is True
    assert "stores" not in reduced["pi"]
    assert "settings" not in reduced
    assert "message" not in reduced["incidents"][0]
    Contract.load().validate(
        "server",
        {"v": 1, "type": "health.listed", "seq": 2, "ts": NOW, "payload": reduced},
    )
    reset_for_tests()


def test_alerts_default_on_only_when_discord_configured(tmp_path: Path) -> None:
    assert default_settings(discord_configured=False).alerts_enabled is False
    assert default_settings(discord_configured=True).alerts_enabled is True
    save_health_settings(tmp_path, default_settings(discord_configured=True))
    loaded = load_health_settings(tmp_path, discord_configured=False)
    assert loaded.alerts_enabled is True
    assert (tmp_path / "health-settings.json").stat().st_mode & 0o077 == 0


def test_debounce_recovery_and_rate_limit(tmp_path: Path) -> None:
    sent: list[str] = []
    clock = {"t": NOW}
    host = {"value": _host(power="up", link="up", service="ready")}
    wg = tmp_path / "wg0"
    wg.mkdir()

    async def dm(text: str) -> bool:
        sent.append(text)
        return True

    monitor = HealthMonitor(
        clock_ms=lambda: clock["t"],
        host=lambda: host["value"],
        jobs=None,
        state_dir=None,
        discord_configured=lambda: True,
        send_dm=dm,
        persist=False,
        wg=wg,
    )
    monitor.settings = default_settings(discord_configured=True)

    async def go() -> None:
        host["value"] = _host(power="up", link="down", service="down")
        assert await monitor.evaluate() == []  # first sample: debounce
        clock["t"] += 30_000
        texts = await monitor.evaluate()
        assert any("LM Studio" in t for t in texts)
        assert monitor.incidents.current("llm_failing") is not None
        assert monitor.incidents.current("wireguard_down") is None
        host["value"] = _host(power="up", link="up", service="ready")
        clock["t"] += 30_000
        assert await monitor.evaluate() == []
        clock["t"] += 30_000
        recovered = await monitor.evaluate()
        assert any("again" in t for t in recovered)
        for _ in range(10):
            monitor._dm_times.append(clock["t"])
        host["value"] = _host(power="up", link="up", service="ready", temp=90.0)
        clock["t"] += 30_000
        await monitor.evaluate()
        clock["t"] += 30_000
        limited = await monitor.evaluate()
        assert limited == []
        assert monitor.incidents.current("pi_overheat") is not None
        clock["t"] += 3_600_000
        retried = await monitor.evaluate()
        assert any("overheating" in t for t in retried)

    asyncio.run(go())
    assert monitor.probes == 0


def test_hostd_loss_after_up_and_wake_is_not_an_outage(tmp_path: Path) -> None:
    host = {"value": _host(power="up", link="up", service="ready")}
    wg = tmp_path / "wg0"
    wg.mkdir()
    monitor = HealthMonitor(
        clock_ms=lambda: NOW,
        host=lambda: host["value"],
        jobs=None,
        state_dir=None,
        discord_configured=lambda: True,
        persist=False,
        wg=wg,
    )
    assert monitor.checks()["hostd_unreachable"] is False
    host["value"] = _host(power="unknown", link="down", service="unknown")
    assert monitor.checks()["hostd_unreachable"] is True
    host["value"] = _host(power="waking", link="down", service="unknown")
    assert monitor.checks()["hostd_unreachable"] is False


def test_missing_wg_after_seen_is_tunnel_down(tmp_path: Path) -> None:
    host = {"value": _host(power="up", link="up", service="ready")}
    wg = tmp_path / "wg0"
    wg.mkdir()
    monitor = HealthMonitor(
        clock_ms=lambda: NOW,
        host=lambda: host["value"],
        jobs=None,
        state_dir=None,
        discord_configured=lambda: True,
        persist=False,
        wg=wg,
    )
    assert monitor.checks()["wireguard_down"] is False
    wg.rmdir()
    assert monitor.checks()["wireguard_down"] is True


def test_failed_dm_is_retried() -> None:
    attempts = {"n": 0}
    host = {"value": _host(power="up", link="up", service="ready", temp=90.0)}

    async def dm(text: str) -> bool:
        attempts["n"] += 1
        return attempts["n"] > 2

    monitor = HealthMonitor(
        clock_ms=lambda: NOW,
        host=lambda: host["value"],
        jobs=None,
        state_dir=None,
        discord_configured=lambda: True,
        send_dm=dm,
        persist=False,
    )
    monitor.settings = default_settings(discord_configured=True)

    async def go() -> None:
        assert await monitor.evaluate() == []
        assert await monitor.evaluate() == []
        assert await monitor.evaluate() == []
        sent = await monitor.evaluate()
        assert sent and "overheating" in sent[0]
        assert attempts["n"] == 3

    asyncio.run(go())


def test_ram_only_disk_check_does_not_use_root() -> None:
    monitor = HealthMonitor(
        clock_ms=lambda: NOW,
        host=lambda: _host(),
        jobs=None,
        state_dir=None,
        discord_configured=lambda: False,
        persist=False,
    )
    assert monitor.checks()["disk_low"] is False
    snap = monitor.snapshot(reduced=False)
    assert "disk_free_mb" not in snap["pi"]


def test_asleep_does_not_open_desktop_incidents() -> None:
    monitor = HealthMonitor(
        clock_ms=lambda: NOW,
        host=lambda: _host(power="asleep", link="down", service="unknown"),
        jobs=None,
        state_dir=None,
        discord_configured=lambda: True,
        persist=False,
        wg=Path("/no/such/wg0"),
    )
    checks = monitor.checks()
    assert checks["hostd_unreachable"] is False
    assert checks["wireguard_down"] is False
    assert checks["llm_failing"] is False


def test_mock_snapshot_validates() -> None:
    full = mock_health_snapshot(now_ms=NOW, reduced=False)
    reduced = mock_health_snapshot(now_ms=NOW, reduced=True)
    contract = Contract.load()
    contract.validate("server", {"v": 1, "type": "health.listed", "seq": 1, "ts": NOW, "payload": full})
    contract.validate("server", {"v": 1, "type": "health.listed", "seq": 2, "ts": NOW, "payload": reduced})
    contract.validate("client", {"v": 1, "type": "health.get", "seq": 1, "ts": NOW, "payload": {}})
