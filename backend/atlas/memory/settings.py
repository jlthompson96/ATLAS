"""Where the memory database lives, and whether automatic learning is on.

``auto_extract`` defaults to on (Joey, 2026-12-10). A missing file means on. Set
``{"auto_extract": false}`` in ``memory-settings.json`` beside the database to turn learning off.
The CLI flag ``--no-memory-extract`` forces it off for that process.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path

log = logging.getLogger("atlas.memory")

SETTINGS_NAME = "memory-settings.json"
DB_NAME = "memory.sqlite3"


def default_memory_path() -> Path:
    """Mac CLI default: ``backend/.atlas-dev/state/memory.sqlite3`` (gitignored with ``.atlas-dev/``)."""
    return Path(__file__).resolve().parents[2] / ".atlas-dev" / "state" / DB_NAME


def load_auto_extract(directory: Path) -> bool:
    """True unless ``directory/memory-settings.json`` sets ``auto_extract`` to false."""
    path = directory / SETTINGS_NAME
    if not path.is_file():
        return True
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        log.error("memory settings unreadable: %s", type(exc).__name__)
        return True
    return not (isinstance(data, dict) and data.get("auto_extract") is False)
