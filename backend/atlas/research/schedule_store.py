"""SQLite store for approved ``research.schedule`` rows and morning digest notes (PLAN §5.5)."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Final, Literal

from atlas.policy.payloads import display_clean

DigestLevel = Literal["info", "warn", "critical"]
DigestKind = Literal["research", "wake_failure", "market", "alert", "reauth", "actions"]

MAX_QUESTION: Final = 300
MIN_EVERY: Final = 60
MAX_EVERY: Final = 10_080
MAX_ENABLED: Final = 10  # a bound on unattended work; disable one to add another


@dataclass(frozen=True, slots=True)
class Schedule:
    schedule_id: str
    question: str
    every_minutes: int
    next_run_at_ms: int
    enabled: bool
    created_at_ms: int
    last_run_at_ms: int | None = None
    last_status: str | None = None
    last_task_id: str | None = None


@dataclass(frozen=True, slots=True)
class DigestItem:
    kind: DigestKind
    title: str
    level: DigestLevel = "info"
    ref: str | None = None


class ScheduleStore:
    """Durable schedules on disk (Mac ``--dir`` / Pi data volume)."""

    def __init__(self, path: Path | str) -> None:
        self._path = Path(path)
        if str(path) != ":memory:":
            self._path.parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(str(path))
        self._db.execute("PRAGMA synchronous=FULL")
        self._db.executescript(
            """
            CREATE TABLE IF NOT EXISTS schedules (
              schedule_id TEXT PRIMARY KEY,
              question TEXT NOT NULL,
              every_minutes INTEGER NOT NULL,
              next_run_at_ms INTEGER NOT NULL,
              enabled INTEGER NOT NULL,
              created_at_ms INTEGER NOT NULL,
              last_run_at_ms INTEGER,
              last_status TEXT,
              last_task_id TEXT
            );
            CREATE TABLE IF NOT EXISTS digest_items (
              id INTEGER PRIMARY KEY AUTOINCREMENT,
              date TEXT NOT NULL,
              kind TEXT NOT NULL,
              title TEXT NOT NULL,
              level TEXT NOT NULL,
              ref TEXT,
              spoken_pending INTEGER NOT NULL DEFAULT 1
            );
            CREATE TABLE IF NOT EXISTS night_log (
              id INTEGER PRIMARY KEY AUTOINCREMENT,
              night_date TEXT NOT NULL,
              event TEXT NOT NULL,
              detail TEXT NOT NULL,
              at_ms INTEGER NOT NULL
            );
            """
        )
        self._db.commit()

    def close(self) -> None:
        self._db.close()

    def upsert_from_payload(self, payload_canonical: str, *, now_ms: int, schedule_id: str | None = None) -> Schedule:
        payload = json.loads(payload_canonical)
        if not isinstance(payload, dict) or payload.get("kind") != "research.schedule":
            raise ValueError("not a research.schedule payload")
        question = display_clean(str(payload.get("question", "")))
        every = payload.get("every_minutes")
        if not question or len(question) > MAX_QUESTION:
            raise ValueError("invalid question")
        if not isinstance(every, int) or isinstance(every, bool) or not MIN_EVERY <= every <= MAX_EVERY:
            raise ValueError("invalid every_minutes")
        sid = schedule_id or f"sched-{now_ms:x}"
        others = [s for s in self.list_enabled() if s.schedule_id != sid]
        if len(others) >= MAX_ENABLED:
            raise ValueError("too many schedules")
        # First run: next window opportunity (scheduler decides when); store "due now".
        row = Schedule(
            schedule_id=sid,
            question=question,
            every_minutes=every,
            next_run_at_ms=now_ms,
            enabled=True,
            created_at_ms=now_ms,
        )
        self._db.execute(
            "INSERT INTO schedules(schedule_id, question, every_minutes, next_run_at_ms, enabled, "
            "created_at_ms, last_run_at_ms, last_status, last_task_id) VALUES (?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT(schedule_id) DO UPDATE SET question=excluded.question, "
            "every_minutes=excluded.every_minutes, next_run_at_ms=excluded.next_run_at_ms, enabled=1",
            (
                row.schedule_id,
                row.question,
                row.every_minutes,
                row.next_run_at_ms,
                1,
                row.created_at_ms,
                None,
                None,
                None,
            ),
        )
        self._db.commit()
        return row

    def list_all(self) -> list[Schedule]:
        cur = self._db.execute(
            "SELECT schedule_id, question, every_minutes, next_run_at_ms, enabled, created_at_ms, "
            "last_run_at_ms, last_status, last_task_id FROM schedules ORDER BY created_at_ms ASC, schedule_id ASC"
        )
        return [self._row(r) for r in cur.fetchall()]

    def disable(self, schedule_id: str) -> bool:
        """Stop a schedule from running (no PIN: this only reduces what runs unattended)."""
        cur = self._db.execute("UPDATE schedules SET enabled=0 WHERE schedule_id=?", (schedule_id,))
        self._db.commit()
        return cur.rowcount > 0

    def delete(self, schedule_id: str) -> bool:
        cur = self._db.execute("DELETE FROM schedules WHERE schedule_id=?", (schedule_id,))
        self._db.commit()
        return cur.rowcount > 0

    def list_enabled(self) -> list[Schedule]:
        cur = self._db.execute(
            "SELECT schedule_id, question, every_minutes, next_run_at_ms, enabled, created_at_ms, "
            "last_run_at_ms, last_status, last_task_id FROM schedules WHERE enabled=1 "
            "ORDER BY next_run_at_ms ASC, schedule_id ASC"
        )
        return [self._row(r) for r in cur.fetchall()]

    def due(self, now_ms: int) -> list[Schedule]:
        return [s for s in self.list_enabled() if s.next_run_at_ms <= now_ms]

    def mark_run(
        self,
        schedule_id: str,
        *,
        now_ms: int,
        status: str,
        task_id: str | None,
        every_minutes: int,
    ) -> None:
        next_ms = now_ms + every_minutes * 60_000
        self._db.execute(
            "UPDATE schedules SET last_run_at_ms=?, last_status=?, last_task_id=?, next_run_at_ms=? "
            "WHERE schedule_id=?",
            (now_ms, status, task_id, next_ms, schedule_id),
        )
        self._db.commit()

    def add_digest(self, date: str, item: DigestItem) -> None:
        title = display_clean(item.title)[:120] or "Overnight note"
        self._db.execute(
            "INSERT INTO digest_items(date, kind, title, level, ref, spoken_pending) VALUES (?,?,?,?,?,1)",
            (date, item.kind, title, item.level, item.ref),
        )
        self._db.commit()

    def digest_for(self, date: str) -> list[DigestItem]:
        cur = self._db.execute("SELECT kind, title, level, ref FROM digest_items WHERE date=? ORDER BY id ASC", (date,))
        out: list[DigestItem] = []
        for kind, title, level, ref in cur.fetchall():
            out.append(DigestItem(kind=kind, title=title, level=level, ref=ref))
        return out

    def pending_spoken(self) -> list[DigestItem]:
        cur = self._db.execute(
            "SELECT id, kind, title, level, ref FROM digest_items WHERE spoken_pending=1 ORDER BY id ASC"
        )
        return [DigestItem(kind=r[1], title=r[2], level=r[3], ref=r[4]) for r in cur.fetchall()]

    def clear_spoken(self) -> None:
        self._db.execute("UPDATE digest_items SET spoken_pending=0 WHERE spoken_pending=1")
        self._db.commit()

    def log_night(self, night_date: str, event: str, detail: Mapping[str, Any] | str, at_ms: int) -> None:
        text = detail if isinstance(detail, str) else json.dumps(detail, sort_keys=True)
        self._db.execute(
            "INSERT INTO night_log(night_date, event, detail, at_ms) VALUES (?,?,?,?)",
            (night_date, event, text, at_ms),
        )
        self._db.commit()

    def night_events(self, night_date: str) -> list[tuple[str, str, int]]:
        cur = self._db.execute(
            "SELECT event, detail, at_ms FROM night_log WHERE night_date=? ORDER BY id ASC", (night_date,)
        )
        return [(r[0], r[1], r[2]) for r in cur.fetchall()]

    def panel_payload(self, date: str) -> dict[str, Any]:
        items = []
        for item in self.digest_for(date)[:20]:
            entry: dict[str, Any] = {"kind": item.kind, "title": item.title, "level": item.level}
            if item.ref:
                entry["ref"] = item.ref
            items.append(entry)
        return {"date": date, "items": items}

    @staticmethod
    def _row(r: tuple[Any, ...]) -> Schedule:
        return Schedule(
            schedule_id=r[0],
            question=r[1],
            every_minutes=int(r[2]),
            next_run_at_ms=int(r[3]),
            enabled=bool(r[4]),
            created_at_ms=int(r[5]),
            last_run_at_ms=None if r[6] is None else int(r[6]),
            last_status=r[7],
            last_task_id=r[8],
        )


def local_date(now: datetime) -> str:
    return now.date().isoformat()


def main(argv: list[str] | None = None) -> int:
    """``python -m atlas.research.schedule_store --db PATH list|disable ID|delete ID``.

    Revoking an approved schedule needs no PIN: it only takes away unattended work.
    """
    import argparse

    parser = argparse.ArgumentParser(prog="python -m atlas.research.schedule_store")
    parser.add_argument("--db", type=Path, required=True, help="research-schedules.sqlite3 (in the dev --dir)")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list")
    for name in ("disable", "delete"):
        sub.add_parser(name).add_argument("schedule_id")
    args = parser.parse_args(argv)
    if not args.db.is_file():
        raise SystemExit(f"No schedule database at {args.db}")
    store = ScheduleStore(args.db)
    try:
        if args.cmd == "list":
            for s in store.list_all():
                state = "on " if s.enabled else "off"
                print(
                    f"{s.schedule_id}  {state}  every {s.every_minutes} min  last={s.last_status or '-'}  {s.question}"
                )
            return 0
        done = store.disable(args.schedule_id) if args.cmd == "disable" else store.delete(args.schedule_id)
        print(f"{args.cmd}d {args.schedule_id}" if done else f"No schedule {args.schedule_id}")
        return 0 if done else 1
    finally:
        store.close()


if __name__ == "__main__":
    raise SystemExit(main())
