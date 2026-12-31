"""Recent health incidents. SQLite on the Pi; ``:memory:`` on the Mac."""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final, Literal

INCIDENTS_DB: Final = "health-incidents.sqlite3"
MAX_KEEP: Final = 50
MAX_LIST: Final = 20

Kind = Literal[
    "hostd_unreachable",
    "wireguard_down",
    "llm_failing",
    "job_given_up",
    "disk_low",
    "pi_overheat",
]
Level = Literal["warn", "bad"]

KINDS: Final = frozenset(
    {
        "hostd_unreachable",
        "wireguard_down",
        "llm_failing",
        "job_given_up",
        "disk_low",
        "pi_overheat",
    }
)

MESSAGES: Final[dict[str, str]] = {
    "hostd_unreachable": "The desktop agent is unreachable while the desktop is expected up.",
    "wireguard_down": "The WireGuard tunnel is down while the desktop is expected up.",
    "llm_failing": "LM Studio is not answering while the desktop is expected up.",
    "job_given_up": "A scheduled job gave up after retries.",
    "disk_low": "The Pi data disk is low.",
    "pi_overheat": "The Pi is overheating.",
}

RECOVERED: Final[dict[str, str]] = {
    "hostd_unreachable": "The desktop agent is reachable again.",
    "wireguard_down": "The WireGuard tunnel is up again.",
    "llm_failing": "LM Studio is answering again.",
    "job_given_up": "No scheduled job is in a given-up state.",
    "disk_low": "The Pi data disk has free space again.",
    "pi_overheat": "The Pi temperature is back in range.",
}

_SCHEMA: Final = """
CREATE TABLE IF NOT EXISTS incidents (
    id INTEGER PRIMARY KEY,
    kind TEXT NOT NULL,
    level TEXT NOT NULL,
    message TEXT NOT NULL,
    started_at_ms INTEGER NOT NULL,
    recovered_at_ms INTEGER
);
"""


def incidents_path_for(memory_path: Path | str | None) -> str:
    if memory_path is None or str(memory_path) == ":memory:":
        return ":memory:"
    return str(Path(memory_path).parent / INCIDENTS_DB)


@dataclass(frozen=True, slots=True)
class Incident:
    incident_id: int
    kind: str
    level: str
    message: str
    started_at_ms: int
    recovered_at_ms: int | None

    @property
    def resource_id(self) -> str:
        return f"health:incident/{self.incident_id}"


def incident_payload(row: Incident, *, reduced: bool) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "id": row.resource_id,
        "kind": row.kind,
        "level": row.level,
        "started_at": row.started_at_ms,
    }
    if row.recovered_at_ms is not None:
        payload["recovered_at"] = row.recovered_at_ms
    if not reduced:
        payload["message"] = row.message
    return payload


class IncidentStore:
    def __init__(self, path: Path | str, clock_ms: Callable[[], int]) -> None:
        self._clock = clock_ms
        self._db = sqlite3.connect(str(path), check_same_thread=False)
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.executescript(_SCHEMA)
        self._db.commit()
        if str(path) != ":memory:":
            Path(path).chmod(0o600)

    def open_incident(self, kind: str, *, level: str = "bad") -> Incident:
        now = self._clock()
        existing = self.current(kind)
        if existing is not None:
            return existing
        message = MESSAGES.get(kind, "A system check failed.")
        with self._db:
            cur = self._db.execute(
                "INSERT INTO incidents (kind, level, message, started_at_ms) VALUES (?,?,?,?)",
                (kind, level, message, now),
            )
        self._trim()
        incident_id = int(cur.lastrowid or 0)
        return Incident(incident_id, kind, level, message, now, None)

    def recover(self, kind: str) -> Incident | None:
        current = self.current(kind)
        if current is None:
            return None
        now = self._clock()
        with self._db:
            self._db.execute(
                "UPDATE incidents SET recovered_at_ms = ? WHERE id = ?",
                (now, current.incident_id),
            )
        return Incident(
            current.incident_id,
            current.kind,
            current.level,
            current.message,
            current.started_at_ms,
            now,
        )

    def current(self, kind: str) -> Incident | None:
        cur = self._db.execute(
            "SELECT id, kind, level, message, started_at_ms, recovered_at_ms "
            "FROM incidents WHERE kind = ? AND recovered_at_ms IS NULL ORDER BY id DESC LIMIT 1",
            (kind,),
        )
        row = cur.fetchone()
        return None if row is None else self._row(row)

    def list_recent(self) -> list[Incident]:
        cur = self._db.execute(
            "SELECT id, kind, level, message, started_at_ms, recovered_at_ms FROM incidents ORDER BY id DESC LIMIT ?",
            (MAX_LIST,),
        )
        return [self._row(r) for r in cur.fetchall()]

    def _trim(self) -> None:
        with self._db:
            self._db.execute(
                "DELETE FROM incidents WHERE id NOT IN (SELECT id FROM incidents ORDER BY id DESC LIMIT ?)",
                (MAX_KEEP,),
            )

    @staticmethod
    def _row(row: tuple[Any, ...]) -> Incident:
        return Incident(
            int(row[0]), str(row[1]), str(row[2]), str(row[3]), int(row[4]), None if row[5] is None else int(row[5])
        )
