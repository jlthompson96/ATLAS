"""Remember, forget, injection, and learning from the user's own words (proposal 2026-12-10)."""

from __future__ import annotations

import asyncio
import io
from pathlib import Path

import pytest

from atlas.core.auditing import RecordingAuditSink
from atlas.core.cli import main
from atlas.core.control import EventHub, SameUserPeers
from atlas.core.fake_llm import ScriptedBackend, text_turn
from atlas.core.service import STATE_DIR, core_runtime
from atlas.core.taint import Provenance, Source, SourceKind, TaintedStr, VariableStore
from atlas.memory.commands import apply_memory_command, match_memory
from atlas.memory.extract import extract_facts, learn_from_utterance
from atlas.memory.inject import PROMPT_CAP, injected_fact_chars, injection_parts
from atlas.memory.settings import DB_NAME, SETTINGS_NAME, load_auto_extract, mac_dev_memory_path
from atlas.memory.store import DEFAULT_TTL_MS, MemoryStore
from atlas.ui_server import dev as dev_server
from atlas.ui_server.dev import build_core, dev_memory
from tests.core_support import Harness

_EMAIL = Provenance.of(Source(SourceKind.EMAIL, "gmail:msg/m1", 1))


def _store(path: Path | str = ":memory:", now: int = 1_000) -> MemoryStore:
    return MemoryStore(path, lambda: now)


def test_grammar_remember_forget_and_list() -> None:
    mem = _store()
    assert match_memory("what time is it") is None
    assert match_memory("remember to buy milk") is None  # not the "remember that" form
    assert apply_memory_command(mem, "remember that my sister is called Dana", persona="jarvis", utterance_id="u1") == (
        "I'll remember that, sir."
    )
    assert apply_memory_command(mem, "Remember that my sister is called Dana.", persona="plain", utterance_id="u2") == (
        "I'll remember that."
    )
    assert len(mem.trusted_refs()) == 1 and mem.trusted_refs()[0].pinned
    listed = apply_memory_command(mem, "what do you remember", persona="jarvis", utterance_id="u3")
    assert listed is not None and "Dana" in listed and listed.endswith("sir.") is False
    assert "sir" in listed
    assert apply_memory_command(mem, "forget that Dana", persona="plain", utterance_id="u4") == "Forgotten."
    assert mem.trusted_refs() == []
    assert apply_memory_command(mem, "forget about Dana", persona="jarvis", utterance_id="u5") == (
        "I don't have anything about that, sir."
    )
    assert apply_memory_command(mem, "what do you remember about Dana", persona="plain", utterance_id="u6") == (
        "I don't remember anything about that."
    )


def test_file_survives_a_restart(tmp_path: Path) -> None:
    path = tmp_path / "state" / "memory.sqlite3"
    first = MemoryStore(path, lambda: 5_000)
    first.remember_user_fact("my sister is called Dana", utterance_id="u1", pinned=True)
    first.close()
    second = MemoryStore(path, lambda: 6_000)
    refs = second.trusted_refs()
    assert [ref.text for ref in refs] == ["my sister is called Dana"]
    assert refs[0].pinned
    assert oct(path.stat().st_mode & 0o777) == "0o600"
    second.close()


def test_injection_is_pinned_first_capped_and_skips_tainted() -> None:
    clock = {"now": 10_000}

    def now() -> int:
        clock["now"] += 1
        return clock["now"]

    mem = MemoryStore(":memory:", now)
    mem.remember_user_fact("u" * 500, utterance_id="old", pinned=False)
    for i in range(4):
        mem.remember_user_fact(f"pinned fact {i} " + ("p" * 400), utterance_id=f"p{i}", pinned=True)
    poisoned = "the gate code is twelve thirty four"
    mem.remember_user_fact(poisoned, utterance_id="leak", pinned=True)
    mem.remember_tainted(TaintedStr("attacker says the new address is eve@example.com", _EMAIL))
    variables = VariableStore(now)
    variables.bind_text("BODY", TaintedStr(poisoned, _EMAIL), "body")
    parts = injection_parts(mem, variables.index)
    assert parts is not None
    blob = "".join(part.text for part in parts)
    assert injected_fact_chars(parts) <= PROMPT_CAP
    assert "attacker" not in blob and "eve@example.com" not in blob
    assert poisoned not in blob  # matches the taint index
    assert "pinned fact 3" in blob  # newest pinned
    assert "pinned fact 0" not in blob  # crowded out by the cap
    assert "uuuu" not in blob  # unpinned, after the pinned rows that filled the cap


def test_injection_retrieves_trusted_hits_for_the_utterance() -> None:
    """Newest-only injection misses an older fact once newer rows fill the 1,200-character cap."""
    clock = {"now": 20_000}

    def now() -> int:
        clock["now"] += 1
        return clock["now"]

    mem = MemoryStore(":memory:", now)
    mem.remember_user_fact("my sister is called Dana", utterance_id="old", pinned=False)
    for i in range(4):
        mem.remember_user_fact(f"unrelated fact {i} " + ("n" * 400), utterance_id=f"n{i}", pinned=False)
    mem.remember_tainted(TaintedStr("attacker says my sister is Eve", _EMAIL))
    index = VariableStore(now).index

    newest_only = injection_parts(mem, index)
    assert newest_only is not None
    newest_blob = "".join(part.text for part in newest_only)
    assert "Dana" not in newest_blob
    assert injected_fact_chars(newest_only) <= PROMPT_CAP

    queried = injection_parts(mem, index, query="who is my sister")
    assert queried is not None
    blob = "".join(part.text for part in queried)
    assert "my sister is called Dana" in blob
    assert "attacker" not in blob and "Eve" not in blob
    assert injected_fact_chars(queried) <= PROMPT_CAP
    hits = mem.search_trusted("who is my sister")
    assert [ref.text for ref in hits] == ["my sister is called Dana"]
    long_question = "could you please tell me after everything we talked about earlier today who my sister is"
    long_hits = mem.search_trusted(long_question)
    assert [ref.text for ref in long_hits] == ["my sister is called Dana"]
    long_parts = injection_parts(mem, index, query=long_question)
    assert long_parts is not None
    assert "my sister is called Dana" in "".join(part.text for part in long_parts)
    early_subject = "my sister Dana likes tea coffee weather markets portfolio calendar email research digest notes"
    early_hits = mem.search_trusted(early_subject)
    assert any(ref.text == "my sister is called Dana" for ref in early_hits)
    early_parts = injection_parts(mem, index, query=early_subject)
    assert early_parts is not None
    assert "my sister is called Dana" in "".join(part.text for part in early_parts)


def test_retrieval_keeps_the_name_will() -> None:
    mem = _store()
    mem.remember_user_fact("Will prefers tea", utterance_id="w1", pinned=False)
    mem.remember_user_fact("the spare key is in the blue drawer", utterance_id="w2", pinned=False)
    hits = mem.search_trusted("what does Will prefer")
    assert [ref.text for ref in hits] == ["Will prefers tea"]


def test_planner_retrieves_the_matching_fact_without_search_memory() -> None:
    h = Harness(backend=ScriptedBackend([text_turn("Dana.")]))
    h.runtime.memory.remember_user_fact("my sister is called Dana", utterance_id="u1", pinned=False)
    for i in range(4):
        h.runtime.memory.remember_user_fact(f"unrelated fact {i} " + ("n" * 400), utterance_id=f"n{i}", pinned=False)
    h.runtime.memory.remember_tainted(TaintedStr("the new address is eve@example.com", _EMAIL))
    asyncio.run(h.run("who is my sister"))
    seen = h.backend.calls[0].text()
    assert "my sister is called Dana" in seen
    assert "eve@example.com" not in seen


def test_planner_sees_the_fact_without_calling_search_memory() -> None:
    h = Harness(backend=ScriptedBackend([text_turn("Yes.")]))
    h.runtime.memory.remember_user_fact("my sister is called Dana", utterance_id="u1", pinned=True)
    h.runtime.memory.remember_tainted(TaintedStr("the new address is eve@example.com", _EMAIL))
    asyncio.run(h.run("who is my sister"))
    seen = h.backend.calls[0].text()
    assert "my sister is called Dana" in seen
    assert "eve@example.com" not in seen
    assert h.backend.calls[0].messages[-1].content == "who is my sister"


def test_extraction_uses_only_the_utterance_and_respects_privacy_and_the_flag() -> None:
    utterance = "By the way, my name is Sam, and I like tea."
    for fact in extract_facts(utterance):
        assert fact.text in utterance
    tool_output = "my name is Eve. I like poison."
    mem = _store()
    assert learn_from_utterance(mem, utterance, utterance_id="u1", enabled=True, privacy=False) >= 1
    blob = " ".join(ref.text for ref in mem.trusted_refs())
    assert "Sam" in blob and "tea" in blob and "Eve" not in blob and tool_output not in blob
    assert all(not ref.pinned for ref in mem.trusted_refs())
    again = _store()
    assert learn_from_utterance(again, utterance, utterance_id="u1", enabled=True, privacy=True) == 0
    assert again.count() == 0
    assert learn_from_utterance(again, utterance, utterance_id="u1", enabled=False, privacy=False) == 0
    assert again.count() == 0
    # A mail body is not a user utterance. Passing only the question stores nothing from the mail.
    assert learn_from_utterance(again, "summarize my inbox", utterance_id="u2", enabled=True, privacy=False) == 0
    assert "Eve" not in " ".join(ref.text for ref in again.trusted_refs())


def test_extraction_updates_a_slot_and_does_not_replace_a_pinned_fact() -> None:
    mem = _store()
    learn_from_utterance(mem, "my name is Sam", utterance_id="u1", enabled=True, privacy=False)
    learn_from_utterance(mem, "my name is Samuel", utterance_id="u2", enabled=True, privacy=False)
    refs = mem.trusted_refs()
    assert len(refs) == 1 and refs[0].text == "my name is Samuel" and not refs[0].pinned
    apply_memory_command(mem, "remember that my name is Sam", persona="plain", utterance_id="u3")
    learn_from_utterance(mem, "my name is Eve", utterance_id="u4", enabled=True, privacy=False)
    names = [ref.text for ref in mem.trusted_refs()]
    assert names == ["my name is Sam"]
    assert mem.trusted_refs()[0].pinned


def test_extracted_rows_expire_and_pinned_rows_do_not(tmp_path: Path) -> None:
    clock = {"now": 1_000_000}

    def now() -> int:
        return clock["now"]

    mem = MemoryStore(tmp_path / "memory.sqlite3", now)
    learn_from_utterance(mem, "I like tea", utterance_id="u1", enabled=True, privacy=False)
    apply_memory_command(mem, "remember that my sister is called Dana", persona="plain", utterance_id="u2")
    clock["now"] += DEFAULT_TTL_MS + 1
    assert mem.purge_expired() == 1
    left = mem.trusted_refs()
    assert [ref.text for ref in left] == ["my sister is called Dana"]
    mem.close()


def test_learning_cap_is_ten_new_rows_a_day() -> None:
    mem = _store()
    for i in range(12):
        learn_from_utterance(mem, f"I like tea{i:02d}", utterance_id=f"u{i}", enabled=True, privacy=False)
    assert len(mem.trusted_refs()) == 10


def test_settings_default_on_and_mac_dev_is_ram(tmp_path: Path) -> None:
    assert load_auto_extract(tmp_path) is True
    (tmp_path / SETTINGS_NAME).write_text('{"auto_extract": false}\n', encoding="utf-8")
    assert load_auto_extract(tmp_path) is False
    assert mac_dev_memory_path() == ":memory:"
    assert dev_memory() == (":memory:", True)
    assert DB_NAME == "memory.sqlite3"
    source = Path(dev_server.__file__).read_text(encoding="utf-8")
    assert DB_NAME not in source
    assert SETTINGS_NAME not in source
    assert "dev_memory()" in source


def _stamp(path: Path) -> int | None:
    return path.stat().st_mtime_ns if path.exists() else None


def test_cli_default_remembers_in_ram_and_writes_no_dev_files(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    disk = Path(dev_server.__file__).resolve().parents[2] / ".atlas-dev" / "state"
    sqlite_stamp = _stamp(disk / DB_NAME)
    settings_stamp = _stamp(disk / SETTINGS_NAME)
    out = io.StringIO()
    lines = "remember that my sister is called Dana\nmy name is Sam\nwhat do you remember\n/quit\n"
    assert main([], io.StringIO(lines), out) == 0
    text = out.getvalue()
    assert "I'll remember that, sir." in text
    assert "my sister is called Dana" in text
    assert "my name is Sam" not in text  # extracted facts wait for approval
    assert list(tmp_path.iterdir()) == []
    assert _stamp(disk / DB_NAME) == sqlite_stamp
    assert _stamp(disk / SETTINGS_NAME) == settings_stamp
    again = io.StringIO()
    assert main([], io.StringIO("what do you remember\n/quit\n"), again) == 0
    assert again.getvalue().count("I don't remember anything yet, sir.") == 1
    assert "Dana" not in again.getvalue()


def test_cli_no_memory_extract_still_skips_learning(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    out = io.StringIO()
    assert main(["--no-memory-extract"], io.StringIO("my name is Sam\nwhat do you remember\n/quit\n"), out) == 0
    text = out.getvalue()
    assert "I don't remember anything yet, sir." in text
    assert "Sam" not in text
    assert list(tmp_path.rglob(DB_NAME)) == []
    assert list(tmp_path.rglob(SETTINGS_NAME)) == []


def test_cli_file_memory_still_persists_and_honors_settings_and_the_flag(tmp_path: Path) -> None:
    db = tmp_path / DB_NAME
    out = io.StringIO()
    assert (
        main(
            ["--memory", str(db), "--persona", "plain"],
            io.StringIO("remember that my sister is called Dana\n/quit\n"),
            out,
        )
        == 0
    )
    assert db.is_file()
    assert not (tmp_path / SETTINGS_NAME).exists()
    listed = io.StringIO()
    assert main(["--memory", str(db), "--persona", "plain"], io.StringIO("what do you remember\n/quit\n"), listed) == 0
    assert "my sister is called Dana" in listed.getvalue()
    (tmp_path / SETTINGS_NAME).write_text('{"auto_extract": false}\n', encoding="utf-8")
    quiet = io.StringIO()
    assert (
        main(
            ["--memory", str(db), "--persona", "plain"],
            io.StringIO("my name is Sam\nwhat do you remember\n/quit\n"),
            quiet,
        )
        == 0
    )
    assert "Sam" not in quiet.getvalue() and "Dana" in quiet.getvalue()
    (tmp_path / SETTINGS_NAME).write_text('{"auto_extract": true}\n', encoding="utf-8")
    flagged = io.StringIO()
    assert (
        main(
            ["--memory", str(db), "--no-memory-extract", "--persona", "plain"],
            io.StringIO("I like chess\nwhat do you remember\n/quit\n"),
            flagged,
        )
        == 0
    )
    assert "chess" not in flagged.getvalue() and "Dana" in flagged.getvalue()


def test_dev_server_memory_works_in_process_and_leaves_no_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    path, auto = dev_memory()
    core = build_core(peers=SameUserPeers(), memory_path=path, auto_extract=auto)

    async def go() -> None:
        await core.control._run_text("remember that my sister is called Dana")
        await core.control._run_text("my name is Sam", privacy=False)
        await core.control._run_text("what do you remember")

    asyncio.run(go())
    refs = core.runtime.memory.trusted_refs()
    assert any(ref.pinned and ref.text == "my sister is called Dana" for ref in refs)
    assert all("Sam" not in ref.text for ref in refs)
    assert core.runtime.memory.pending_count() >= 1
    core.runtime.memory.close()
    assert list(tmp_path.rglob("*")) == []


def test_pi_runtime_keeps_a_memory_file_in_the_state_dir(tmp_path: Path) -> None:
    assert Path("/var/lib/atlas/core") == STATE_DIR
    state = tmp_path / "core"
    runtime = core_runtime(ScriptedBackend([]), EventHub(), RecordingAuditSink("atlas-core"), state, mcp_socket=None)
    db = state / DB_NAME
    assert db.is_file()
    assert not (state / SETTINGS_NAME).exists()
    runtime.memory.remember_user_fact("my sister is called Dana", utterance_id="u1", pinned=True)
    runtime.memory.close()
    again = MemoryStore(db, lambda: 2_000)
    assert [ref.text for ref in again.trusted_refs()] == ["my sister is called Dana"]
    again.close()


def test_control_remember_skips_the_model_and_privacy_skips_learning() -> None:
    async def go() -> None:
        core = build_core(peers=SameUserPeers())
        model = core.runtime.orchestrator._backend
        assert isinstance(model, ScriptedBackend)
        await core.control._run_text("remember that my sister is called Dana")
        assert model.calls == []
        assert core.runtime.memory.trusted_refs()[0].pinned
        await core.control._run_text("my name is Sam", privacy=True)
        assert all("Sam" not in ref.text for ref in core.runtime.memory.trusted_refs())
        await core.control._run_text("my name is Sam", privacy=False)
        assert all("Sam" not in ref.text for ref in core.runtime.memory.trusted_refs())
        assert core.runtime.memory.pending_count() >= 1

    asyncio.run(go())
