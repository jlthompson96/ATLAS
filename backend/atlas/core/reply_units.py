"""The last unit a HUD sent, for turns that have no HUD: Discord DMs and scheduled jobs.

Proposal 2026-12-30-units-without-a-hud. One enum value, never content, in ``reply-units.json`` beside the core
stores. RAM only without a directory (Mac dev, CLI). Unknown, missing or unreadable means metric.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Final

log = logging.getLogger("atlas.core.units")

FILE_NAME: Final = "reply-units.json"
UNITS: Final = ("metric", "imperial")
DEFAULT: Final = "metric"


class LastUnits:
    def __init__(self, directory: Path | None) -> None:
        self._path = None if directory is None else directory / FILE_NAME
        self._saved = self._load()  # None: nothing valid on disk
        self.value: str = self._saved or DEFAULT

    def _load(self) -> str | None:
        if self._path is None:
            return None
        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return None
        except (OSError, ValueError):
            log.warning("reply units unreadable; using %s", DEFAULT)
            return None
        value = raw.get("units") if isinstance(raw, dict) else None
        return value if isinstance(value, str) and value in UNITS else None

    def note(self, units: object) -> None:
        """Remember what a HUD request carried. Absent or unknown changes nothing; written only on a change."""
        if not isinstance(units, str) or units not in UNITS:
            return
        self.value = units
        if self._path is None or units == self._saved:
            return
        tmp = self._path.with_suffix(".json.tmp")
        try:
            self._path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            tmp.touch(mode=0o600)
            tmp.chmod(0o600)
            tmp.write_text(json.dumps({"units": units}) + "\n", encoding="utf-8")
            tmp.replace(self._path)
        except OSError as exc:
            log.warning("reply units not saved: %s", type(exc).__name__)  # the question is still answered
            return
        self._saved = units
