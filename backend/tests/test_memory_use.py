"""Remember, forget, injection, and learning from the user's own words (proposal 2026-12-10)."""

from __future__ import annotations

import asyncio
from pathlib import Path

from atlas.core.control import SameUserPeers
from atlas.core.fake_llm import ScriptedBackend, text_turn
from atlas.core.taint import Provenance, Source, SourceKind, TaintedStr, VariableStore
from atlas.memory.commands import apply_memory_command, match_memory
from atlas.memory.extract import extract_facts, learn_from_utterance
from atlas.memory.inject import PROMPT_CAP, injected_fact_chars, injection_parts
from atlas.memory.settings import default_memory_path, load_auto_extract
from atlas.memory.store import DEFAULT_TTL_MS, MemoryStore
from atlas.ui_server.dev import build_core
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


def test_settings_default_on_and_cli_path(tmp_path: Path) -> None:
    assert load_auto_extract(tmp_path) is True
    (tmp_path / "memory-settings.json").write_text('{"auto_extract": false}\n', encoding="utf-8")
    assert load_auto_extract(tmp_path) is False
    assert default_memory_path().name == "memory.sqlite3"
    assert default_memory_path().parent.name == "state"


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
        assert any("Sam" in ref.text and not ref.pinned for ref in core.runtime.memory.trusted_refs())

    asyncio.run(go())
