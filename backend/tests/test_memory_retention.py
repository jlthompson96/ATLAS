"""PT-12: retention and "forget" remove memory from the database files, not just from search.

Checked the way PLAN §8.2 asks: by reading the SQLite files' bytes (the card is not encrypted, §2.7).
Only fake values (CLAUDE.md)."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from atlas.core.taint import Provenance, Source, SourceKind, TaintedStr
from atlas.memory.retention import run_retention
from atlas.memory.store import DEFAULT_TTL_MS, MemoryStore

T0 = 1_795_900_000_000


def file_bytes(directory: Path) -> bytes:
    return b"".join(f.read_bytes() for f in sorted(directory.iterdir()) if f.is_file())


def leftovers(directory: Path, marker: str) -> list[str]:
    raw = file_bytes(directory)
    return [m for m in (marker, marker.lower(), marker.upper()) if m.encode() in raw]


@pytest.fixture
def clock() -> dict[str, int]:
    return {"now": T0}


def open_store(tmp_path: Path, clock: dict[str, int]) -> MemoryStore:
    return MemoryStore(tmp_path / "memory.sqlite3", lambda: clock["now"])


@pytest.mark.parametrize("secure_fts", [True, False])
def test_expired_rows_leave_no_trace_in_the_files(tmp_path: Path, clock: dict[str, int], secure_fts: bool) -> None:
    store = open_store(tmp_path, clock)
    if not secure_fts:
        store._fts_secure = False  # an SQLite without FTS5 secure-delete: optimize after deletes instead
    keep = store.remember_user_fact("Keepsake pinned fact", utterance_id="u0", pinned=True)
    store.remember_user_fact("Zebracorn private fact", utterance_id="u1")
    poison = TaintedStr("Quokkalyx tainted note", Provenance.of(Source(SourceKind.EMAIL, "gmail:msg/abc123", T0)))
    store.remember_tainted(poison)
    clock["now"] = T0 + DEFAULT_TTL_MS + 1
    assert store.purge_expired() == 2
    assert store.search("Zebracorn") == [] and store.search("Quokkalyx") == []
    assert [h.row_id for h in store.search("Keepsake")] == [keep]  # pinned: kept until deleted
    store.close()
    assert leftovers(tmp_path, "Zebracorn") == []
    assert leftovers(tmp_path, "Quokkalyx") == []
    assert leftovers(tmp_path, "Keepsake")  # the check can see text that is really there


def test_forget_removes_the_row_from_the_files_at_once(tmp_path: Path, clock: dict[str, int]) -> None:
    store = open_store(tmp_path, clock)
    row = store.remember_user_fact("Platypuzzle secret", utterance_id="u1", pinned=True)
    assert store.forget(row) is True
    assert leftovers(tmp_path, "Platypuzzle") == []  # while still open: WAL truncated too
    assert store.forget(row) is False
    store.close()
    assert leftovers(tmp_path, "Platypuzzle") == []


def test_the_retention_job_purges_at_start_and_stops_on_request(tmp_path: Path, clock: dict[str, int]) -> None:
    store = open_store(tmp_path, clock)
    store.remember_user_fact("Narwhalbit fact", utterance_id="u1", ttl_ms=1)
    clock["now"] += 10

    async def go() -> None:
        stop = asyncio.Event()
        job = asyncio.ensure_future(run_retention(store, stop, every_s=0.01))
        await asyncio.sleep(0.05)
        assert store.count() == 0
        stop.set()
        await asyncio.wait_for(job, 1)

    asyncio.run(go())
    store.close()
    assert leftovers(tmp_path, "Narwhalbit") == []


def test_the_retention_job_survives_a_failing_purge(tmp_path: Path, clock: dict[str, int]) -> None:
    store = open_store(tmp_path, clock)
    calls: list[int] = []

    def broken() -> int:
        calls.append(1)
        raise RuntimeError("database is locked")

    store.purge_expired = broken  # type: ignore[method-assign]

    async def go() -> None:
        stop = asyncio.Event()
        job = asyncio.ensure_future(run_retention(store, stop, every_s=0.01))
        await asyncio.sleep(0.05)
        stop.set()
        await asyncio.wait_for(job, 1)

    asyncio.run(go())
    assert len(calls) >= 2
