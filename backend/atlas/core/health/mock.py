"""Canned health snapshot for the mock server and HUD development."""

from __future__ import annotations

from typing import Any

Json = dict[str, Any]


def mock_health_snapshot(*, now_ms: int, reduced: bool, alerts_enabled: bool = True) -> Json:
    snap: Json = {
        "overall": "warn",
        "reduced": reduced,
        "collected_at": now_ms,
        "pi": {
            "uptime_s": 86_400,
            "cpu_pct": 12.0,
            "ram_pct": 41.0,
            "temp_c": 58.5,
            "disk_free_mb": 12_400.0,
            "disk_total_mb": 29_000.0,
        },
        "desktop": {"power": "asleep", "hostd": "unreachable", "expected_up": False},
        "tunnel": {"interface": "up"},
        "llm": {
            "service": "unknown",
            "latency_p50_ms": 820,
            "latency_p95_ms": 1640,
            "latency_samples": 12,
            "model_loaded": "google/gemma-4-e4b",
        },
        "jobs": {"failed_count": 1, "given_up_count": 1},
        "discord": {"configured": True},
        "incidents": [
            {
                "id": "health:incident/1",
                "kind": "job_given_up",
                "level": "bad",
                "started_at": now_ms - 3_600_000,
            }
        ],
    }
    if not reduced:
        snap["pi"]["stores"] = [
            {"name": "memory.sqlite3", "bytes": 48_128},
            {"name": "history.sqlite3", "bytes": 22_016},
            {"name": "skills.sqlite3", "bytes": 16_384},
            {"name": "jobs.sqlite3", "bytes": 12_288},
            {"name": "learning.sqlite3", "bytes": 8_192},
            {"name": "health-incidents.sqlite3", "bytes": 4_096},
        ]
        snap["jobs"]["recent"] = [{"id": "job:row/2", "last_status": "wake_failed", "last_run_at": now_ms - 3_600_000}]
        snap["discord"]["owner_channel"] = True
        snap["discord"]["last_ok"] = True
        snap["incidents"][0]["message"] = "A scheduled job gave up after retries."
        snap["settings"] = {"alerts_enabled": alerts_enabled, "discord_configured": True}
    return snap
