"""SQLite store for user-defined jobs (proposal 2026-12-29-jobs).

The Pi path is ``<state-dir>/jobs.sqlite3``. The Mac dev server and the CLI use ``:memory:``.
``delete`` scrubs the file the same way the memory store does. ``atlas-hostd`` opens none.
"""

from __future__ import annotations

import logging
import sqlite3
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, tzinfo
from pathlib import Path
from typing import Any, Final, Literal

from atlas.jobs.parse import MAX_PROMPT, MIN_PROMPT, JobDraft, news_tickers
from atlas.jobs.schedule import GRACE_MS, Recurrence, next_run_at, to_ms

log = logging.getLogger("atlas.jobs")

JOBS_DB_NAME: Final = "jobs.sqlite3"
MAX_ACTIVE: Final = 20
MAX_JOBS: Final = 30
MAX_LIST: Final = 30

Status = Literal["pending", "active", "paused", "done"]
Kind = Literal["reminder", "briefing", "news"]
STATUSES: Final = frozenset({"pending", "active", "paused", "done"})

_TABLE: Final = """
CREATE TABLE {name} (
    id INTEGER PRIMARY KEY,
    kind TEXT NOT NULL CHECK (kind IN ('reminder', 'briefing', 'news')),
    title TEXT NOT NULL,
    prompt TEXT NOT NULL,
    recurrence TEXT NOT NULL CHECK (recurrence IN ('once', 'daily', 'weekdays', 'weekly')),
    hour INTEGER NOT NULL,
    minute INTEGER NOT NULL,
    weekday INTEGER,
    next_run_at_ms INTEGER NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('pending', 'active', 'paused', 'done')),
    needs_model INTEGER NOT NULL,
    skill_id TEXT,
    last_run_at_ms INTEGER,
    last_status TEXT,
    last_result TEXT,
    created_at_ms INTEGER NOT NULL,
    updated_at_ms INTEGER NOT NULL,
    tickers TEXT
)
"""
_COLUMNS: Final = (
    "id, kind, title, prompt, recurrence, hour, minute, weekday, next_run_at_ms, status, "
    "needs_model, skill_id, last_run_at_ms, last_status, last_result, created_at_ms, updated_at_ms"
)


def jobs_path_for(memory_path: Path | str) -> str:
    """``:memory:`` stays in RAM. A memory file puts ``jobs.sqlite3`` in the same directory."""
    if str(memory_path) == ":memory:":
        return ":memory:"
    return str(Path(memory_path).parent / JOBS_DB_NAME)


@dataclass(frozen=True, slots=True)
class Job:
    job_id: int
    kind: Kind
    title: str
    prompt: str
    recurrence: Recurrence
    hour: int
    minute: int
    weekday: int | None
    next_run_at_ms: int
    status: Status
    needs_model: bool
    skill_id: str | None
    last_run_at_ms: int | None
    last_status: str | None
    last_result: str | None
    created_at_ms: int
    updated_at_ms: int
    tickers: tuple[str, ...] = ()  # a news job's, checked by the parser

    @property
    def resource_id(self) -> str:
        return f"job:row/{self.job_id}"


def job_payload(job: Job) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "id": job.resource_id,
        "kind": job.kind,
        "title": job.title,
        "prompt": job.prompt,
        "recurrence": job.recurrence,
        "hour": job.hour,
        "minute": job.minute,
        "next_run_at": job.next_run_at_ms,
        "status": job.status,
        "needs_model": job.needs_model,
        "created_at": job.created_at_ms,
        "updated_at": job.updated_at_ms,
    }
    if job.kind == "news":
        payload["tickers"] = list(job.tickers)
    if job.weekday is not None:
        payload["weekday"] = job.weekday
    if job.skill_id:
        payload["skill_id"] = job.skill_id
    if job.last_run_at_ms is not None:
        payload["last_run_at"] = job.last_run_at_ms
    if job.last_status:
        payload["last_status"] = job.last_status
    if job.last_result:
        payload["last_result"] = job.last_result
    return payload


class JobStore:
    def __init__(self, path: Path | str, clock_ms: Callable[[], int], tz: tzinfo | None = None) -> None:
        self._clock = clock_ms
        self._tz = tz
        self._file = str(path) != ":memory:"
        if self._file:
            Path(path).parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        self._db = sqlite3.connect(str(path))
        self._db.execute("PRAGMA journal_mode=WAL" if self._file else "PRAGMA journal_mode=MEMORY")
        self._db.execute("PRAGMA synchronous=FULL")
        self._db.execute("PRAGMA secure_delete=ON")
        if self._file:
            Path(path).chmod(0o600)
        self._create_or_upgrade()

    def _create_or_upgrade(self) -> None:
        """Before 1.25.0 the table's CHECK allowed only reminders and briefings, and SQLite cannot change a CHECK.

        The table is rebuilt in one transaction, so a crash leaves either the old table or the new one, with every row.
        """
        cols = {row[1] for row in self._db.execute("PRAGMA table_info(jobs)")}
        if "tickers" in cols:
            return
        self._db.execute("BEGIN IMMEDIATE")
        try:
            if cols:
                before = self.count()
                self._db.execute(_TABLE.format(name="jobs_new"))
                self._db.execute(f"INSERT INTO jobs_new({_COLUMNS}) SELECT {_COLUMNS} FROM jobs")  # noqa: S608
                self._db.execute("DROP TABLE jobs")
                self._db.execute("ALTER TABLE jobs_new RENAME TO jobs")
                if self.count() != before:
                    raise sqlite3.IntegrityError("jobs lost in the upgrade")
                log.info("jobs: table upgraded, %d kept", before)
            else:
                self._db.execute(_TABLE.format(name="jobs"))
        except BaseException:
            self._db.rollback()
            raise
        self._db.commit()

    def close(self) -> None:
        self._db.close()

    def count(self) -> int:
        row = self._db.execute("SELECT COUNT(*) FROM jobs").fetchone()
        return int(row[0]) if row else 0

    def active_count(self) -> int:
        row = self._db.execute("SELECT COUNT(*) FROM jobs WHERE status = 'active'").fetchone()
        return int(row[0]) if row else 0

    def pending_count(self) -> int:
        row = self._db.execute("SELECT COUNT(*) FROM jobs WHERE status = 'pending'").fetchone()
        return int(row[0]) if row else 0

    def insert_pending(self, draft: JobDraft) -> Job | None:
        if self.count() >= MAX_JOBS:
            return None
        prompt = " ".join(draft.prompt.split()).strip()
        title = " ".join(draft.title.split()).strip() or prompt
        if not MIN_PROMPT <= len(prompt) <= MAX_PROMPT or "$" in prompt or "$" in title:
            return None
        now = self._clock()
        with self._db:
            cur = self._db.execute(
                "INSERT INTO jobs(kind, title, prompt, recurrence, hour, minute, weekday, next_run_at_ms, "
                "status, needs_model, skill_id, last_run_at_ms, last_status, last_result, created_at_ms, updated_at_ms, tickers) "
                "VALUES (?,?,?,?,?,?,?,?, 'pending', ?, NULL, NULL, NULL, NULL, ?, ?, ?)",
                (
                    draft.kind,
                    title[:MAX_PROMPT],
                    prompt,
                    draft.recurrence,
                    draft.hour,
                    draft.minute,
                    draft.weekday,
                    draft.next_run_at_ms,
                    1 if draft.needs_model else 0,
                    now,
                    now,
                    ",".join(draft.tickers) or None,
                ),
            )
        job_id = int(cur.lastrowid or 0)
        return self.get(job_id)

    def get(self, job_id: int) -> Job | None:
        cur = self._db.execute(
            f"SELECT {_COLUMNS}, tickers "  # noqa: S608
            "FROM jobs WHERE id = ?",
            (job_id,),
        )
        row = cur.fetchone()
        return None if row is None else self._row(row)

    def list_jobs(self) -> tuple[list[Job], bool]:
        cur = self._db.execute(
            f"SELECT {_COLUMNS}, tickers "  # noqa: S608
            "FROM jobs ORDER BY CASE status WHEN 'pending' THEN 0 WHEN 'active' THEN 1 WHEN 'paused' THEN 2 "
            "ELSE 3 END, next_run_at_ms ASC, id ASC"
        )
        rows = [self._row(r) for r in cur.fetchall()]
        truncated = len(rows) > MAX_LIST
        return rows[:MAX_LIST], truncated

    def due(self, now_ms: int) -> list[Job]:
        jobs, _ = self.list_jobs()
        return [job for job in jobs if job.status == "active" and job.next_run_at_ms <= now_ms]

    def approve(self, job_id: int) -> Job | None:
        job = self.get(job_id)
        if job is None or job.status != "pending":
            return None
        if self.active_count() >= MAX_ACTIVE:
            return None
        self._recompute_next(job)
        return self._set_status(job_id, "active")

    def pause(self, job_id: int, paused: bool) -> Job | None:
        job = self.get(job_id)
        if job is None or job.status not in ("active", "paused"):
            return None
        if paused:
            return self._set_status(job_id, "paused")
        if job.status == "paused" and self.active_count() >= MAX_ACTIVE:
            return None
        return self._set_status(job_id, "active")

    def edit(self, job_id: int, fields: Mapping[str, Any]) -> Job | None:
        job = self.get(job_id)
        if job is None or job.status == "done":
            return None
        title = job.title
        prompt = job.prompt
        hour = job.hour
        minute = job.minute
        skill_id = job.skill_id
        if "title" in fields:
            if not isinstance(fields["title"], str):
                return None
            title = " ".join(fields["title"].split()).strip()
        if "prompt" in fields:
            if not isinstance(fields["prompt"], str):
                return None
            prompt = " ".join(fields["prompt"].split()).strip()
        if "hour" in fields:
            if not isinstance(fields["hour"], int) or isinstance(fields["hour"], bool) or not 0 <= fields["hour"] <= 23:
                return None
            hour = fields["hour"]
        if "minute" in fields:
            if (
                not isinstance(fields["minute"], int)
                or isinstance(fields["minute"], bool)
                or not 0 <= fields["minute"] <= 59
            ):
                return None
            minute = fields["minute"]
        if "skill_id" in fields:
            value = fields["skill_id"]
            if value is None or value == "":
                skill_id = None
            elif isinstance(value, str) and value.startswith("skill:row/"):
                skill_id = value
            else:
                return None
        if not MIN_PROMPT <= len(prompt) <= MAX_PROMPT or not title or "$" in prompt or "$" in title:
            return None
        tickers = job.tickers
        if job.kind == "news":
            if skill_id is not None:
                return None
            if "prompt" in fields:
                parsed = news_tickers(prompt)  # the words decide what is posted, so they must still say it
                if parsed is None:
                    return None
                tickers = parsed
                title = f"News: {', '.join(tickers)}"
        now = self._clock()
        next_ms = job.next_run_at_ms
        if hour != job.hour or minute != job.minute:
            next_ms = self._next_after(job, hour=hour, minute=minute)
        with self._db:
            self._db.execute(
                "UPDATE jobs SET title = ?, prompt = ?, hour = ?, minute = ?, skill_id = ?, "
                "next_run_at_ms = ?, updated_at_ms = ?, tickers = ? WHERE id = ?",
                (
                    title[:MAX_PROMPT],
                    prompt,
                    hour,
                    minute,
                    skill_id,
                    next_ms,
                    now,
                    ",".join(tickers) or None,
                    job_id,
                ),
            )
        return self.get(job_id)

    def _local_now(self) -> datetime:
        stamp = datetime.fromtimestamp(self._clock() / 1000, tz=self._tz) if self._tz is not None else None
        if stamp is None:
            return datetime.fromtimestamp(self._clock() / 1000).astimezone()
        return stamp

    def _next_after(self, job: Job, *, hour: int | None = None, minute: int | None = None) -> int:
        """Keep a still-future slot (a tomorrow reminder) and only move the clock time."""
        stamp = self._local_now()
        use_hour = job.hour if hour is None else hour
        use_minute = job.minute if minute is None else minute
        existing = datetime.fromtimestamp(job.next_run_at_ms / 1000, tz=stamp.tzinfo)
        candidate = existing.replace(hour=use_hour, minute=use_minute, second=0, microsecond=0)
        if candidate > stamp:
            return to_ms(candidate)
        return to_ms(
            next_run_at(
                stamp,
                recurrence=job.recurrence,
                hour=use_hour,
                minute=use_minute,
                weekday=job.weekday,
            )
        )

    def _recompute_next(self, job: Job) -> None:
        next_ms = self._next_after(job)
        with self._db:
            self._db.execute("UPDATE jobs SET next_run_at_ms = ? WHERE id = ?", (next_ms, job.job_id))

    def mark_run(
        self,
        job_id: int,
        *,
        now_ms: int,
        status: str,
        result: str,
        next_run_at_ms: int | None,
        done: bool,
    ) -> None:
        clipped = " ".join(result.split())[:MAX_PROMPT]
        with self._db:
            if done:
                self._db.execute(
                    "UPDATE jobs SET last_run_at_ms = ?, last_status = ?, last_result = ?, status = 'done', "
                    "updated_at_ms = ? WHERE id = ?",
                    (now_ms, status, clipped, now_ms, job_id),
                )
            else:
                self._db.execute(
                    "UPDATE jobs SET last_run_at_ms = ?, last_status = ?, last_result = ?, next_run_at_ms = ?, "
                    "updated_at_ms = ? WHERE id = ?",
                    (now_ms, status, clipped, next_run_at_ms, now_ms, job_id),
                )

    def catch_up(self, now_ms: int) -> list[Job]:
        """One-shots missed beyond the grace window become done. Returns those missed jobs."""
        missed: list[Job] = []
        jobs, _ = self.list_jobs()
        for job in jobs:
            if job.status != "active" or job.recurrence != "once":
                continue
            if job.next_run_at_ms + GRACE_MS < now_ms:
                self.mark_run(
                    job.job_id,
                    now_ms=now_ms,
                    status="missed",
                    result="Missed while ATLAS was down.",
                    next_run_at_ms=None,
                    done=True,
                )
                missed.append(job)
        return missed

    def delete(self, job_id: int) -> bool:
        with self._db:
            cur = self._db.execute("DELETE FROM jobs WHERE id = ?", (job_id,))
        if cur.rowcount:
            self._scrub()
            return True
        return False

    def _set_status(self, job_id: int, status: Status) -> Job | None:
        now = self._clock()
        with self._db:
            self._db.execute(
                "UPDATE jobs SET status = ?, updated_at_ms = ? WHERE id = ?",
                (status, now, job_id),
            )
        return self.get(job_id)

    def _scrub(self) -> None:
        if self._file:
            self._db.execute("PRAGMA wal_checkpoint(TRUNCATE)")

    @staticmethod
    def _row(r: tuple[Any, ...]) -> Job:
        return Job(
            job_id=int(r[0]),
            kind=r[1],
            title=r[2],
            prompt=r[3],
            recurrence=r[4],
            hour=int(r[5]),
            minute=int(r[6]),
            weekday=None if r[7] is None else int(r[7]),
            next_run_at_ms=int(r[8]),
            status=r[9],
            needs_model=bool(r[10]),
            skill_id=r[11],
            last_run_at_ms=None if r[12] is None else int(r[12]),
            last_status=r[13],
            last_result=r[14],
            created_at_ms=int(r[15]),
            updated_at_ms=int(r[16]),
            tickers=tuple(r[17].split(",")) if r[17] else (),
        )
