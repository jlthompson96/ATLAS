"""JSONL interaction journal: one line per HUD-visible event, retained for a few days."""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

log = logging.getLogger("atlas.journal")

Json = dict[str, Any]

# Events worth re-reading later (not every panel.update tick).
JOURNALED: Final = frozenset(
    {
        "transcript.final",
        "task.progress",
        "action.pending",
        "action.resolved",
        "alert",
        "privacy.mode",
        "google.reauth.state",
        "health.reauth.state",
    }
)

DEFAULT_RETENTION_DAYS: Final = 7
MAX_LINE_BYTES: Final = 32 * 1024
_FILE_NAME: Final = "interactions.jsonl"
# Never written: the exact payload of a proposed action (email bodies, recipients, Discord text). The journal
# keeps kind, summary and ``payload_sha256``; the payload itself lives only in core's pending store.
_DROPPED: Final = frozenset({"payload_canonical"})


@dataclass(frozen=True)
class JournalEntry:
    ts_ms: int
    type: str
    payload: Mapping[str, Any]

    def to_json(self) -> Json:
        return {"ts": self.ts_ms, "type": self.type, "payload": dict(self.payload)}


class InteractionJournal:
    """Thread-safe append-only JSONL file under ``directory``."""

    def __init__(
        self,
        directory: Path,
        *,
        retention_days: int = DEFAULT_RETENTION_DAYS,
        clock_ms: Callable[[], int] | None = None,
    ) -> None:
        self.directory = directory
        self.path = directory / _FILE_NAME
        self.retention_days = max(1, retention_days)
        self._clock = clock_ms or (lambda: int(time.time() * 1000))
        self._lock = threading.Lock()
        # Recent pending cards so action.resolved lines can say Approved/Denied with kind + summary.
        self._pending_meta: dict[str, Json] = {}
        self._last_purge_ms = self._clock()  # the dev server purges at startup; append() then purges daily
        # Owner-only: the journal holds the owner's own conversations.
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        directory.chmod(0o700)
        if self.path.exists():
            self.path.chmod(0o600)

    def subscriber(self) -> Any:
        """Sync ``EventHub`` subscriber: records ``JOURNALED`` types only."""

        def deliver(type_: str, payload: Mapping[str, Any]) -> None:
            if type_ in JOURNALED:
                try:
                    self.append(type_, payload)
                except OSError as exc:
                    log.warning("journal append failed: %s", type(exc).__name__)

        return deliver

    def append(self, type_: str, payload: Mapping[str, Any]) -> None:
        if type_ not in JOURNALED:
            return
        if self._clock() - self._last_purge_ms >= 86_400_000:
            # Retention holds while the server runs for days, not only at the next start (review N8).
            self._last_purge_ms = self._clock()
            self.purge_expired()
        clipped = _clip_payload(payload)
        with self._lock:
            clipped = self._enrich_action(type_, clipped)
        entry = JournalEntry(self._clock(), type_, clipped)
        line = json.dumps(entry.to_json(), ensure_ascii=False, separators=(",", ":")) + "\n"
        raw = line.encode("utf-8")
        if len(raw) > MAX_LINE_BYTES:
            # Keep a stub so the timeline stays complete.
            stub = JournalEntry(
                entry.ts_ms,
                type_,
                {"_truncated": True, "bytes": len(raw), "keys": sorted(payload.keys())[:20]},
            )
            raw = (json.dumps(stub.to_json(), separators=(",", ":")) + "\n").encode("utf-8")
        with self._lock:
            fd = os.open(self.path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
            with os.fdopen(fd, "ab") as fh:
                fh.write(raw)
                fh.flush()

    def _enrich_action(self, type_: str, payload: Json) -> Json:
        """Attach kind/summary onto resolved rows from the matching pending card (same process)."""
        if type_ == "action.pending" and payload.get("redacted") is not True:
            aid = payload.get("action_id")
            if isinstance(aid, str) and aid:
                meta: Json = {}
                if isinstance(payload.get("kind"), str):
                    meta["kind"] = payload["kind"]
                if isinstance(payload.get("summary"), str):
                    meta["summary"] = payload["summary"]
                if meta:
                    self._pending_meta[aid] = meta
                    while len(self._pending_meta) > 200:
                        self._pending_meta.pop(next(iter(self._pending_meta)))
            return payload
        if type_ == "action.resolved":
            aid = payload.get("action_id")
            if not isinstance(aid, str):
                return payload
            saved = self._pending_meta.get(aid)
            if saved:
                # Keep meta through approve → execute (both rows need kind/summary); drop on terminal.
                if payload.get("outcome") in ("executed", "failed", "denied", "expired", "withdrawn"):
                    self._pending_meta.pop(aid, None)
                return {**payload, **saved}
        return payload

    def iter_entries(
        self, *, since_ms: int | None = None, types: frozenset[str] | None = None
    ) -> Iterator[JournalEntry]:
        if not self.path.is_file():
            return
        with self.path.open(encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    row = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if not isinstance(row, dict):
                    continue
                ts = row.get("ts")
                typ = row.get("type")
                payload = row.get("payload")
                if not isinstance(ts, int) or not isinstance(typ, str) or not isinstance(payload, dict):
                    continue
                if since_ms is not None and ts < since_ms:
                    continue
                if types is not None and typ not in types:
                    continue
                yield JournalEntry(ts, typ, payload)

    def recent(self, *, limit: int = 50, types: frozenset[str] | None = None) -> list[JournalEntry]:
        items = list(self.iter_entries(types=types))
        return items[-max(1, limit) :]

    def api_rows(self, *, limit: int = 100, types: frozenset[str] | None = None) -> list[Json]:
        """Newest-first rows for the HUD Activity tab (summary + payload)."""
        from atlas.journal.summary import summarize_entry

        rows = self.recent(limit=limit, types=types)
        out: list[Json] = []
        for row in reversed(rows):
            payload = dict(row.payload)
            out.append(
                {
                    "ts": row.ts_ms,
                    "type": row.type,
                    "summary": summarize_entry(row.type, payload),
                    "payload": payload,
                }
            )
        return out

    def purge_expired(self) -> int:
        """Drop lines older than ``retention_days``. Returns how many lines were removed."""
        if not self.path.is_file():
            return 0
        cutoff = self._clock() - self.retention_days * 86_400_000
        kept: list[str] = []
        removed = 0
        with self._lock:
            with self.path.open(encoding="utf-8") as fh:
                for line in fh:
                    raw = line.strip()
                    if not raw:
                        continue
                    try:
                        row = json.loads(raw)
                        ts = row.get("ts") if isinstance(row, dict) else None
                    except json.JSONDecodeError:
                        removed += 1
                        continue
                    if isinstance(ts, int) and ts < cutoff:
                        removed += 1
                        continue
                    kept.append(raw + "\n")
            tmp = self.path.with_suffix(".tmp")
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write("".join(kept))
            tmp.replace(self.path)
        return removed


def _clip_payload(payload: Mapping[str, Any]) -> Json:
    """Copy payload without ``_DROPPED`` fields; trim very long transcript text so one line cannot dominate the file."""
    out: Json = {k: v for k, v in payload.items() if k not in _DROPPED}
    text = out.get("text")
    if isinstance(text, str) and len(text) > 4000:
        out["text"] = text[:4000]
        out["_text_truncated"] = True
    return out
