"""Episode notes (proposal 2026-12-10-memory, slice 3): off by default, the user's lines only, no wake, never
shown to the planner, dates only in the voice list."""

from __future__ import annotations

import asyncio
from pathlib import Path

from atlas.core.control import SameUserPeers
from atlas.core.fake_llm import ScriptedBackend, call_turn, text_turn
from atlas.core.prompt import EPISODE_SYSTEM, episode_messages
from atlas.core.taint import TaintedStr
from atlas.llm.interface import Role
from atlas.memory.commands import apply_memory_command
from atlas.memory.episodes import (
    MAX_LINES,
    QUIET_MS,
    STALE_MS,
    EpisodeBuffer,
    clean_note,
    local_day,
    write_episode,
)
from atlas.memory.export import render_markdown
from atlas.memory.settings import MemorySettings
from atlas.memory.store import DAY_MS, EPISODE, MemoryStore
from atlas.ui_server.dev import build_core
from tests.core_support import Harness

# 2026-12-10 15:00 UTC = 10:00 in New York.
T0 = 1_796_914_800_000
NOTE = "You asked about the train to Boston and said your sister Dana is visiting."
READY = {"llm": {"power": "up", "link": "up", "service": "ready", "model_loaded": "google/gemma-4-e4b"}}


class Clock:
    def __init__(self, now: int = T0) -> None:
        self.now = now

    def __call__(self) -> int:
        return self.now


def test_buffer_keeps_user_lines_and_knows_when_a_stretch_ended() -> None:
    b = EpisodeBuffer()
    assert not b.due(T0)
    assert b.add("  what time is the   train to Boston ", T0)
    assert not b.add("pay $AMOUNT", T0 + 1)  # a variable reference is never kept
    assert not b.add("   ", T0 + 2)
    assert b.lines == [(T0, "what time is the train to Boston")]
    assert b.last_turn_ms == T0 + 2  # every turn keeps the stretch open, kept or not
    assert not b.due(T0 + 2 + QUIET_MS - 1)
    assert b.due(T0 + 2 + QUIET_MS)
    b.last_turn_ms = T0 + 10 * 3600 * 1000  # still talking at 20:00 New York...
    assert not b.due(T0 + 10 * 3600 * 1000 + 1)
    assert b.due(T0 + 15 * 3600 * 1000)  # ...but 01:00 is a new day there
    assert b.stale(T0 + STALE_MS) and not b.stale(T0 + STALE_MS - 1)
    for i in range(MAX_LINES + 5):
        b.add(f"line {i}", T0 + i)
    assert len(b.lines) == MAX_LINES and b.lines[-1][1] == f"line {MAX_LINES + 4}"


def test_local_day_is_new_york() -> None:
    assert local_day(T0) == "2026-12-10"
    assert local_day(T0 + 14 * 3600 * 1000) == "2026-12-11"  # 05:00 UTC on the 11th is 00:00 in New York


def test_the_prompt_holds_only_the_user_lines() -> None:
    messages = episode_messages(["what time is the train", "my sister Dana is visiting"])
    assert [m.role for m in messages] == [Role.SYSTEM, Role.USER]
    assert messages[0].content == EPISODE_SYSTEM
    assert messages[1].content == "- what time is the train\n- my sister Dana is visiting"


def test_clean_note_strips_control_characters_and_caps() -> None:
    assert clean_note("  You asked\u0007 about\n\nthe train. ") == "You asked about the train."
    assert clean_note("\u0000 \n") is None
    capped = clean_note("x" * 900)
    assert capped is not None and len(capped) == 500 and capped.endswith("...")


def test_write_episode_stores_a_note_the_planner_never_sees() -> None:
    clock = Clock()
    mem = MemoryStore(":memory:", clock)
    mem.remember_user_fact("my sister is called Dana", utterance_id="u1", pinned=True)
    buffer = EpisodeBuffer()
    buffer.add("my sister Dana is visiting", T0)
    llm = ScriptedBackend([text_turn(NOTE)])
    row = asyncio.run(write_episode(llm, mem, buffer, now_ms=T0 + QUIET_MS, ttl_ms=7 * DAY_MS))
    assert row is not None and buffer.lines == []
    assert llm.calls[0].tools is None
    assert "my sister Dana is visiting" in llm.calls[0].messages[1].content
    listed = {r.row_id: r for r in mem.list_rows()[0]}
    assert listed[row].category == EPISODE and listed[row].text == NOTE
    assert listed[row].expires_at_ms == clock.now + 7 * DAY_MS
    assert all(ref.row_id != row for ref in mem.trusted_refs())  # never injected
    assert all(hit.row_id != row for hit in mem.search("Boston train visiting"))  # never from search_memory
    assert mem.set_pinned(row, True, ttl_ms=DAY_MS) == "episode"
    assert mem.edit_trusted(row, "changed", utterance_id="e", ttl_ms=DAY_MS) == "episode"
    assert mem.forget_containing("train to Boston") == 0  # voice forget is for facts
    assert mem.forget(row)


def test_a_tool_call_or_an_error_writes_nothing_and_keeps_the_stretch() -> None:
    mem = MemoryStore(":memory:", Clock())
    buffer = EpisodeBuffer()
    buffer.add("what's on my calendar", T0)
    tool = ScriptedBackend([call_turn(("search_memory", {"query": "x"}))])
    assert asyncio.run(write_episode(tool, mem, buffer, now_ms=T0, ttl_ms=DAY_MS)) is None
    empty = ScriptedBackend([text_turn("   ")])
    assert asyncio.run(write_episode(empty, mem, buffer, now_ms=T0, ttl_ms=DAY_MS)) is None
    assert mem.count() == 0 and len(buffer.lines) == 1


def test_the_voice_list_names_note_dates_never_the_paragraph() -> None:
    clock = Clock()
    mem = MemoryStore(":memory:", clock)
    mem.remember_episode(NOTE, day="2026-12-10", ttl_ms=30 * DAY_MS)
    alone = apply_memory_command(mem, "what do you remember", persona="jarvis", utterance_id="u1")
    assert (
        alone
        == "I don't remember any facts yet, sir. I also have notes from December 10. They're in Settings, under Memory."
    )
    mem.remember_user_fact("my sister is called Dana", utterance_id="u2", pinned=True)
    clock.now += DAY_MS // 2 + 14 * 3600 * 1000  # the next New York day
    mem.remember_episode("You asked about chess.", day="2026-12-11", ttl_ms=DAY_MS)
    both = apply_memory_command(mem, "what do you remember", persona="plain", utterance_id="u3")
    assert both == (
        "I remember this. my sister is called Dana. I also have notes from December 11 and December 10. "
        "They're in Settings, under Memory."
    )
    assert "Boston" not in both and "chess" not in both
    topic = apply_memory_command(mem, "what do you remember about Dana", persona="plain", utterance_id="u4")
    assert topic is not None and "notes" not in topic


def test_export_puts_notes_last_and_only_when_there_are_any() -> None:
    mem = MemoryStore(":memory:", Clock())
    mem.remember_user_fact("my sister is called Dana", utterance_id="u1", pinned=True)
    now, rows = mem.export_snapshot()
    assert "## Notes" not in render_markdown(rows, now_ms=now).markdown
    mem.remember_episode("# You asked about the train.", day="2026-12-10", ttl_ms=DAY_MS)
    now, rows = mem.export_snapshot()
    doc = render_markdown(rows, now_ms=now).markdown
    assert doc.index("## Untrusted") < doc.index("## Notes")
    assert "> # You asked about the train." in doc  # a blockquote, not a heading


def test_an_old_database_gains_the_category_column(tmp_path: Path) -> None:
    import sqlite3

    db = tmp_path / "memory.sqlite3"
    con = sqlite3.connect(db)
    con.execute(
        "CREATE TABLE memories (id INTEGER PRIMARY KEY, text TEXT NOT NULL, tainted INTEGER NOT NULL, "
        "sources TEXT NOT NULL, created_at INTEGER NOT NULL, expires_at INTEGER, pinned INTEGER NOT NULL DEFAULT 0)"
    )
    con.execute(
        "INSERT INTO memories (text, tainted, sources, created_at, expires_at, pinned) VALUES (?, 0, ?, ?, NULL, 1)",
        ("my sister is called Dana", '[["user","utterance:u1",1]]', T0),
    )
    con.commit()
    con.close()
    mem = MemoryStore(db, Clock())
    assert [r.category for r in mem.list_rows()[0]] == ["fact"]
    assert [ref.text for ref in mem.trusted_refs()] == ["my sister is called Dana"]
    mem.close()


def _core(clock: Clock, backend: ScriptedBackend, *, episodes: bool = True):  # type: ignore[no-untyped-def]
    core = build_core(peers=SameUserPeers(), backend=backend, clock_ms=clock)
    core.control._memory_settings = MemorySettings(episodes=episodes, episode_retention_days=7)
    return core


def test_control_writes_one_note_after_a_quiet_stretch_without_waking() -> None:
    async def go() -> None:
        clock = Clock()
        core = _core(clock, ScriptedBackend([text_turn("Noted."), text_turn("Noted."), text_turn(NOTE)]))
        control = core.control
        await control._run_text("what time is the train to Boston")
        await control._run_text("my sister Dana is visiting", privacy=True)  # never collected in privacy mode
        await control._run_text("remember that I take the 7:40 train")  # a memory command is stored, not noted
        assert [line for _at, line in control._episodes.lines] == ["what time is the train to Boston"]
        clock.now += QUIET_MS
        assert await control.maybe_write_episode() is None  # the model is not known to be up: no wake, no note
        await core.hub.emit("host.status", {**_host(core), **READY})
        row = await control.maybe_write_episode()
        assert row is not None
        prompt = core.runtime.orchestrator.backend.calls[-1]  # type: ignore[attr-defined]
        assert prompt.messages[1].content == "- what time is the train to Boston"
        assert "Dana" not in prompt.messages[1].content and "7:40" not in prompt.messages[1].content
        assert await control.maybe_write_episode() is None  # one note per stretch

    asyncio.run(go())


def test_the_planner_never_sees_a_note() -> None:
    h = Harness(backend=ScriptedBackend([text_turn("Yes.")]))
    h.runtime.memory.remember_episode(NOTE, day="2026-12-10", ttl_ms=DAY_MS)
    h.runtime.memory.remember_tainted(TaintedStr("x", _email()))
    asyncio.run(h.run("what did I ask about Boston"))
    assert "Boston and said" not in h.backend.calls[0].text()


def test_notes_off_collects_nothing_and_turning_off_drops_the_stretch() -> None:
    async def go() -> None:
        clock = Clock()
        core = _core(clock, ScriptedBackend([text_turn("Noted."), text_turn("Noted.")]), episodes=False)
        await core.control._run_text("what time is the train to Boston")
        assert core.control._episodes.lines == []
        core.control._memory_settings = MemorySettings(episodes=True)
        await core.control._run_text("what time is the train to Boston")
        assert len(core.control._episodes.lines) == 1
        await core.control._op_memory_settings({"episodes": False})
        assert core.control._episodes.lines == []

    asyncio.run(go())


def test_a_stretch_the_model_was_never_up_for_is_dropped() -> None:
    async def go() -> None:
        clock = Clock()
        core = _core(clock, ScriptedBackend([text_turn("Noted.")]))
        await core.control._run_text("what time is the train to Boston")
        clock.now += STALE_MS
        assert await core.control.maybe_write_episode() is None
        assert core.control._episodes.lines == [] and core.runtime.memory.count() == 0

    asyncio.run(go())


def _host(core) -> dict[str, object]:  # type: ignore[no-untyped-def]
    return dict(core.hub.model.host)


def _email():  # type: ignore[no-untyped-def]
    from atlas.core.taint import Provenance, Source, SourceKind

    return Provenance.of(Source(SourceKind.EMAIL, "gmail:msg/m1", 1))
