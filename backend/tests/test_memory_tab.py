"""The Memory tab's core side (proposal 2026-12-10-memory-tab): list, pin, edit, forget, settings, wipe.

events.v1 1.15.0. The core handlers are called directly here; atlas-ui's checks are in test_memory_tab_ui.py.
"""

from __future__ import annotations

import asyncio
import stat
from pathlib import Path
from typing import Any

import pytest

from atlas.core.control import UI_OPS, SameUserPeers, _Refuse
from atlas.core.fake_llm import ScriptedBackend, text_turn
from atlas.core.taint import Provenance, Source, SourceKind, TaintedStr
from atlas.memory.extract import learn_from_utterance
from atlas.memory.settings import SETTINGS_NAME, MemorySettings, load_settings, save_settings
from atlas.memory.store import DAY_MS, DEFAULT_TTL_MS, MemoryStore
from atlas.ui_server.dev import build_core
from tests.core_support import Harness

_EMAIL = Provenance.of(Source(SourceKind.EMAIL, "gmail:msg/m1", 1))


class Clock:
    def __init__(self, now: int = 1_000_000) -> None:
        self.now = now

    def __call__(self) -> int:
        return self.now


def test_list_orders_pinned_first_then_newest_and_caps() -> None:
    clock = Clock()
    mem = MemoryStore(":memory:", clock)
    old = mem.remember_user_fact("learned one", utterance_id="u1")
    clock.now += 10
    pinned = mem.remember_user_fact("kept one", utterance_id="u2", pinned=True)
    clock.now += 10
    new = mem.remember_user_fact("learned two", utterance_id="u3")
    rows, truncated = mem.list_rows()
    assert [r.row_id for r in rows] == [pinned, new, old] and not truncated
    rows, truncated = mem.list_rows(limit=2)
    assert len(rows) == 2 and truncated
    clock.now += DEFAULT_TTL_MS + 1  # the unpinned rows expire and are not listed
    assert [r.row_id for r in mem.list_rows()[0]] == [pinned]


def test_pin_and_unpin_move_the_expiry_with_the_flag(tmp_path: Path) -> None:
    clock = Clock()
    db = tmp_path / "memory.sqlite3"
    mem = MemoryStore(db, clock)
    row = mem.remember_user_fact("I take the 7:40 train", utterance_id="u1")
    assert mem.set_pinned(row, True, ttl_ms=DEFAULT_TTL_MS) == "ok"
    clock.now += DEFAULT_TTL_MS + 1
    assert mem.purge_expired() == 0  # pinned: kept past the old deadline
    assert mem.set_pinned(row, False, ttl_ms=7 * DAY_MS) == "ok"
    listed = mem.list_rows()[0][0]
    assert not listed.pinned and listed.expires_at_ms == clock.now + 7 * DAY_MS
    clock.now += 7 * DAY_MS + 1
    assert mem.purge_expired() == 1
    mem.close()
    assert b"7:40 train" not in db.read_bytes()  # PT-12: gone from the file, not only the list


def test_tainted_rows_can_be_forgotten_not_pinned_or_edited() -> None:
    mem = MemoryStore(":memory:", Clock())
    row = mem.remember_tainted(TaintedStr("his new address is eve@example.com", _EMAIL))
    assert mem.set_pinned(row, True, ttl_ms=DEFAULT_TTL_MS) == "tainted"
    assert mem.edit_trusted(row, "fine", utterance_id="e", ttl_ms=DEFAULT_TTL_MS) == "tainted"
    assert mem.list_rows()[0][0].tainted
    assert mem.forget(row)
    assert mem.set_pinned(row, True, ttl_ms=DEFAULT_TTL_MS) == "unknown"


def test_edit_keeps_pinned_and_removes_the_old_text(tmp_path: Path) -> None:
    clock = Clock()
    db = tmp_path / "memory.sqlite3"
    mem = MemoryStore(db, clock)
    kept = mem.remember_user_fact("my sister is called Dnaa", utterance_id="u1", pinned=True)
    learned = mem.remember_user_fact("I like tae", utterance_id="u2")
    clock.now += 1_000
    assert mem.edit_trusted(kept, "my sister is called Dana", utterance_id="e1", ttl_ms=DEFAULT_TTL_MS) == "ok"
    assert mem.edit_trusted(learned, "I like tea", utterance_id="e2", ttl_ms=7 * DAY_MS) == "ok"
    rows = {r.row_id: r for r in mem.list_rows()[0]}
    assert rows[kept].pinned and rows[kept].expires_at_ms is None and rows[kept].text == "my sister is called Dana"
    assert rows[learned].expires_at_ms == clock.now + 7 * DAY_MS
    assert [hit.text for hit in mem.search("Dana")] == ["my sister is called Dana"]
    assert mem.search("Dnaa") == []
    mem.close()
    raw = db.read_bytes()
    assert b"Dnaa" not in raw and b"tae" not in raw


def test_wipe_leaves_no_row_text_in_the_file(tmp_path: Path) -> None:
    db = tmp_path / "memory.sqlite3"
    mem = MemoryStore(db, Clock())
    mem.remember_user_fact("my sister is called Dana", utterance_id="u1", pinned=True)
    mem.remember_user_fact("I like chess", utterance_id="u2")
    mem.remember_tainted(TaintedStr("eve@example.com is his address", _EMAIL))
    assert mem.wipe() == 3
    assert mem.count() == 0 and mem.search("Dana") == []
    mem.close()
    raw = db.read_bytes()
    assert b"Dana" not in raw and b"chess" not in raw and b"eve@example.com" not in raw


def test_settings_load_save_and_fall_back(tmp_path: Path) -> None:
    assert load_settings(tmp_path) == MemorySettings()
    wanted = MemorySettings(
        inject=False, auto_extract=False, extracted_retention_days=90, episodes=True, episode_retention_days=7
    )
    save_settings(tmp_path, wanted)
    path = tmp_path / SETTINGS_NAME
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert load_settings(tmp_path) == wanted
    path.write_text('{"inject": "yes", "extracted_retention_days": 12, "auto_extract": false}', encoding="utf-8")
    assert load_settings(tmp_path) == MemorySettings(auto_extract=False)  # bad fields are their defaults
    path.write_text("not json", encoding="utf-8")
    assert load_settings(tmp_path) == MemorySettings()
    with pytest.raises(ValueError):
        MemorySettings().changed({"category": "fact"})
    with pytest.raises(ValueError):
        MemorySettings().changed({"extracted_retention_days": True})


def test_learning_uses_the_retention_setting() -> None:
    clock = Clock()
    mem = MemoryStore(":memory:", clock)
    assert learn_from_utterance(
        mem, "my name is Sam", utterance_id="u1", enabled=True, privacy=False, ttl_ms=7 * DAY_MS
    )
    row = mem.list_rows()[0][0]
    assert row.expires_at_ms == clock.now + 7 * DAY_MS


def test_inject_off_keeps_rows_but_not_in_the_planner() -> None:
    h = Harness(backend=ScriptedBackend([text_turn("Yes."), text_turn("Yes.")]))
    h.runtime.memory.remember_user_fact("my sister is called Dana", utterance_id="u1", pinned=True)
    h.runtime.orchestrator.inject_memory = False
    asyncio.run(h.run("who is my sister"))
    assert "my sister is called Dana" not in h.backend.calls[0].text()
    h.runtime.orchestrator.inject_memory = True
    asyncio.run(h.run("who is my sister"))
    assert "my sister is called Dana" in h.backend.calls[1].text()
    assert h.runtime.memory.count() == 1


def test_the_ops_are_open_to_atlas_ui() -> None:
    assert {"memory.list", "memory.forget", "memory.pin", "memory.edit", "memory.settings", "memory.wipe"} <= UI_OPS


def _refused(coro: Any) -> str:
    try:
        asyncio.run(coro)
    except _Refuse as refused:
        return refused.code
    raise AssertionError("not refused")


def test_core_handlers() -> None:
    core = build_core(peers=SameUserPeers())
    control, mem = core.control, core.runtime.memory
    kept = mem.remember_user_fact("my sister is called Dana", utterance_id="u1", pinned=True)
    learned = mem.remember_user_fact("I like tea", utterance_id="u2")
    tainted = mem.remember_tainted(TaintedStr("eve@example.com", _EMAIL))

    listed = asyncio.run(control._op_memory_list({}))
    assert [r["id"] for r in listed["rows"]] == [f"memory:row/{kept}", f"memory:row/{tainted}", f"memory:row/{learned}"]
    assert "expires_at" not in listed["rows"][0] and listed["rows"][1]["tainted"] is True
    assert listed["settings"] == {
        "inject": True,
        "auto_extract": True,
        "extracted_retention_days": 30,
        "episodes": False,
        "episode_retention_days": 30,
        "history_retention_days": 90,
        "auto_extract_mode": "review",
        "review_enabled": True,
        "review_quiet_hours": 2,
        "pending_retention_days": 30,
        "skill_stale_days": 30,
        "skill_archive_days": 60,
        "discord_reply_mode": "approve",
    }

    assert _refused(control._op_memory_forget({"row": "memory:row/999"})) == "UNKNOWN_MEMORY"
    for bad in ("row/1", "memory:row/x", "memory:row/-1", "memory:row/\u0661", 7):
        assert _refused(control._op_memory_forget({"row": bad})) == "INVALID_MESSAGE"
    assert _refused(control._op_memory_pin({"row": f"memory:row/{tainted}", "pinned": True})) == "INVALID_MESSAGE"
    assert _refused(control._op_memory_pin({"row": f"memory:row/{learned}", "pinned": "yes"})) == "INVALID_MESSAGE"
    assert asyncio.run(control._op_memory_pin({"row": f"memory:row/{learned}", "pinned": True})) == {"ok": True}

    for text in ("", "   ", "pay $AMOUNT", "x" * 501):
        assert _refused(control._op_memory_edit({"row": f"memory:row/{kept}", "text": text})) == "INVALID_MESSAGE"
    edited = control._op_memory_edit({"row": f"memory:row/{kept}", "text": "my  sister is\ncalled Dana Q"})
    assert asyncio.run(edited) == {"ok": True}
    assert any(ref.text == "my sister is called Dana Q" for ref in mem.trusted_refs())

    assert _refused(control._op_memory_settings({"id": 1, "op": "memory.settings", "episode_retention_days": 365})) == (
        "INVALID_MESSAGE"
    )
    changed = asyncio.run(control._op_memory_settings({"id": 1, "op": "memory.settings", "inject": False}))
    assert changed["settings"]["inject"] is False and core.runtime.orchestrator.inject_memory is False
    assert control._memory_settings_dir is None  # the dev core has no settings directory: RAM only

    assert asyncio.run(control._op_memory_forget({"row": f"memory:row/{tainted}"})) == {"ok": True}
    assert asyncio.run(control._op_memory_wipe({})) == {"ok": True, "count": 2}
    assert mem.count() == 0


def test_settings_change_is_saved_beside_the_pi_database(tmp_path: Path) -> None:
    core = build_core(peers=SameUserPeers())
    core.control._memory_settings_dir = tmp_path  # as service.build_control sets it on the Pi
    asyncio.run(core.control._op_memory_settings({"auto_extract": False, "extracted_retention_days": 7}))
    assert load_settings(tmp_path) == MemorySettings(auto_extract=False, extracted_retention_days=7)

    async def go() -> None:
        await core.control._run_text("my name is Sam")

    asyncio.run(go())
    assert all("Sam" not in ref.text for ref in core.runtime.memory.trusted_refs())  # learning is off now
