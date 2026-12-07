"""The research trail: what a research task did, step by step (events.v1 1.12.0 ``TrailEntry``).

The runner records an entry at each step; ``atlas-core`` keeps them (``TrailStore``) and answers the HUD's
``task.trail.get``. An entry holds the user's query, public page addresses without their query string or fragment,
counts, codes and timings. Never page text, quotes or model output: ``check_entry`` accepts only the closed set of
fields in the contract, each with its limit, so there is no field such text could be put into. Nothing here reaches
the planner.

Storage follows the research query log (PT-14): one JSONL file per UTC day in atlas-core's state directory, each
deleted after 30 days, at most 4 MiB per file; at most 200 entries per task (the first 199 and the last).
"""

from __future__ import annotations

import contextlib
import datetime as dt
import json
import logging
import os
import re
import threading
import time
from collections import OrderedDict
from collections.abc import Awaitable, Callable, Iterator, Mapping
from pathlib import Path
from typing import Any, Final
from urllib.parse import urlsplit

log = logging.getLogger("atlas.research.trail")

Json = dict[str, Any]
TrailFn = Callable[[Mapping[str, Any]], Awaitable[None]]

KINDS: Final = ("queued", "started", "search", "fetch", "skip", "checked", "summarized", "finished")
COUNT_KEYS: Final = ("claims", "verified", "sources", "statements", "linked")
MAX_ENTRIES: Final = 200
MAX_QUERY: Final = 200
MAX_URL: Final = 300
MAX_COUNT: Final = 10_000
RETENTION_DAYS: Final = 30
MAX_FILE_BYTES: Final = 4 * 1024 * 1024
FILE_NAME: Final = "research-trail.jsonl"
_CACHED_TASKS: Final = 256

_ID: Final = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}$")
_CODE: Final = re.compile(r"^[A-Z][A-Z0-9_]{1,47}$")
_URL: Final = re.compile(r"^https?://[^\s?#]+$")
_SOURCE_ID: Final = re.compile(r"^src-[0-9]{1,3}$")
_ARCHIVE: Final = re.compile(r"^" + re.escape(FILE_NAME) + r"\.(\d{4}-\d{2}-\d{2})(?:\.(\d+))?$")


class TrailError(ValueError):
    """An entry that isn't a valid ``TrailEntry``. The message names the field, never its value."""


def trail_url(url: str) -> str | None:
    """Scheme, host and path of a fetched page: the query string and fragment are dropped. None if unusable."""
    try:
        parts = urlsplit(url.strip())
    except ValueError:
        return None
    if parts.scheme not in ("http", "https") or not parts.netloc:
        return None
    out = f"{parts.scheme}://{parts.netloc}{parts.path}"
    if len(out) > MAX_URL:
        out = out[:MAX_URL]
    return out if _URL.match(out) else None


def _int(value: Any, name: str, *, low: int = 0, high: int | None = None) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < low or (high is not None and value > high):
        raise TrailError(name)
    return value


def check_entry(entry: Any) -> Json:
    """A copy of ``entry`` if it is a valid ``TrailEntry`` (events.v1 1.12.0), else ``TrailError``."""
    if not isinstance(entry, Mapping):
        raise TrailError("entry")
    out: Json = {"at": _int(entry.get("at"), "at"), "step": _int(entry.get("step"), "step")}
    kind = entry.get("kind")
    if kind not in KINDS:
        raise TrailError("kind")
    out["kind"] = kind
    for key, value in entry.items():
        if key in ("at", "step", "kind"):
            continue
        if key == "query":
            if not isinstance(value, str) or not 1 <= len(value) <= MAX_QUERY:
                raise TrailError(key)
        elif key == "url":
            if not isinstance(value, str) or len(value) > MAX_URL or not _URL.match(value):
                raise TrailError(key)
        elif key == "source_id":
            if not isinstance(value, str) or not _SOURCE_ID.match(value):
                raise TrailError(key)
        elif key == "code":
            if not isinstance(value, str) or not _CODE.match(value):
                raise TrailError(key)
        elif key == "hits":
            _int(value, key, high=1000)
        elif key in ("bytes", "ms"):
            _int(value, key)
        elif key == "http_status":
            _int(value, key, low=100, high=599)
        elif key in ("unattended", "fallback"):
            if not isinstance(value, bool):
                raise TrailError(key)
        elif key == "counts":
            if not isinstance(value, Mapping) or not set(value) <= set(COUNT_KEYS):
                raise TrailError(key)
            value = {k: _int(v, f"counts.{k}", high=MAX_COUNT) for k, v in value.items()}
        else:
            raise TrailError(key)
        out[key] = value
    return out


class TrailStore:
    """Trails kept by atlas-core: append from the runner or ``research.trail``, read for ``task.trail.get``.

    Thread-safe. Recent tasks are held in memory; an older one (after a restart) is read back from the files.
    """

    def __init__(
        self,
        directory: Path,
        *,
        wall_clock: Callable[[], float] = time.time,
        retention_days: int = RETENTION_DAYS,
        max_file_bytes: int = MAX_FILE_BYTES,
    ) -> None:
        self.directory = directory
        self.path = directory / FILE_NAME
        self._wall = wall_clock
        self._retention_days = retention_days
        self._max_file_bytes = max_file_bytes
        self._lock = threading.Lock()
        self._recent: OrderedDict[str, tuple[list[Json], bool]] = OrderedDict()
        self._file_day: str | None = None  # the UTC day the current file belongs to
        directory.mkdir(parents=True, exist_ok=True)
        with contextlib.suppress(FileNotFoundError):
            self._file_day = self._day(self.path.stat().st_mtime)
        with self._lock:
            self._rotate()

    # --- writing ---

    def append(self, task_id: str, entry: Mapping[str, Any]) -> bool:
        """Keep one entry. False if the task already has its 200 (the final entry always takes the last place)."""
        if not _ID.match(task_id):
            raise TrailError("task_id")
        checked = check_entry(entry)
        with self._lock:
            entries, truncated = self._load(task_id)
            if len(entries) >= MAX_ENTRIES - 1 and checked["kind"] != "finished":
                if not truncated:
                    self._write({"task_id": task_id, "truncated": True})
                    self._remember(task_id, entries, True)
                return False
            if len(entries) >= MAX_ENTRIES:
                return False
            self._write({"task_id": task_id, "entry": checked})
            self._remember(task_id, [*entries, checked], truncated)
            return True

    def _write(self, line: Json) -> None:
        self._rotate()
        raw = json.dumps(line, separators=(",", ":"), ensure_ascii=False) + "\n"
        fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        try:
            os.write(fd, raw.encode("utf-8"))
        finally:
            os.close(fd)

    def _rotate(self) -> None:
        """Start a new file on a new UTC day or when this one is full, and delete files past the retention."""
        today = self._day(self._wall())
        try:
            size = self.path.stat().st_size
        except FileNotFoundError:
            self._file_day = today
        else:
            day = self._file_day or today
            if day != today or size >= self._max_file_bytes:
                target = self.directory / f"{FILE_NAME}.{day}"
                n = 1
                while target.exists():
                    target = self.directory / f"{FILE_NAME}.{day}.{n}"
                    n += 1
                self.path.rename(target)
                self._file_day = today
        cutoff = self._day(self._wall() - self._retention_days * 86_400)
        for old in self.directory.iterdir():
            m = _ARCHIVE.match(old.name)
            if m and m.group(1) < cutoff:
                with contextlib.suppress(OSError):
                    old.unlink()

    @staticmethod
    def _day(ts: float) -> str:
        return dt.datetime.fromtimestamp(ts, dt.UTC).strftime("%Y-%m-%d")

    # --- reading ---

    def get(self, task_id: str) -> tuple[list[Json], bool] | None:
        """The task's entries (oldest first) and whether some were dropped, or None if there is no trail."""
        if not _ID.match(task_id):
            return None
        with self._lock:
            entries, truncated = self._load(task_id)
        if not entries:
            return None
        return [dict(e) for e in entries], truncated

    def _load(self, task_id: str) -> tuple[list[Json], bool]:
        if task_id in self._recent:
            self._recent.move_to_end(task_id)
            return self._recent[task_id]
        entries: list[Json] = []
        truncated = False
        for line in self._lines(task_id):
            if line.get("truncated") is True:
                truncated = True
            elif isinstance(line.get("entry"), Mapping):
                try:
                    entries.append(check_entry(line["entry"]))
                except TrailError:
                    continue  # a damaged line is skipped, never shown
        entries = entries[:MAX_ENTRIES]
        self._remember(task_id, entries, truncated)
        return entries, truncated

    def _lines(self, task_id: str) -> Iterator[Json]:
        """Lines for ``task_id`` from every kept file, oldest file first (a task can span midnight)."""
        files = sorted((p for p in self.directory.iterdir() if _ARCHIVE.match(p.name)), key=_archive_order)
        if self.path.exists():
            files.append(self.path)
        needle = json.dumps(task_id)
        for path in files:
            try:
                with path.open(encoding="utf-8") as fh:
                    for raw in fh:
                        if needle not in raw:
                            continue
                        try:
                            line = json.loads(raw)
                        except ValueError:
                            continue
                        if isinstance(line, dict) and line.get("task_id") == task_id:
                            yield line
            except OSError:
                continue

    def _remember(self, task_id: str, entries: list[Json], truncated: bool) -> None:
        self._recent[task_id] = (entries, truncated)
        self._recent.move_to_end(task_id)
        while len(self._recent) > _CACHED_TASKS:
            self._recent.popitem(last=False)


def _archive_order(path: Path) -> tuple[str, int]:
    """Oldest first: by day, then by the number a full file got that day (``.2`` before ``.10``)."""
    m = _ARCHIVE.match(path.name)
    return (m.group(1), int(m.group(2) or 0)) if m else ("", 0)


async def record(trail: TrailFn | None, entry: Mapping[str, Any]) -> None:
    """Send one entry; a trail that fails never stops the research it describes."""
    if trail is None:
        return
    try:
        await trail(entry)
    except Exception as exc:
        log.warning("research trail entry dropped: %s", type(exc).__name__)
