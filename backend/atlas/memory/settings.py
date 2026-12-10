"""Where the memory database lives, and whether automatic learning is on.

The Pi service opens ``<state-dir>/memory.sqlite3`` (``/var/lib/atlas/core`` in production)
and reads ``memory-settings.json`` beside it. ``auto_extract`` defaults to on (Joey, 2026-12-10).
A missing file means on. Set ``{"auto_extract": false}`` to turn learning off.

The Mac dev server and ``python -m atlas.core.cli`` use SQLite ``:memory:`` (Joey, 2026-12-10,
Mac dev RAM-only). A run leaves no ``memory.sqlite3`` and no ``memory-settings.json``.
``--no-memory-extract`` forces learning off for that CLI process. An explicit ``--memory <path>``
still opens a file and then reads settings beside it.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Final

log = logging.getLogger("atlas.memory")

SETTINGS_NAME = "memory-settings.json"
DB_NAME = "memory.sqlite3"
MAC_DEV_MEMORY: Final = ":memory:"


def mac_dev_memory_path() -> str:
    """In-process SQLite for the Mac dev server and the CLI. Nothing is written to disk."""
    return MAC_DEV_MEMORY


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
