"""Build a health snapshot from local counters and the last host.status. Never probes the desktop."""

from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Final

from atlas.core.health.incidents import Incident, incident_payload
from atlas.core.health.latency import LatencyWindow
from atlas.core.health.settings import HealthSettings
from atlas.jobs.store import JobStore

Json = dict[str, Any]

DISK_LOW_BYTES: Final = 500 * 1024 * 1024
DISK_LOW_PCT: Final = 10.0
OVERHEAT_C: Final = 80.0
FAILED_STATUSES: Final = frozenset({"failed", "wake_failed", "missed", "error"})
GIVEN_UP_STATUSES: Final = frozenset({"wake_failed"})
STORE_NAMES: Final = (
    "memory.sqlite3",
    "history.sqlite3",
    "skills.sqlite3",
    "jobs.sqlite3",
    "learning.sqlite3",
    "health-incidents.sqlite3",
)
POWER: Final = frozenset({"asleep", "waking", "up", "unknown"})
SERVICE: Final = frozenset({"ready", "loading", "degraded", "busy", "signed_out", "down", "unknown"})


def _read_uptime_s(proc: Path = Path("/proc")) -> int | None:
    try:
        return int(float((proc / "uptime").read_text().split()[0]))
    except (OSError, ValueError, IndexError):
        return None


def _disk_usage(path: Path) -> tuple[int | None, int | None]:
    try:
        usage = os.statvfs(path)
    except OSError:
        return None, None
    total = int(usage.f_frsize * usage.f_blocks)
    free = int(usage.f_frsize * usage.f_bavail)
    return free, total


def _store_sizes(state_dir: Path | None) -> list[Json]:
    if state_dir is None or not state_dir.is_dir():
        return []
    rows: list[Json] = []
    for name in STORE_NAMES:
        path = state_dir / name
        try:
            size = path.stat().st_size if path.is_file() else 0
        except OSError:
            size = 0
        rows.append({"name": name, "bytes": size})
    return rows


def _wg_interface_up(wg: Path = Path("/sys/class/net/wg0")) -> str:
    if wg.exists():
        return "up"
    return "down" if Path("/sys/class/net").exists() else "unknown"


def _job_failures(jobs: JobStore | None) -> tuple[int, int, list[Json]]:
    if jobs is None:
        return 0, 0, []
    rows, _ = jobs.list_jobs()
    failed = 0
    given_up = 0
    recent: list[Json] = []
    for job in rows:
        status = job.last_status or ""
        if status in FAILED_STATUSES:
            failed += 1
            if status in GIVEN_UP_STATUSES:
                given_up += 1
            if len(recent) < 8:
                item: Json = {"id": job.resource_id, "last_status": status}
                if job.last_run_at_ms is not None:
                    item["last_run_at"] = job.last_run_at_ms
                recent.append(item)
    return failed, given_up, recent


def power_of(host: Mapping[str, Any]) -> str:
    llm = host.get("llm") if isinstance(host.get("llm"), dict) else {}
    power = llm.get("power") if isinstance(llm, dict) else None
    return str(power) if power in POWER else "unknown"


def expected_up(host: Mapping[str, Any], last_power: str | None = None) -> bool:
    """True when the desktop is up, waking, or was up and has not been seen asleep."""
    power = power_of(host)
    if power in ("up", "waking"):
        return True
    if power == "asleep":
        return False
    return last_power == "up"


def wg_interface(wg: Path = Path("/sys/class/net/wg0")) -> str:
    return _wg_interface_up(wg)


def collect_snapshot(
    *,
    now_ms: int,
    host: Mapping[str, Any],
    jobs: JobStore | None,
    incidents: list[Incident],
    settings: HealthSettings,
    discord_configured: bool,
    discord_last_ok: bool | None,
    state_dir: Path | None,
    reduced: bool,
    latency: LatencyWindow | None = None,
    proc: Path = Path("/proc"),
    wg: Path = Path("/sys/class/net/wg0"),
    disk_path: Path | None = None,
    last_power: str | None = None,
) -> Json:
    pi_host = host.get("pi") if isinstance(host.get("pi"), dict) else {}
    llm_host = host.get("llm") if isinstance(host.get("llm"), dict) else {}
    cpu = float(pi_host.get("cpu_pct") or 0.0) if isinstance(pi_host, dict) else 0.0
    ram = float(pi_host.get("ram_pct") or 0.0) if isinstance(pi_host, dict) else 0.0
    temp = pi_host.get("temp_c") if isinstance(pi_host, dict) else None
    uptime = _read_uptime_s(proc)
    measure = disk_path or state_dir
    free_b, total_b = _disk_usage(measure) if measure is not None else (None, None)
    power = power_of(host)
    link = str(llm_host.get("link") or "down") if isinstance(llm_host, dict) else "down"
    service = str(llm_host.get("service") or "unknown") if isinstance(llm_host, dict) else "unknown"
    up = expected_up(host, last_power)
    if power == "up":
        hostd = "reachable"
    elif up or power == "asleep":
        hostd = "unreachable"
    else:
        hostd = "unknown"
    p50, p95, samples = (latency or LatencyWindow()).snapshot()
    failed, given_up, recent = _job_failures(jobs)
    iface = _wg_interface_up(wg)
    if iface != "up" and link == "up":
        iface = "up"

    pi: Json = {"cpu_pct": cpu, "ram_pct": ram}
    if uptime is not None:
        pi["uptime_s"] = uptime
    if isinstance(temp, (int, float)):
        pi["temp_c"] = float(temp)
    if isinstance(pi_host, dict) and pi_host.get("throttled") is True:
        pi["throttled"] = True
    if free_b is not None and total_b is not None:
        pi["disk_free_mb"] = round(free_b / 1e6, 1)
        pi["disk_total_mb"] = round(total_b / 1e6, 1)
    if not reduced:
        pi["stores"] = _store_sizes(state_dir)

    desktop: Json = {
        "power": power if power in POWER else "unknown",
        "hostd": hostd,
        "expected_up": up,
    }
    tunnel: Json = {"interface": iface if iface in ("up", "down", "unknown") else "unknown"}
    llm: Json = {
        "service": service if service in SERVICE else "unknown",
        "latency_samples": samples,
    }
    model = llm_host.get("model_loaded") if isinstance(llm_host, dict) else None
    if isinstance(model, str) and model:
        llm["model_loaded"] = model[:100]
    if p50 is not None:
        llm["latency_p50_ms"] = p50
    if p95 is not None:
        llm["latency_p95_ms"] = p95

    jobs_out: Json = {"failed_count": failed, "given_up_count": given_up}
    if not reduced:
        jobs_out["recent"] = recent

    discord: Json = {"configured": discord_configured}
    if not reduced:
        discord["owner_channel"] = discord_configured
        if discord_last_ok is not None:
            discord["last_ok"] = discord_last_ok

    overall = "ok"
    if given_up or (up and (hostd == "unreachable" or (power == "up" and service == "down"))):
        overall = "bad"
    elif (
        failed
        or (isinstance(temp, (int, float)) and float(temp) >= OVERHEAT_C)
        or (isinstance(pi_host, dict) and pi_host.get("throttled") is True)
    ):
        overall = "warn"
    if free_b is not None and total_b and (free_b < DISK_LOW_BYTES or (100.0 * free_b / total_b) < DISK_LOW_PCT):
        overall = "bad"

    snap: Json = {
        "overall": overall,
        "reduced": reduced,
        "collected_at": now_ms,
        "pi": pi,
        "desktop": desktop,
        "tunnel": tunnel,
        "llm": llm,
        "jobs": jobs_out,
        "discord": discord,
        "incidents": [incident_payload(row, reduced=reduced) for row in incidents],
    }
    if not reduced:
        snap["settings"] = {
            "alerts_enabled": settings.alerts_enabled,
            "discord_configured": discord_configured,
        }
    return snap


def disk_is_low(state_dir: Path | None, disk_path: Path | None = None) -> bool:
    path = disk_path or state_dir
    if path is None:
        return False
    free_b, total_b = _disk_usage(path)
    if free_b is None or not total_b:
        return False
    return free_b < DISK_LOW_BYTES or (100.0 * free_b / total_b) < DISK_LOW_PCT


def pi_is_hot(host: Mapping[str, Any]) -> bool:
    pi = host.get("pi") if isinstance(host.get("pi"), dict) else {}
    if not isinstance(pi, dict):
        return False
    if pi.get("throttled") is True:
        return True
    temp = pi.get("temp_c")
    return isinstance(temp, (int, float)) and float(temp) >= OVERHEAT_C


def job_given_up(jobs: JobStore | None) -> bool:
    _failed, given_up, _recent = _job_failures(jobs)
    return given_up > 0


def reduce_snapshot(snap: Json) -> Json:
    """Kiosk view: drop store sizes, job ids, Discord details, incident messages, and settings."""
    out = dict(snap)
    out["reduced"] = True
    pi = dict(out.get("pi") or {})
    pi.pop("stores", None)
    out["pi"] = pi
    jobs = dict(out.get("jobs") or {})
    jobs.pop("recent", None)
    out["jobs"] = jobs
    discord = {"configured": bool((out.get("discord") or {}).get("configured"))}
    out["discord"] = discord
    incidents = []
    for row in out.get("incidents") or []:
        if isinstance(row, dict):
            incidents.append({k: v for k, v in row.items() if k != "message"})
    out["incidents"] = incidents
    out.pop("settings", None)
    return out
