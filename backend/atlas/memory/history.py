"""Searchable conversation history: the owner's lines and ATLAS's HUD replies (proposal 2026-12-29).

A separate SQLite file from the memory DB. Turns made in privacy mode are never written. Research
summaries, mail, Discord, calendar and reader text are not stored as their own records. A reply that
quoted untrusted content is kept for the HUD with ``tainted`` set; ``search`` used by the planner
returns that reply as a ``TaintedStr``, never as planner text.

The Pi path is ``<state-dir>/history.sqlite3``. The Mac dev server and the CLI use ``:memory:``.
``forget`` and ``purge_expired`` scrub the file the same way the memory store does (PT-12).
"""

from __future__ import annotations

import logging
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from atlas.core.taint import Provenance, Source, SourceKind, TaintedStr
from atlas.memory.store import _TERM_RE, DAY_MS, MAX_QUERY_TERMS

log = logging.getLogger("atlas.memory")

HISTORY_DB_NAME: Final = "history.sqlite3"
DEFAULT_HISTORY_DAYS: Final = 90
MAX_USER_CHARS: Final = 2000
MAX_ASSISTANT_CHARS: Final = 4000
MAX_LIST: Final = 50
SNIPPET_CHARS: Final = 160
_QUERY_RE: Final = _TERM_RE

_SCHEMA: Final = """
CREATE TABLE IF NOT EXISTS turns (
    id INTEGER PRIMARY KEY,
    user_text TEXT NOT NULL,
    assistant_text TEXT NOT NULL,
    tainted INTEGER NOT NULL CHECK (tainted IN (0, 1)),
    created_at INTEGER NOT NULL,
    expires_at INTEGER NOT NULL
);
"""


def history_path_for(memory_path: Path | str) -> str:
    """``:memory:`` stays in RAM. A memory file puts ``history.sqlite3`` in the same directory."""
    if str(memory_path) == ":memory:":
        return ":memory:"
    return str(Path(memory_path).parent / HISTORY_DB_NAME)


def clip(text: str, limit: int = SNIPPET_CHARS) -> str:
    text = " ".join(text.split())
    if len(text) <= limit:
        return text
    return text[: limit - 1] + "…"


@dataclass(frozen=True, slots=True)
class HistoryTurn:
    turn_id: int
    user_text: str
    assistant_text: str
    tainted: bool
    created_at_ms: int
    expires_at_ms: int

    @property
    def resource_id(self) -> str:
        return f"history:turn/{self.turn_id}"


@dataclass(frozen=True, slots=True)
class HistoryHit:
    turn: HistoryTurn
    tainted_reply: TaintedStr | None


def turn_payload(turn: HistoryTurn) -> dict[str, object]:
    return {
        "id": turn.resource_id,
        "user_text": turn.user_text,
        "assistant_text": turn.assistant_text,
        "tainted": turn.tainted,
        "created_at": turn.created_at_ms,
        "expires_at": turn.expires_at_ms,
    }


class HistoryStore:
    def __init__(self, path: Path | str, clock_ms: Callable[[], int]) -> None:
        self._clock = clock_ms
        self._file = str(path) != ":memory:"
        if self._file:
            Path(path).parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        self._db = sqlite3.connect(str(path))
        self._db.execute("PRAGMA journal_mode=WAL" if self._file else "PRAGMA journal_mode=MEMORY")
        self._db.execute("PRAGMA synchronous=FULL")
        self._db.execute("PRAGMA secure_delete=ON")
        if self._file:
            Path(path).chmod(0o600)
        self._db.executescript(_SCHEMA)
        self.fts = self._has_fts5()
        self._fts_secure = False
        if self.fts:
            self._db.execute(
                "CREATE VIRTUAL TABLE IF NOT EXISTS turns_fts USING fts5("
                "user_text, assistant_text, content='turns', content_rowid='id')"
            )
            try:
                with self._db:
                    self._db.execute("INSERT INTO turns_fts (turns_fts, rank) VALUES ('secure-delete', 1)")
                self._fts_secure = True
            except sqlite3.OperationalError:
                self._fts_secure = False

    def _has_fts5(self) -> bool:
        try:
            self._db.execute("CREATE VIRTUAL TABLE IF NOT EXISTS temp._fts_probe USING fts5(x)")
            self._db.execute("DROP TABLE temp._fts_probe")
        except sqlite3.OperationalError:
            return False
        return True

    def close(self) -> None:
        self._db.close()

    def record(
        self,
        user_text: str,
        assistant_text: str,
        *,
        tainted: bool,
        ttl_ms: int,
        privacy: bool = False,
    ) -> int | None:
        """Store one completed turn. Privacy mode writes nothing. Empty lines write nothing."""
        if privacy:
            return None
        user = user_text.strip()
        assistant = assistant_text.strip()
        if not user or not assistant:
            return None
        if len(user) > MAX_USER_CHARS:
            user = user[:MAX_USER_CHARS]
        if len(assistant) > MAX_ASSISTANT_CHARS:
            assistant = assistant[:MAX_ASSISTANT_CHARS]
        now = self._clock()
        expires = now + max(ttl_ms, DAY_MS)
        with self._db:
            cur = self._db.execute(
                "INSERT INTO turns (user_text, assistant_text, tainted, created_at, expires_at) VALUES (?, ?, ?, ?, ?)",
                (user, assistant, int(tainted), now, expires),
            )
            turn_id = cur.lastrowid
            assert turn_id is not None  # noqa: S101
            if self.fts:
                self._db.execute(
                    "INSERT INTO turns_fts (rowid, user_text, assistant_text) VALUES (?, ?, ?)",
                    (turn_id, user, assistant),
                )
        return int(turn_id)

    def search(self, query: str, limit: int = 3) -> list[HistoryHit]:
        terms = _QUERY_RE.findall(query.casefold())[:MAX_QUERY_TERMS]
        if not terms:
            return []
        now = self._clock()
        limit = max(1, min(limit, 5))
        if self.fts:
            match = " OR ".join('"' + term.replace('"', "") + '"' for term in terms)
            rows = self._db.execute(
                "SELECT t.id, t.user_text, t.assistant_text, t.tainted, t.created_at, t.expires_at "
                "FROM turns_fts f JOIN turns t ON t.id = f.rowid "
                "WHERE turns_fts MATCH ? AND t.expires_at > ? ORDER BY rank LIMIT ?",
                (match, now, limit),
            ).fetchall()
        else:
            clause = " OR ".join("(lower(user_text) LIKE ? OR lower(assistant_text) LIKE ?)" for _ in terms)
            params: list[object] = []
            for term in terms:
                like = f"%{term}%"
                params.extend((like, like))
            rows = self._db.execute(
                f"SELECT id, user_text, assistant_text, tainted, created_at, expires_at FROM turns "  # noqa: S608
                f"WHERE ({clause}) AND expires_at > ? ORDER BY id DESC LIMIT ?",
                (*params, now, limit),
            ).fetchall()
        return [self._hit(row) for row in rows]

    def list_turns(self, query: str = "", *, limit: int = MAX_LIST) -> tuple[list[HistoryTurn], bool]:
        """HUD list: optional keyword filter, newest first. ``True`` when more were left out."""
        limit = max(1, min(limit, MAX_LIST))
        now = self._clock()
        if query.strip():
            hits = self._search_rows(query, limit=limit + 1)
            turns = [hit.turn for hit in hits]
            return turns[:limit], len(turns) > limit
        rows = self._db.execute(
            "SELECT id, user_text, assistant_text, tainted, created_at, expires_at FROM turns "
            "WHERE expires_at > ? ORDER BY created_at DESC, id DESC LIMIT ?",
            (now, limit + 1),
        ).fetchall()
        turns = [self._turn(row) for row in rows]
        return turns[:limit], len(turns) > limit

    def _search_rows(self, query: str, limit: int) -> list[HistoryHit]:
        terms = _QUERY_RE.findall(query.casefold())[:MAX_QUERY_TERMS]
        if not terms:
            return []
        now = self._clock()
        if self.fts:
            match = " OR ".join('"' + term.replace('"', "") + '"' for term in terms)
            rows = self._db.execute(
                "SELECT t.id, t.user_text, t.assistant_text, t.tainted, t.created_at, t.expires_at "
                "FROM turns_fts f JOIN turns t ON t.id = f.rowid "
                "WHERE turns_fts MATCH ? AND t.expires_at > ? ORDER BY t.created_at DESC, t.id DESC LIMIT ?",
                (match, now, limit),
            ).fetchall()
        else:
            clause = " OR ".join("(lower(user_text) LIKE ? OR lower(assistant_text) LIKE ?)" for _ in terms)
            params: list[object] = []
            for term in terms:
                like = f"%{term}%"
                params.extend((like, like))
            rows = self._db.execute(
                f"SELECT id, user_text, assistant_text, tainted, created_at, expires_at FROM turns "  # noqa: S608
                f"WHERE ({clause}) AND expires_at > ? ORDER BY created_at DESC, id DESC LIMIT ?",
                (*params, now, limit),
            ).fetchall()
        return [self._hit(row) for row in rows]

    def _turn(self, row: tuple[object, ...]) -> HistoryTurn:
        turn_id, user, assistant, tainted, created, expires = row
        return HistoryTurn(
            int(str(turn_id)), str(user), str(assistant), bool(tainted), int(str(created)), int(str(expires))
        )

    def _hit(self, row: tuple[object, ...]) -> HistoryHit:
        turn = self._turn(row)
        tainted_reply = None
        if turn.tainted:
            source = Source(SourceKind.MEMORY, turn.resource_id, turn.created_at_ms)
            tainted_reply = TaintedStr(turn.assistant_text, Provenance.of(source))
        return HistoryHit(turn, tainted_reply)

    def review_user_lines(self, *, limit: int = 40) -> list[str]:
        """Joey's own lines from recent untainted turns, oldest first. Replies are never returned."""
        now = self._clock()
        rows = self._db.execute(
            "SELECT user_text FROM turns WHERE expires_at > ? AND tainted = 0 "
            "ORDER BY created_at DESC, id DESC LIMIT ?",
            (now, max(1, limit)),
        ).fetchall()
        lines: list[str] = []
        for (text,) in reversed(rows):
            line = " ".join(str(text).split())
            if not line or "$" in line:
                continue
            lines.append(line[:500])
        return lines

    def forget(self, turn_id: int) -> bool:
        if not self._delete(turn_id):
            return False
        self._scrub()
        return True

    def _delete(self, turn_id: int) -> bool:
        with self._db:
            row = self._db.execute("SELECT user_text, assistant_text FROM turns WHERE id = ?", (turn_id,)).fetchone()
            if row is None:
                return False
            if self.fts:
                self._db.execute(
                    "INSERT INTO turns_fts (turns_fts, rowid, user_text, assistant_text) VALUES ('delete', ?, ?, ?)",
                    (turn_id, row[0], row[1]),
                )
            self._db.execute("DELETE FROM turns WHERE id = ?", (turn_id,))
        return True

    def _scrub(self) -> None:
        if self.fts and not self._fts_secure:
            with self._db:
                self._db.execute("INSERT INTO turns_fts (turns_fts) VALUES ('optimize')")
        if self._file:
            self._db.execute("PRAGMA wal_checkpoint(TRUNCATE)")

    def purge_expired(self) -> int:
        now = self._clock()
        ids = [int(r[0]) for r in self._db.execute("SELECT id FROM turns WHERE expires_at <= ?", (now,))]
        for turn_id in ids:
            self._delete(turn_id)
        if ids:
            self._scrub()
        return len(ids)

    def count(self) -> int:
        return int(self._db.execute("SELECT count(*) FROM turns").fetchone()[0])

    def wipe(self) -> int:
        removed = self.count()
        with self._db:
            if self.fts:
                self._db.execute("INSERT INTO turns_fts (turns_fts) VALUES ('delete-all')")
            self._db.execute("DELETE FROM turns")
        if self.fts:
            with self._db:
                self._db.execute("INSERT INTO turns_fts (turns_fts) VALUES ('optimize')")
        if self._file:
            self._db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        return removed
