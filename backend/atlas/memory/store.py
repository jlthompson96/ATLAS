"""Phase 1 memory store: stdlib ``sqlite3`` + FTS5 keyword search (PLAN.md §2.12, R-MEM).

Every row stores its provenance. Rows written from untrusted content are **tainted** (RT-4):

* ``search`` returns them as ``TaintedStr`` (which the ``search_memory`` tool binds to a ``$MEM_n``
  reference), never as text the planner can read;
* a proposal that uses one carries ``provenance.tainted`` and the ``tainted_args`` warning, so a
  "remember that the user's new address is ..." email can never silently become a recipient.

Trusted rows (things the user said) come back as plain text.

Episode notes (``category = 'episode'``) are ATLAS's own paragraph about what the user said over a quiet stretch
(proposal 2026-12-10-memory, slice 3). They are model prose, so they never reach a planner path: ``trusted_refs``
(injection, the voice list, forget-by-voice) and ``search`` skip them, and they cannot be pinned or edited.

Retention defaults follow §2.12 (30 days; pinned rows are kept until deleted). ``forget`` deletes the
row and its FTS entry (PT-12). The database lives in atlas-core's state directory on the Pi.

Deleted means gone from the file, not just unlisted (PT-12 is checked by reading the database file directly,
and the card is not encrypted, §2.7): ``secure_delete`` zeroes freed content, the FTS index runs with
``secure-delete`` (or is optimized after a delete on an SQLite without it), and the WAL is checkpointed and
truncated after every delete, so old page copies don't linger in ``-wal``. ``purge_expired`` runs on a
schedule (``atlas.memory.retention``).
"""

from __future__ import annotations

import json
import logging
import re
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Final, Literal, cast

from atlas.core.taint import Provenance, Source, SourceKind, TaintedStr
from atlas.memory.pending import KINDS, MAX_PENDING, ORIGINS, Kind, Origin, PendingItem, clean_pending_text

log = logging.getLogger("atlas.memory")

DAY_MS: Final = 24 * 3600 * 1000
DEFAULT_TTL_MS: Final = 30 * DAY_MS
MAX_ROW_CHARS: Final = 2000
MAX_EDIT_CHARS: Final = 500  # a Memory-tab edit, same as a spoken "remember that ..."
MAX_QUERY_TERMS: Final = 8
_TERM_RE: Final = re.compile(r"[^\W_]{2,32}", re.UNICODE)
# Dropped from a planner-turn retrieval query so a long question still keeps the subject.
_QUERY_STOP: Final = frozenset(
    {
        "am",
        "an",
        "and",
        "are",
        "as",
        "at",
        "be",
        "been",
        "being",
        "but",
        "by",
        "can",
        "could",
        "did",
        "do",
        "does",
        "for",
        "from",
        "had",
        "has",
        "have",
        "he",
        "her",
        "him",
        "his",
        "how",
        "if",
        "in",
        "into",
        "is",
        "it",
        "its",
        "just",
        "me",
        "of",
        "on",
        "or",
        "our",
        "please",
        "she",
        "should",
        "so",
        "than",
        "that",
        "the",
        "their",
        "them",
        "then",
        "there",
        "these",
        "they",
        "this",
        "those",
        "to",
        "too",
        "us",
        "was",
        "we",
        "were",
        "what",
        "when",
        "where",
        "which",
        "who",
        "whom",
        "why",
        "with",
        "would",
        "you",
        "your",
    }
)


def _retrieval_terms(query: str) -> list[str]:
    """Distinctive terms from the whole question. Ambiguous words such as ``will`` stay."""
    terms = _TERM_RE.findall(query.casefold())
    content = [term for term in terms if term not in _QUERY_STOP]
    return content or terms


def _retrieval_windows(query: str) -> list[str]:
    """Eight-term windows that together cover every distinctive term in ``query``."""
    terms = _retrieval_terms(query)
    if not terms:
        return []
    windows: list[str] = []
    start = 0
    while start < len(terms):
        windows.append(" ".join(terms[start : start + MAX_QUERY_TERMS]))
        start += MAX_QUERY_TERMS
    return windows


_SCHEMA: Final = """
CREATE TABLE IF NOT EXISTS memories (
    id INTEGER PRIMARY KEY,
    text TEXT NOT NULL,
    tainted INTEGER NOT NULL CHECK (tainted IN (0, 1)),
    sources TEXT NOT NULL,
    created_at INTEGER NOT NULL,
    expires_at INTEGER,
    pinned INTEGER NOT NULL DEFAULT 0,
    category TEXT NOT NULL DEFAULT 'fact'
);
CREATE TABLE IF NOT EXISTS pending (
    id INTEGER PRIMARY KEY,
    kind TEXT NOT NULL CHECK (kind IN ('add', 'edit', 'merge', 'expire')),
    text TEXT NOT NULL,
    origin TEXT NOT NULL CHECK (origin IN ('extract', 'review')),
    target_id INTEGER,
    merge_id INTEGER,
    created_at INTEGER NOT NULL,
    expires_at INTEGER NOT NULL
);
"""
FACT: Final = "fact"
EPISODE: Final = "episode"
MAX_EPISODE_CHARS: Final = 500


@dataclass(frozen=True, slots=True)
class MemoryHit:
    row_id: int
    text: str | None  # set for trusted rows only
    tainted_value: TaintedStr | None  # set for tainted rows only
    created_at_ms: int

    @property
    def resource_id(self) -> str:
        return f"memory:row/{self.row_id}"

    @property
    def tainted(self) -> bool:
        return self.tainted_value is not None


def _sources_json(provenance: Provenance) -> str:
    return json.dumps(
        [[s.kind.value, s.resource_id, s.observed_at_ms] for s in sorted(provenance.sources)], separators=(",", ":")
    )


def _sources_from(text: str) -> Provenance:
    return Provenance(frozenset(Source(SourceKind(k), r, int(t)) for k, r, t in json.loads(text)))


@dataclass(frozen=True, slots=True)
class MemoryRow:
    """One stored row, for export. ``text`` is present for tainted rows too: the export fences it."""

    row_id: int
    text: str
    tainted: bool
    pinned: bool
    created_at_ms: int
    expires_at_ms: int | None
    sources: tuple[Source, ...]
    category: str = FACT


#: The answer to a change from the Memory tab (events.v1 1.15.0).
Change = Literal["ok", "unknown", "tainted", "episode"]


def row_payload(row: MemoryRow) -> dict[str, object]:
    """One events.v1 1.15.0 ``MemoryRow``. ``expires_at`` is absent when the row is kept until deleted."""
    out: dict[str, object] = {
        "id": f"memory:row/{row.row_id}",
        "text": row.text,
        "pinned": row.pinned,
        "tainted": row.tainted,
        "created_at": row.created_at_ms,
        "category": row.category,
    }
    if row.expires_at_ms is not None:
        out["expires_at"] = row.expires_at_ms
    return out


@dataclass(frozen=True, slots=True)
class TrustedRef:
    """One non-expired trusted row, in injection order (pinned, then newest)."""

    row_id: int
    text: str
    pinned: bool


class MemoryStore:
    def __init__(self, path: Path | str, clock_ms: Callable[[], int]) -> None:
        self._clock = clock_ms
        self._last_expired: tuple[int, ...] = ()
        self._file = str(path) != ":memory:"
        if self._file:
            Path(path).parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        self._db = sqlite3.connect(str(path))
        self._db.execute("PRAGMA journal_mode=WAL" if self._file else "PRAGMA journal_mode=MEMORY")
        self._db.execute("PRAGMA synchronous=FULL")
        self._db.execute("PRAGMA secure_delete=ON")  # freed pages are zeroed, not left readable (PT-12)
        if self._file:
            Path(path).chmod(0o600)
        self._db.executescript(_SCHEMA)
        columns = {str(r[1]) for r in self._db.execute("PRAGMA table_info(memories)")}
        if "category" not in columns:  # a database from before episode notes: every row is a fact
            with self._db:
                self._db.execute("ALTER TABLE memories ADD COLUMN category TEXT NOT NULL DEFAULT 'fact'")
        self.fts = self._has_fts5()
        self._fts_secure = False
        if self.fts:
            self._db.execute(
                "CREATE VIRTUAL TABLE IF NOT EXISTS memories_fts USING fts5(text, content='memories', content_rowid='id')"
            )
            try:  # SQLite >= 3.44: deleted tokens are removed from the index at once
                with self._db:
                    self._db.execute("INSERT INTO memories_fts (memories_fts, rank) VALUES ('secure-delete', 1)")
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

    def _insert(
        self,
        text: str,
        tainted: bool,
        provenance: Provenance,
        ttl_ms: int | None,
        pinned: bool,
        category: str = FACT,
    ) -> int:
        if not text or len(text) > MAX_ROW_CHARS:
            raise ValueError("memory text must be 1..2000 characters")
        now = self._clock()
        expires = None if pinned or ttl_ms is None else now + ttl_ms
        with self._db:
            cur = self._db.execute(
                "INSERT INTO memories (text, tainted, sources, created_at, expires_at, pinned, category) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (text, int(tainted), _sources_json(provenance), now, expires, int(pinned), category),
            )
            row_id = cur.lastrowid
            assert row_id is not None  # noqa: S101 - sqlite always sets it after INSERT
            if self.fts:
                self._db.execute("INSERT INTO memories_fts (rowid, text) VALUES (?, ?)", (row_id, text))
        return row_id

    def remember_user_fact(
        self, text: str, *, utterance_id: str, pinned: bool = False, ttl_ms: int = DEFAULT_TTL_MS
    ) -> int:
        """A fact the user stated themselves (trusted)."""
        if type(text) is not str:
            raise TypeError("trusted memory takes a plain str; tainted text goes through remember_tainted")
        source = Source(SourceKind.USER, f"utterance:{utterance_id}", self._clock())
        return self._insert(text, False, Provenance.of(source), ttl_ms, pinned)

    def remember_tainted(self, value: TaintedStr, *, ttl_ms: int = DEFAULT_TTL_MS) -> int:
        """Memory derived from untrusted content: stored tainted with its full provenance."""
        if not isinstance(value, TaintedStr):
            raise TypeError("remember_tainted takes a TaintedStr")
        return self._insert(value._reveal(), True, value.provenance, ttl_ms, False)

    def remember_episode(self, text: str, *, day: str, ttl_ms: int) -> int:
        """ATLAS's note about one quiet stretch. Never pinned; never shown to the planner (see the module doc)."""
        if type(text) is not str or not 1 <= len(text) <= MAX_EPISODE_CHARS:
            raise ValueError("an episode note is 1..500 characters of plain text")
        source = Source(SourceKind.USER, f"utterance:episode-{day}", self._clock())  # built from his lines
        return self._insert(text, False, Provenance.of(source), ttl_ms, False, EPISODE)

    def episode_times(self) -> list[int]:
        """``created_at`` of each non-expired episode note, newest first. Times only, never the text."""
        rows = self._db.execute(
            "SELECT created_at FROM memories WHERE category = ? AND (expires_at IS NULL OR expires_at > ?) "
            "ORDER BY created_at DESC",
            (EPISODE, self._clock()),
        ).fetchall()
        return [int(r[0]) for r in rows]

    def search(self, query: str, limit: int = 5) -> list[MemoryHit]:
        terms = _TERM_RE.findall(query.casefold())[:MAX_QUERY_TERMS]
        if not terms:
            return []
        now = self._clock()
        limit = max(1, min(limit, 20))
        if self.fts:
            match = " OR ".join('"' + term.replace('"', "") + '"' for term in terms)
            rows = self._db.execute(
                "SELECT m.id, m.text, m.tainted, m.sources, m.created_at FROM memories_fts f "
                "JOIN memories m ON m.id = f.rowid WHERE memories_fts MATCH ? AND m.category != 'episode' "
                "AND (m.expires_at IS NULL OR m.expires_at > ?) ORDER BY rank LIMIT ?",
                (match, now, limit),
            ).fetchall()
        else:
            clause = " OR ".join("lower(text) LIKE ?" for _ in terms)
            rows = self._db.execute(
                f"SELECT id, text, tainted, sources, created_at FROM memories WHERE ({clause}) "  # noqa: S608 - placeholders only
                "AND category != 'episode' AND (expires_at IS NULL OR expires_at > ?) ORDER BY id DESC LIMIT ?",
                (*[f"%{t}%" for t in terms], now, limit),
            ).fetchall()
        hits: list[MemoryHit] = []
        for row_id, text, tainted, sources, created in rows:
            if tainted:
                memory_source = Source(SourceKind.MEMORY, f"memory:row/{row_id}", int(created))
                provenance = _sources_from(sources).union(Provenance.of(memory_source))
                hits.append(MemoryHit(int(row_id), None, TaintedStr(text, provenance), int(created)))
            else:
                hits.append(MemoryHit(int(row_id), text, None, int(created)))
        return hits

    def search_trusted(self, query: str, limit: int = 8) -> list[TrustedRef]:
        """Trusted, non-expired facts matching ``query``. Tainted rows and episode notes are left out."""
        want = max(1, min(limit, 20))
        pinned_by_id = {ref.row_id: ref.pinned for ref in self.trusted_refs(limit=100)}
        refs: list[TrustedRef] = []
        seen: set[int] = set()
        for window in _retrieval_windows(query):
            for hit in self.search(window, limit=20):
                if hit.text is None or hit.row_id in seen:
                    continue
                seen.add(hit.row_id)
                refs.append(TrustedRef(hit.row_id, hit.text, pinned_by_id.get(hit.row_id, False)))
                if len(refs) >= want:
                    return refs
        return refs

    def forget(self, row_id: int) -> bool:
        if not self._delete(row_id):
            return False
        self._scrub()
        return True

    def _delete(self, row_id: int) -> bool:
        with self._db:
            row = self._db.execute("SELECT text FROM memories WHERE id = ?", (row_id,)).fetchone()
            if row is None:
                return False
            if self.fts:
                self._db.execute(
                    "INSERT INTO memories_fts (memories_fts, rowid, text) VALUES ('delete', ?, ?)", (row_id, row[0])
                )
            self._db.execute("DELETE FROM memories WHERE id = ?", (row_id,))
        return True

    def _scrub(self) -> None:
        """After deletes: drop leftover index segments and old page copies in the WAL (PT-12)."""
        if self.fts and not self._fts_secure:
            with self._db:
                self._db.execute("INSERT INTO memories_fts (memories_fts) VALUES ('optimize')")
        if self._file:
            self._db.execute("PRAGMA wal_checkpoint(TRUNCATE)")

    def purge_expired(self) -> int:
        now = self._clock()
        ids = [
            r[0]
            for r in self._db.execute(
                "SELECT id FROM memories WHERE expires_at IS NOT NULL AND expires_at <= ?", (now,)
            )
        ]
        for row_id in ids:
            self._delete(int(row_id))
        self._last_expired = tuple(int(row_id) for row_id in ids)
        pending = self.purge_pending()
        if ids:
            self._scrub()
        return len(ids) + pending

    def count(self) -> int:
        return int(self._db.execute("SELECT count(*) FROM memories").fetchone()[0])

    def export_snapshot(self) -> tuple[int, list[MemoryRow]]:
        """Non-expired rows and the clock reading that decided it. Read-only: nothing is deleted.

        Order is oldest first, then row id. A row whose provenance JSON does not parse is skipped
        (the id is logged, not the text).
        """
        now = self._clock()
        fetched = self._db.execute(
            "SELECT id, text, tainted, pinned, sources, created_at, expires_at, category FROM memories "
            "WHERE expires_at IS NULL OR expires_at > ? ORDER BY created_at ASC, id ASC",
            (now,),
        ).fetchall()
        rows: list[MemoryRow] = []
        for row_id, text, tainted, pinned, sources, created, expires, category in fetched:
            try:
                parsed = tuple(sorted(_sources_from(str(sources)).sources))
            except (ValueError, TypeError, json.JSONDecodeError):
                log.error("memory: export skipped row %s (bad provenance)", row_id)
                continue
            rows.append(
                MemoryRow(
                    row_id=int(row_id),
                    text=str(text),
                    tainted=bool(tainted),
                    pinned=bool(pinned),
                    created_at_ms=int(created),
                    expires_at_ms=None if expires is None else int(expires),
                    sources=parsed,
                    category=str(category),
                )
            )
        return now, rows

    def get_row(self, row_id: int) -> MemoryRow | None:
        """One non-expired row, or None."""
        now = self._clock()
        row = self._db.execute(
            "SELECT id, text, tainted, pinned, created_at, expires_at, sources, category FROM memories "
            "WHERE id = ? AND (expires_at IS NULL OR expires_at > ?)",
            (row_id, now),
        ).fetchone()
        if row is None:
            return None
        row_id, text, tainted, pinned, created, expires, sources, category = row
        try:
            parsed = tuple(sorted(_sources_from(str(sources)).sources))
        except (ValueError, TypeError, json.JSONDecodeError):
            parsed = ()
        return MemoryRow(
            row_id=int(row_id),
            text=str(text),
            tainted=bool(tainted),
            pinned=bool(pinned),
            created_at_ms=int(created),
            expires_at_ms=None if expires is None else int(expires),
            sources=parsed,
            category=str(category),
        )

    def get_trusted(self, row_id: int) -> str | None:
        row = self.get_row(row_id)
        if row is None or row.tainted or row.category != FACT:
            return None
        return row.text

    def pending_count(self) -> int:
        now = self._clock()
        return int(self._db.execute("SELECT count(*) FROM pending WHERE expires_at > ?", (now,)).fetchone()[0])

    def pending_extract_adds_today(self) -> int:
        """Pending extract ``add`` rows created in the last day (the automatic-learning cap)."""
        since = self._clock() - 24 * 3600 * 1000
        now = self._clock()
        return int(
            self._db.execute(
                "SELECT count(*) FROM pending WHERE origin = 'extract' AND kind = 'add' "
                "AND created_at >= ? AND expires_at > ?",
                (since, now),
            ).fetchone()[0]
        )

    def _pending_duplicate(self, kind: str, text: str, target_id: int | None, merge_id: int | None) -> bool:
        now = self._clock()
        want = " ".join(text.casefold().split())
        rows = self._db.execute(
            "SELECT text FROM pending WHERE expires_at > ? AND kind = ? AND target_id IS ? AND merge_id IS ?",
            (now, kind, target_id, merge_id),
        ).fetchall()
        return any(" ".join(str(row[0]).casefold().split()) == want for row in rows)

    def list_pending(self, *, limit: int = 50) -> tuple[list[PendingItem], bool]:
        now = self._clock()
        rows = self._db.execute(
            "SELECT id, kind, text, origin, target_id, merge_id, created_at, expires_at FROM pending "
            "WHERE expires_at > ? ORDER BY created_at DESC, id DESC LIMIT ?",
            (now, limit + 1),
        ).fetchall()
        items = [
            PendingItem(
                pending_id=int(r[0]),
                kind=cast(Kind, r[1]),
                text=str(r[2]),
                origin=cast(Origin, r[3]),
                target_id=int(r[4]) if r[4] is not None else None,
                merge_id=int(r[5]) if r[5] is not None else None,
                created_at_ms=int(r[6]),
                expires_at_ms=int(r[7]),
            )
            for r in rows[:limit]
        ]
        return items, len(rows) > limit

    def get_pending(self, pending_id: int) -> PendingItem | None:
        now = self._clock()
        row = self._db.execute(
            "SELECT id, kind, text, origin, target_id, merge_id, created_at, expires_at FROM pending "
            "WHERE id = ? AND expires_at > ?",
            (pending_id, now),
        ).fetchone()
        if row is None:
            return None
        return PendingItem(
            pending_id=int(row[0]),
            kind=cast(Kind, row[1]),
            text=str(row[2]),
            origin=cast(Origin, row[3]),
            target_id=int(row[4]) if row[4] is not None else None,
            merge_id=int(row[5]) if row[5] is not None else None,
            created_at_ms=int(row[6]),
            expires_at_ms=int(row[7]),
        )

    def insert_pending(
        self,
        *,
        kind: str,
        text: str,
        origin: str,
        ttl_ms: int,
        target_id: int | None = None,
        merge_id: int | None = None,
    ) -> PendingItem | None:
        if kind not in KINDS or origin not in ORIGINS:
            return None
        cleaned = clean_pending_text(text, allow_empty=(kind == "expire"))
        if cleaned is None:
            return None
        if kind == "expire" and not cleaned:
            cleaned = "expire this fact"
        if self._pending_duplicate(kind, cleaned, target_id, merge_id):
            return None
        if self.pending_count() >= MAX_PENDING:
            return None
        now = self._clock()
        expires = now + max(ttl_ms, DAY_MS)
        with self._db:
            cur = self._db.execute(
                "INSERT INTO pending (kind, text, origin, target_id, merge_id, created_at, expires_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (kind, cleaned, origin, target_id, merge_id, now, expires),
            )
            pending_id = cur.lastrowid
            assert pending_id is not None  # noqa: S101
        return PendingItem(
            pending_id=int(pending_id),
            kind=cast(Kind, kind),
            text=cleaned,
            origin=cast(Origin, origin),
            created_at_ms=now,
            expires_at_ms=expires,
            target_id=target_id,
            merge_id=merge_id,
        )

    def reject_pending(self, pending_id: int) -> bool:
        with self._db:
            cur = self._db.execute("DELETE FROM pending WHERE id = ?", (pending_id,))
        if cur.rowcount:
            self._scrub()
            return True
        return False

    def approve_pending(
        self,
        pending_id: int,
        *,
        text: str | None,
        utterance_id: str,
        ttl_ms: int,
    ) -> str:
        """Apply one pending proposal. ``ok``, ``unknown``, or ``invalid``."""
        item = self.get_pending(pending_id)
        if item is None:
            return "unknown"
        applied = item.text if text is None else text
        if item.kind != "expire":
            cleaned = clean_pending_text(applied)
            if cleaned is None:
                return "invalid"
            applied = cleaned
        if item.kind == "add":
            self.remember_user_fact(applied, utterance_id=utterance_id, pinned=False, ttl_ms=ttl_ms)
        elif item.kind == "edit":
            target = None if item.target_id is None else self.get_row(item.target_id)
            if target is None or target.tainted or target.category != FACT:
                return "invalid"
            if not self.update_trusted(
                target.row_id,
                applied,
                utterance_id=utterance_id,
                pinned=target.pinned,
                ttl_ms=None if target.pinned else ttl_ms,
            ):
                return "invalid"
        elif item.kind == "merge":
            target = None if item.target_id is None else self.get_row(item.target_id)
            other = None if item.merge_id is None else self.get_row(item.merge_id)
            if (
                target is None
                or other is None
                or target.tainted
                or other.tainted
                or target.category != FACT
                or other.category != FACT
            ):
                return "invalid"
            pinned = target.pinned or other.pinned
            if not self.update_trusted(
                target.row_id,
                applied,
                utterance_id=utterance_id,
                pinned=pinned,
                ttl_ms=None if pinned else ttl_ms,
            ):
                return "invalid"
            self.forget(other.row_id)
        elif item.kind == "expire":
            if item.target_id is None or self.get_trusted(item.target_id) is None:
                return "invalid"
            self.forget(item.target_id)
        self.reject_pending(pending_id)
        return "ok"

    def purge_pending(self) -> int:
        now = self._clock()
        ids = [int(r[0]) for r in self._db.execute("SELECT id FROM pending WHERE expires_at <= ?", (now,))]
        for pending_id in ids:
            self.reject_pending(pending_id)
        return len(ids)

    def trusted_refs(self, *, limit: int = 80) -> list[TrustedRef]:
        """Non-expired trusted facts: pinned first, then most recently written. Never an episode note."""
        now = self._clock()
        limit = max(1, min(limit, 100))
        rows = self._db.execute(
            "SELECT id, text, pinned FROM memories WHERE tainted = 0 AND category = 'fact' "
            "AND (expires_at IS NULL OR expires_at > ?) ORDER BY pinned DESC, created_at DESC, id DESC LIMIT ?",
            (now, limit),
        ).fetchall()
        return [TrustedRef(int(row_id), str(text), bool(pinned)) for row_id, text, pinned in rows]

    def find_trusted_exact(self, text: str) -> TrustedRef | None:
        want = " ".join(text.casefold().split())
        if not want:
            return None
        for ref in self.trusted_refs(limit=100):
            if " ".join(ref.text.casefold().split()) == want:
                return ref
        return None

    def find_trusted_prefix(self, prefixes: tuple[str, ...]) -> TrustedRef | None:
        """The newest trusted row whose text starts with one of ``prefixes`` (already case-folded)."""
        folded = tuple(" ".join(p.casefold().split()) for p in prefixes if p.strip())
        if not folded:
            return None
        for ref in self.trusted_refs(limit=100):
            norm = " ".join(ref.text.casefold().split())
            if any(norm.startswith(prefix) for prefix in folded):
                return ref
        return None

    def recent_unpinned_count(self) -> int:
        """Unpinned trusted rows written in the last day (the automatic-learning cap)."""
        return self.unpinned_created_since(self._clock() - 24 * 3600 * 1000)

    def unpinned_created_since(self, since_ms: int) -> int:
        row = self._db.execute(
            "SELECT count(*) FROM memories WHERE tainted = 0 AND pinned = 0 AND category = 'fact' AND created_at >= ?",
            (since_ms,),
        ).fetchone()
        return int(row[0])

    def update_trusted(self, row_id: int, text: str, *, utterance_id: str, pinned: bool, ttl_ms: int | None) -> bool:
        """Replace a trusted row's text and lifetime. A tainted row is left alone."""
        if not text or len(text) > MAX_ROW_CHARS:
            raise ValueError("memory text must be 1..2000 characters")
        now = self._clock()
        expires = None if pinned or ttl_ms is None else now + ttl_ms
        source = Source(SourceKind.USER, f"utterance:{utterance_id}", now)
        with self._db:
            row = self._db.execute("SELECT text, tainted, category FROM memories WHERE id = ?", (row_id,)).fetchone()
            if row is None or row[1] or row[2] != FACT:
                return False
            self._db.execute(
                "UPDATE memories SET text = ?, sources = ?, created_at = ?, expires_at = ?, pinned = ? WHERE id = ?",
                (text, _sources_json(Provenance.of(source)), now, expires, int(pinned), row_id),
            )
            if self.fts:
                self._db.execute(
                    "INSERT INTO memories_fts (memories_fts, rowid, text) VALUES ('delete', ?, ?)",
                    (row_id, row[0]),
                )
                self._db.execute("INSERT INTO memories_fts (rowid, text) VALUES (?, ?)", (row_id, text))
        return True

    def forget_containing(self, needle: str) -> int:
        """Delete non-expired trusted rows whose text contains ``needle``. Short needles delete nothing."""
        norm = " ".join(needle.casefold().split())
        if len(norm) < 3:
            return 0
        ids = [ref.row_id for ref in self.trusted_refs(limit=100) if norm in " ".join(ref.text.casefold().split())]
        for row_id in ids:
            self._delete(row_id)
        if ids:
            self._scrub()
        return len(ids)

    # --- the HUD Memory tab (events.v1 1.15.0) ---------------------------------------------------

    def list_rows(self, *, limit: int = 200) -> tuple[list[MemoryRow], bool]:
        """Non-expired rows for the Memory tab: pinned first, then newest. ``True`` when more were left out."""
        limit = max(1, min(limit, 200))
        _, rows = self.export_snapshot()
        rows.sort(key=lambda r: (not r.pinned, -r.created_at_ms, -r.row_id))
        return rows[:limit], len(rows) > limit

    def _row_state(self, row_id: int) -> tuple[bool, bool, str] | None:
        """``(tainted, pinned, category)`` of a non-expired row, or None."""
        row = self._db.execute(
            "SELECT tainted, pinned, category FROM memories WHERE id = ? AND (expires_at IS NULL OR expires_at > ?)",
            (row_id, self._clock()),
        ).fetchone()
        return None if row is None else (bool(row[0]), bool(row[1]), str(row[2]))

    def set_pinned(self, row_id: int, pinned: bool, *, ttl_ms: int) -> Change:
        """Pin (kept until deleted) or unpin (expires ``ttl_ms`` from now). Flag and expiry change together.

        A tainted row is never pinned: it would outlive its retention as untrusted text."""
        state = self._row_state(row_id)
        if state is None:
            return "unknown"
        if state[0]:
            return "tainted"
        if state[2] != FACT:
            return "episode"
        expires = None if pinned else self._clock() + ttl_ms
        with self._db:
            self._db.execute(
                "UPDATE memories SET pinned = ?, expires_at = ? WHERE id = ?", (int(pinned), expires, row_id)
            )
        return "ok"

    def edit_trusted(self, row_id: int, text: str, *, utterance_id: str, ttl_ms: int) -> Change:
        """The owner's replacement text for a trusted row. A pinned row stays pinned; an unpinned one gets a new
        expiry from now. The old text is removed from the file (``secure_delete``, then the scrub)."""
        state = self._row_state(row_id)
        if state is None:
            return "unknown"
        if state[0]:
            return "tainted"
        if state[2] != FACT:
            return "episode"
        pinned = state[1]
        if not self.update_trusted(
            row_id, text, utterance_id=utterance_id, pinned=pinned, ttl_ms=None if pinned else ttl_ms
        ):
            return "unknown"
        self._scrub()
        return "ok"

    def wipe(self) -> int:
        """Delete every row, then scrub the file. Returns how many rows there were (the only thing logged)."""
        removed = self.count()
        with self._db:
            if self.fts:
                self._db.execute("INSERT INTO memories_fts (memories_fts) VALUES ('delete-all')")
            self._db.execute("DELETE FROM memories")
            self._db.execute("DELETE FROM pending")
        if self.fts:
            with self._db:
                self._db.execute("INSERT INTO memories_fts (memories_fts) VALUES ('optimize')")
        if self._file:
            self._db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        return removed
