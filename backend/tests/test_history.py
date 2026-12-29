"""Conversation history: FTS store, retention, privacy skip, RAM-only default, planner tool."""

from __future__ import annotations

import asyncio
import io
from pathlib import Path

import pytest

from atlas.core.cli import main
from atlas.core.control import UI_OPS, SameUserPeers
from atlas.core.registry import interactive_registry, unattended_registry
from atlas.core.tools import Prepared, SearchHistory
from atlas.memory.history import HISTORY_DB_NAME, HistoryStore, history_path_for
from atlas.memory.settings import HISTORY_RETENTION_DAYS, MemorySettings
from atlas.memory.store import DAY_MS
from atlas.policy.engine import ArgTaint, Decision, Verdict
from atlas.ui_server.dev import build_core, dev_memory
from tests.core_support import Harness
from tests.test_review_core import _rc, run

T0 = 1_795_900_000_000


class Clock:
    def __init__(self) -> None:
        self.now = T0

    def __call__(self) -> int:
        return self.now


def _allow() -> Decision:
    return Decision(Verdict.ALLOW_READ, ("READ",))


def test_records_searches_and_prunes(tmp_path: Path) -> None:
    clock = Clock()
    store = HistoryStore(tmp_path / HISTORY_DB_NAME, clock)
    turn = store.record(
        "What about the car registration?",
        "You asked last week about the registration.",
        tainted=False,
        ttl_ms=90 * DAY_MS,
    )
    assert turn is not None
    hits = store.search("car registration")
    assert len(hits) == 1 and hits[0].turn.user_text.startswith("What about the car")
    clock.now += 91 * DAY_MS
    assert store.search("car") == []
    assert store.purge_expired() == 1
    store.close()
    raw = (tmp_path / HISTORY_DB_NAME).read_bytes()
    assert b"registration" not in raw


def test_privacy_mode_writes_nothing() -> None:
    store = HistoryStore(":memory:", Clock())
    assert store.record("secret plan", "I will not keep this.", tainted=False, ttl_ms=DAY_MS, privacy=True) is None
    assert store.count() == 0
    store.close()


def test_history_path_follows_memory_path(tmp_path: Path) -> None:
    assert history_path_for(":memory:") == ":memory:"
    assert history_path_for(tmp_path / "memory.sqlite3") == str(tmp_path / HISTORY_DB_NAME)


def test_cli_default_history_is_ram_and_writes_no_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    out = io.StringIO()
    assert main([], io.StringIO("hello there\n/quit\n"), out) == 0
    assert list(tmp_path.rglob(HISTORY_DB_NAME)) == []
    assert history_path_for(dev_memory()[0]) == ":memory:"


def test_control_skips_privacy_turns_and_records_ordinary_ones() -> None:
    async def go() -> None:
        core = build_core(peers=SameUserPeers())
        await core.control._run_text("remember that my sister is called Dana")
        assert core.runtime.history.count() == 1
        await core.control._run_text("the vault code is 9999", privacy=True)
        texts = [turn.user_text for turn in core.runtime.history.list_turns()[0]]
        assert "the vault code is 9999" not in texts
        assert core.runtime.history.count() == 1

    asyncio.run(go())


def test_search_history_tool_is_compact_and_hides_tainted_replies() -> None:
    h = Harness()
    h.runtime.history.record(
        "What did Dana write?",
        "Dana wrote about Saturday plans at the park.",
        tainted=True,
        ttl_ms=90 * DAY_MS,
    )
    tool = SearchHistory(h.runtime.history)
    out = run(tool.run({"query": "Dana Saturday"}, Prepared(ArgTaint()), _allow(), _rc(h)))
    rendered = " ".join(getattr(part, "text", getattr(part, "name", "")) for line in out.lines for part in line)
    assert "Saturday plans at the park" not in rendered
    assert "$HIST_" in rendered
    assert "What did Dana write?" in rendered
    miss = run(tool.run({"query": "zzzz unmatched"}, Prepared(ArgTaint()), _allow(), _rc(h)))
    miss_text = " ".join(getattr(part, "text", "") for line in miss.lines for part in line)
    assert "no matching history" in miss_text


def test_interactive_has_search_history_unattended_does_not() -> None:
    h = Harness()
    assert "search_history" in interactive_registry(h.runtime.deps).names()
    assert "search_history" not in unattended_registry(h.runtime.deps).names()
    assert {"history.search", "history.forget", "history.wipe"} <= UI_OPS


def test_history_retention_setting() -> None:
    assert 90 in HISTORY_RETENTION_DAYS
    assert MemorySettings().history_retention_days == 90
    assert MemorySettings().changed({"history_retention_days": 30}).history_retention_days == 30
