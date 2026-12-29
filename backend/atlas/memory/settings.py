"""Where the memory database lives, and the owner's memory settings.

The Pi service opens ``<state-dir>/memory.sqlite3`` (``/var/lib/atlas/core`` in production)
and reads ``memory-settings.json`` beside it. A missing file means the defaults:

* ``inject`` on: trusted rows are placed on each planner turn;
* ``auto_extract`` on (Joey, 2026-12-10): learn from the user's own words;
* ``extracted_retention_days`` 30: how long a learned (unpinned) row lives. 7, 30, 90 or 365;
* ``episodes`` off: after a quiet stretch, write a short note of what the user said (``atlas.memory.episodes``);
* ``episode_retention_days`` 30: how long a note lives. 7, 30 or 90;
* ``history_retention_days`` 90: how long a conversation turn lives. 7, 30, 90 or 365;
* ``auto_extract_mode`` ``review``: extracted facts wait for approval. ``save`` writes them at once;
* ``review_enabled`` on: after a quiet stretch, propose memory changes from recent history;
* ``review_quiet_hours`` 2: hours with no turn before a review may run. 1, 2, 4 or 8;
* ``pending_retention_days`` 30: how long a pending proposal lives. 7, 30 or 90;
* ``skill_stale_days`` 30: unused active skills become stale. 7, 14, 30, 60 or 90;
* ``skill_archive_days`` 60: unused skills are archived, never deleted. 30, 60, 90 or 180;
* ``discord_reply_mode`` ``approve``: Discord replies wait for HUD Approve + PIN. ``auto_safe`` is opt-in.

A settings file written before ``auto_extract_mode`` existed loads as ``review``.

Set ``{"auto_extract": false}`` to turn learning off. Since events.v1 1.15.0 the HUD's Settings → Memory
tab changes these through ``core.sock`` ``memory.settings``, and atlas-core rewrites the file (0600, atomic).

The Mac dev server and ``python -m atlas.core.cli`` use SQLite ``:memory:`` (Joey, 2026-12-10,
Mac dev RAM-only). A run leaves no ``memory.sqlite3`` and no ``memory-settings.json``: settings changed
from the HUD there last as long as the process. ``--no-memory-extract`` forces learning off for that CLI
process. An explicit ``--memory <path>`` still opens a file and then reads settings beside it.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import tempfile
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Final

from atlas.memory.store import DAY_MS

log = logging.getLogger("atlas.memory")

SETTINGS_NAME = "memory-settings.json"
DB_NAME = "memory.sqlite3"
MAC_DEV_MEMORY: Final = ":memory:"
RETENTION_DAYS: Final = (7, 30, 90, 365)
EPISODE_RETENTION_DAYS: Final = (7, 30, 90)
HISTORY_RETENTION_DAYS: Final = (7, 30, 90, 365)
PENDING_RETENTION_DAYS: Final = (7, 30, 90)
SKILL_STALE_DAYS: Final = (7, 14, 30, 60, 90)
SKILL_ARCHIVE_DAYS: Final = (30, 60, 90, 180)
REVIEW_QUIET_HOURS: Final = (1, 2, 4, 8)
EXTRACT_MODES: Final = ("review", "save")
DISCORD_REPLY_MODES: Final = ("approve", "auto_safe")
_FIELDS: Final = (
    "inject",
    "auto_extract",
    "extracted_retention_days",
    "episodes",
    "episode_retention_days",
    "history_retention_days",
    "auto_extract_mode",
    "review_enabled",
    "review_quiet_hours",
    "pending_retention_days",
    "skill_stale_days",
    "skill_archive_days",
    "discord_reply_mode",
)


@dataclass(frozen=True, slots=True)
class MemorySettings:
    inject: bool = True
    auto_extract: bool = True
    extracted_retention_days: int = 30
    episodes: bool = False
    episode_retention_days: int = 30
    history_retention_days: int = 90
    auto_extract_mode: str = "review"
    review_enabled: bool = True
    review_quiet_hours: int = 2
    pending_retention_days: int = 30
    skill_stale_days: int = 30
    skill_archive_days: int = 60
    discord_reply_mode: str = "approve"

    @property
    def extracted_ttl_ms(self) -> int:
        return self.extracted_retention_days * DAY_MS

    @property
    def episode_ttl_ms(self) -> int:
        return self.episode_retention_days * DAY_MS

    @property
    def history_ttl_ms(self) -> int:
        return self.history_retention_days * DAY_MS

    @property
    def pending_ttl_ms(self) -> int:
        return self.pending_retention_days * DAY_MS

    @property
    def review_quiet_ms(self) -> int:
        return self.review_quiet_hours * 3600 * 1000

    def as_json(self) -> dict[str, Any]:
        return {
            "inject": self.inject,
            "auto_extract": self.auto_extract,
            "extracted_retention_days": self.extracted_retention_days,
            "episodes": self.episodes,
            "episode_retention_days": self.episode_retention_days,
            "history_retention_days": self.history_retention_days,
            "auto_extract_mode": self.auto_extract_mode,
            "review_enabled": self.review_enabled,
            "review_quiet_hours": self.review_quiet_hours,
            "pending_retention_days": self.pending_retention_days,
            "skill_stale_days": self.skill_stale_days,
            "skill_archive_days": self.skill_archive_days,
            "discord_reply_mode": self.discord_reply_mode,
        }

    def changed(self, fields: dict[str, Any]) -> MemorySettings:
        """These settings with ``fields`` applied. ValueError for an unknown field or a bad value."""
        out = self
        for key, value in fields.items():
            if key in ("inject", "auto_extract", "episodes", "review_enabled"):
                if not isinstance(value, bool):
                    raise ValueError(key)
                if key == "inject":
                    out = replace(out, inject=value)
                elif key == "auto_extract":
                    out = replace(out, auto_extract=value)
                elif key == "episodes":
                    out = replace(out, episodes=value)
                else:
                    out = replace(out, review_enabled=value)
            elif key == "extracted_retention_days":
                if isinstance(value, bool) or value not in RETENTION_DAYS:
                    raise ValueError(key)
                out = replace(out, extracted_retention_days=int(value))
            elif key == "episode_retention_days":
                if isinstance(value, bool) or value not in EPISODE_RETENTION_DAYS:
                    raise ValueError(key)
                out = replace(out, episode_retention_days=int(value))
            elif key == "history_retention_days":
                if isinstance(value, bool) or value not in HISTORY_RETENTION_DAYS:
                    raise ValueError(key)
                out = replace(out, history_retention_days=int(value))
            elif key == "auto_extract_mode":
                if value not in EXTRACT_MODES:
                    raise ValueError(key)
                out = replace(out, auto_extract_mode=str(value))
            elif key == "review_enabled":
                if not isinstance(value, bool):
                    raise ValueError(key)
                out = replace(out, review_enabled=value)
            elif key == "review_quiet_hours":
                if isinstance(value, bool) or value not in REVIEW_QUIET_HOURS:
                    raise ValueError(key)
                out = replace(out, review_quiet_hours=int(value))
            elif key == "pending_retention_days":
                if isinstance(value, bool) or value not in PENDING_RETENTION_DAYS:
                    raise ValueError(key)
                out = replace(out, pending_retention_days=int(value))
            elif key == "skill_stale_days":
                if isinstance(value, bool) or value not in SKILL_STALE_DAYS:
                    raise ValueError(key)
                out = replace(out, skill_stale_days=int(value))
            elif key == "skill_archive_days":
                if isinstance(value, bool) or value not in SKILL_ARCHIVE_DAYS:
                    raise ValueError(key)
                out = replace(out, skill_archive_days=int(value))
            elif key == "discord_reply_mode":
                if value not in DISCORD_REPLY_MODES:
                    raise ValueError(key)
                out = replace(out, discord_reply_mode=str(value))
            else:
                raise ValueError(key)
        if out.skill_archive_days < out.skill_stale_days:
            bumped = next((days for days in SKILL_ARCHIVE_DAYS if days >= out.skill_stale_days), None)
            if bumped is None:
                raise ValueError("skill_archive_days")
            out = replace(out, skill_archive_days=bumped)
        return out


def mac_dev_memory_path() -> str:
    """In-process SQLite for the Mac dev server and the CLI. Nothing is written to disk."""
    return MAC_DEV_MEMORY


def load_settings(directory: Path) -> MemorySettings:
    """``directory/memory-settings.json``, field by field. A missing, unreadable or bad field is its default."""
    path = directory / SETTINGS_NAME
    if not path.is_file():
        return MemorySettings()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        log.error("memory settings unreadable: %s", type(exc).__name__)
        return MemorySettings()
    settings = MemorySettings()
    if not isinstance(data, dict):
        return settings
    for key in _FIELDS:
        if key in data:
            try:
                settings = settings.changed({key: data[key]})
            except ValueError:
                log.error("memory settings: ignored a bad %s", key)
    return settings


def load_auto_extract(directory: Path) -> bool:
    """True unless ``directory/memory-settings.json`` sets ``auto_extract`` to false."""
    return load_settings(directory).auto_extract


def save_settings(directory: Path, settings: MemorySettings) -> None:
    """Write ``memory-settings.json`` atomically, mode 0600. Raises OSError if it cannot."""
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".memory-settings.", dir=str(directory))
    tmp = Path(tmp_name)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(settings.as_json(), fh, separators=(",", ":"))
            fh.write("\n")
            fh.flush()
            os.fsync(fh.fileno())
        tmp.replace(directory / SETTINGS_NAME)
    except OSError:
        with contextlib.suppress(OSError):
            tmp.unlink()
        raise
