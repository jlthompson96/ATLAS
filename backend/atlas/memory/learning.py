"""Append-only learning events for the HUD timeline (proposal 2026-12-29-curation-timeline).

Memories and skills already live in their own stores. This log records when each was learned,
approved, edited, expired, archived, rejected, forgotten, marked stale, or restored. Text is
never logged. The Pi path is ``<state-dir>/learning.sqlite3``. The Mac dev server and the CLI
use ``:memory:``. ``atlas-hostd`` opens none.
"""

from __future__ import annotations

import logging
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Final, Literal

log = logging.getLogger("atlas.memory")

LEARNING_DB_NAME: Final = "learning.sqlite3"
MAX_LIST: Final = 100
MAX_TEXT: Final = 200

Kind = Literal["memory", "skill"]
Action = Literal[
    "learned",
    "approved",
    "edited",
    "expired",
    "archived",
    "rejected",
    "forgotten",
    "stale",
    "restored",
    "drafted",
]
KINDS: Final = frozenset({"memory", "skill"})
ACTIONS: Final = frozenset(
    {
        "learned",
        "approved",
        "edited",
        "expired",
        "archived",
        "rejected",
        "forgotten",
        "stale",
        "restored",
        "drafted",
    }
)

_SCHEMA: Final = """
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY,
    at INTEGER NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('memory', 'skill')),
    action TEXT NOT NULL,
    resource_id TEXT NOT NULL,
    text TEXT
);
"""


def learning_path_for(memory_path: Path | str) -> str:
    """``:memory:`` stays in RAM. A memory file puts ``learning.sqlite3`` in the same directory."""
    if str(memory_path) == ":memory:":
        return ":memory:"
    return str(Path(memory_path).parent / LEARNING_DB_NAME)


@dataclass(frozen=True, slots=True)
class LearningEvent:
    event_id: int
    at_ms: int
    kind: Kind
    action: Action
    resource_id: str
    text: str | None

    @property
    def id(self) -> str:
        return f"learning:event/{self.event_id}"


def event_payload(event: LearningEvent, *, hide_text: bool = False) -> dict[str, object]:
    payload: dict[str, object] = {
        "id": event.id,
        "at": event.at_ms,
        "kind": event.kind,
        "action": event.action,
        "resource_id": event.resource_id,
    }
    if event.text and not hide_text:
        payload["text"] = event.text
    return payload


class LearningLog:
    def __init__(self, path: Path | str, clock_ms: Callable[[], int]) -> None:
        self._clock = clock_ms
        self._file = str(path) != ":memory:"
        if self._file:
            Path(path).parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        self._db = sqlite3.connect(str(path))
        self._db.execute("PRAGMA journal_mode=WAL" if self._file else "PRAGMA journal_mode=MEMORY")
        self._db.execute("PRAGMA synchronous=FULL")
        if self._file:
            Path(path).chmod(0o600)
        self._db.executescript(_SCHEMA)

    def close(self) -> None:
        self._db.close()

    def record(
        self,
        *,
        kind: Kind,
        action: Action,
        resource_id: str,
        text: str | None = None,
        at_ms: int | None = None,
    ) -> LearningEvent | None:
        if kind not in KINDS or action not in ACTIONS:
            return None
        if not resource_id or len(resource_id) > 64:
            return None
        clean: str | None = None
        if text:
            line = " ".join(text.split())
            if line and "$" not in line:
                clean = line[:MAX_TEXT]
        now = self._clock() if at_ms is None else at_ms
        with self._db:
            cur = self._db.execute(
                "INSERT INTO events (at, kind, action, resource_id, text) VALUES (?, ?, ?, ?, ?)",
                (now, kind, action, resource_id, clean),
            )
            event_id = cur.lastrowid
        if event_id is None:
            return None
        return LearningEvent(int(event_id), now, kind, action, resource_id, clean)

    def wipe_kind(self, kind: Kind) -> int:
        with self._db:
            cur = self._db.execute("DELETE FROM events WHERE kind = ?", (kind,))
        return int(cur.rowcount)

    def list_events(self, kind: str | None = None) -> tuple[list[LearningEvent], bool]:
        if kind is not None and kind not in KINDS:
            return [], False
        if kind is None:
            rows = self._db.execute(
                "SELECT id, at, kind, action, resource_id, text FROM events ORDER BY at DESC, id DESC LIMIT ?",
                (MAX_LIST + 1,),
            ).fetchall()
        else:
            rows = self._db.execute(
                "SELECT id, at, kind, action, resource_id, text FROM events WHERE kind = ? "
                "ORDER BY at DESC, id DESC LIMIT ?",
                (kind, MAX_LIST + 1),
            ).fetchall()
        events = [self._event(row) for row in rows]
        return events[:MAX_LIST], len(events) > MAX_LIST

    def _event(self, row: tuple[object, ...]) -> LearningEvent:
        event_id, at, kind, action, resource_id, text = row
        kind_s = str(kind) if str(kind) in KINDS else "memory"
        action_s = str(action) if str(action) in ACTIONS else "learned"
        return LearningEvent(
            int(str(event_id)),
            int(str(at)),
            kind_s,  # type: ignore[arg-type]
            action_s,  # type: ignore[arg-type]
            str(resource_id),
            None if text is None else str(text),
        )
