"""``health-settings.json`` beside the core stores. RAM-only when there is no directory."""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

log = logging.getLogger("atlas.core.health")

SETTINGS_NAME: Final = "health-settings.json"


@dataclass(frozen=True, slots=True)
class HealthSettings:
    alerts_enabled: bool

    def payload(self) -> dict[str, Any]:
        return {"alerts_enabled": self.alerts_enabled}


def default_settings(*, discord_configured: bool) -> HealthSettings:
    """On only when the Discord owner channel is configured."""
    return HealthSettings(alerts_enabled=discord_configured)


def load_health_settings(directory: Path | None, *, discord_configured: bool) -> HealthSettings:
    fallback = default_settings(discord_configured=discord_configured)
    if directory is None:
        return fallback
    path = directory / SETTINGS_NAME
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return fallback
    except (OSError, ValueError):
        log.warning("health: settings unreadable; using the default")
        return fallback
    if not isinstance(raw, dict) or not isinstance(raw.get("alerts_enabled"), bool):
        return fallback
    return HealthSettings(alerts_enabled=bool(raw["alerts_enabled"]))


def save_health_settings(directory: Path | None, settings: HealthSettings) -> None:
    if directory is None:
        return
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = directory / SETTINGS_NAME
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(settings.payload(), separators=(",", ":")) + "\n", encoding="utf-8")
    tmp.chmod(0o600)
    tmp.replace(path)
    path.chmod(0o600)
