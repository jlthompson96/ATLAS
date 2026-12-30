"""Debounced health checks and Discord DMs. Informational only: never wakes or acts."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections import deque
from collections.abc import Awaitable, Callable, Mapping
from pathlib import Path
from typing import Any, Final

from atlas.core.health.collect import (
    collect_snapshot,
    disk_is_low,
    expected_up,
    job_given_up,
    pi_is_hot,
    power_of,
    wg_interface,
)
from atlas.core.health.incidents import RECOVERED, IncidentStore
from atlas.core.health.latency import LatencyWindow
from atlas.core.health.settings import HealthSettings, load_health_settings, save_health_settings
from atlas.jobs.store import JobStore

log = logging.getLogger("atlas.core.health")

Json = dict[str, Any]
INTERVAL_S: Final = 30.0
DEBOUNCE: Final = 2
HOUR_MS: Final = 3_600_000
MAX_DMS_PER_HOUR: Final = 6
KIND_COOLDOWN_MS: Final = 15 * 60_000

SendDm = Callable[[str], Awaitable[bool | None]]
HostFn = Callable[[], Mapping[str, Any]]


class HealthMonitor:
    def __init__(
        self,
        *,
        clock_ms: Callable[[], int],
        host: HostFn,
        jobs: JobStore | None,
        state_dir: Path | None,
        discord_configured: Callable[[], bool],
        send_dm: SendDm | None = None,
        persist: bool = True,
        wg: Path = Path("/sys/class/net/wg0"),
    ) -> None:
        self._clock = clock_ms
        self._host = host
        self._jobs = jobs
        self._state_dir = state_dir if persist else None
        self._discord_configured = discord_configured
        self._send_dm = send_dm
        self._wg = wg
        db = ":memory:" if self._state_dir is None else str(self._state_dir / "health-incidents.sqlite3")
        self.incidents = IncidentStore(db, clock_ms)
        self.settings = load_health_settings(self._state_dir, discord_configured=discord_configured())
        self.latency = LatencyWindow()
        self._streak: dict[str, int] = {}
        self._ok_streak: dict[str, int] = {}
        self._dm_times: deque[int] = deque()
        self._last_dm: dict[str, int] = {}
        self._pending_dm: dict[str, bool] = {}  # kind -> recover?
        self._discord_last_ok: bool | None = None
        self._last_power: str | None = None
        self._saw_wg = False
        self._stop = asyncio.Event()
        self.probes = 0  # tests assert this stays 0: the monitor never probes the desktop

    def set_settings(self, alerts_enabled: bool) -> HealthSettings:
        self.settings = HealthSettings(alerts_enabled=alerts_enabled)
        save_health_settings(self._state_dir, self.settings)
        return self.settings

    def snapshot(self, *, reduced: bool) -> Json:
        host = self._host()
        self._remember(host)
        return collect_snapshot(
            now_ms=self._clock(),
            host=host,
            jobs=self._jobs,
            incidents=self.incidents.list_recent(),
            settings=self.settings,
            discord_configured=self._discord_configured(),
            discord_last_ok=self._discord_last_ok,
            state_dir=self._state_dir,
            reduced=reduced,
            latency=self.latency,
            wg=self._wg,
            last_power=self._last_power,
        )

    def _remember(self, host: Mapping[str, Any]) -> None:
        power = power_of(host)
        if power in ("up", "asleep", "waking"):
            self._last_power = power
        if wg_interface(self._wg) == "up":
            self._saw_wg = True

    def checks(self) -> dict[str, bool]:
        host = self._host()
        self._remember(host)
        llm = host.get("llm") if isinstance(host.get("llm"), dict) else {}
        up = expected_up(host, self._last_power)
        power = power_of(host)
        service = llm.get("service") if isinstance(llm, dict) else None
        iface = wg_interface(self._wg)
        watch_wg = self._saw_wg or self._state_dir is not None
        return {
            "hostd_unreachable": bool(up and power not in ("up", "waking")),
            "wireguard_down": bool(up and watch_wg and iface == "down"),
            "llm_failing": bool(up and power == "up" and service == "down"),
            "job_given_up": job_given_up(self._jobs),
            "disk_low": disk_is_low(self._state_dir),
            "pi_overheat": pi_is_hot(host),
        }

    async def evaluate(self) -> list[str]:
        """One sample. Returns the DM texts that were sent (tests)."""
        sent: list[str] = []
        for kind, broken in self.checks().items():
            if broken:
                self._ok_streak[kind] = 0
                self._streak[kind] = self._streak.get(kind, 0) + 1
                needed = 1 if kind == "job_given_up" else DEBOUNCE
                if self._streak[kind] >= needed and self.incidents.current(kind) is None:
                    self.incidents.open_incident(kind)
                    self._pending_dm[kind] = False
            else:
                self._streak[kind] = 0
                self._ok_streak[kind] = self._ok_streak.get(kind, 0) + 1
                needed = 1 if kind == "job_given_up" else DEBOUNCE
                if self._ok_streak[kind] >= needed and self.incidents.current(kind) is not None:
                    self.incidents.recover(kind)
                    self._pending_dm[kind] = True
        for kind, recover in list(self._pending_dm.items()):
            text = await self._maybe_dm(kind, recover=recover)
            if text:
                sent.append(text)
                self._pending_dm.pop(kind, None)
        return sent

    async def run(self, stop: asyncio.Event) -> None:
        while not stop.is_set():
            try:
                await self.evaluate()
            except Exception as exc:
                log.warning("health: sample failed: %s", type(exc).__name__)
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(stop.wait(), INTERVAL_S)

    async def _maybe_dm(self, kind: str, *, recover: bool) -> str | None:
        if not self.settings.alerts_enabled or not self._discord_configured() or self._send_dm is None:
            return None
        now = self._clock()
        self._dm_times = deque(t for t in self._dm_times if now - t < HOUR_MS)
        if len(self._dm_times) >= MAX_DMS_PER_HOUR:
            log.info("health: DM rate-limited")
            return None
        last = self._last_dm.get(kind)
        if last is not None and now - last < KIND_COOLDOWN_MS and not recover:
            return None
        from atlas.core.health.incidents import MESSAGES

        text = RECOVERED[kind] if recover else MESSAGES[kind]
        try:
            ok = await self._send_dm(text)
        except Exception as exc:
            self._discord_last_ok = False
            log.error("health: owner DM failed: %s", type(exc).__name__)
            return None
        if ok is False:
            self._discord_last_ok = False
            log.error("health: owner DM refused")
            return None
        self._discord_last_ok = True
        self._dm_times.append(now)
        self._last_dm[kind] = now
        log.info("health: DM sent kind=%s recover=%s", kind, recover)
        return text
