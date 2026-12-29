"""Skills: store, drafting refusals, matching, RAM-only default, compact planner guidance."""

from __future__ import annotations

import asyncio
import io
from pathlib import Path

import pytest

from atlas.core.cli import main
from atlas.core.control import UI_OPS, SameUserPeers
from atlas.core.fake_llm import ScriptedBackend, text_turn
from atlas.core.prompt import skill_messages
from atlas.memory.skill_draft import TurnTrace, draft_from_model_json, draft_skill, match_remember_how
from atlas.memory.skill_inject import injected_skill_chars, skill_parts
from atlas.memory.skill_match import match_skill
from atlas.memory.skills import SKILLS_DB_NAME, SkillStep, SkillStore, skills_path_for
from atlas.ui_server.dev import build_core, dev_memory
from tests.core_support import Harness

T0 = 1_795_900_000_000


class Clock:
    def __init__(self) -> None:
        self.now = T0

    def __call__(self) -> int:
        return self.now


def _steps() -> list[SkillStep]:
    return [SkillStep("get_time", "Note the date."), SkillStep("mcp_weather", "Look up the forecast.")]


def test_store_draft_approve_match_and_usage(tmp_path: Path) -> None:
    store = SkillStore(tmp_path / SKILLS_DB_NAME, Clock())
    draft = store.insert_draft(
        name="check-weather",
        description="Look up the weather and say it briefly.",
        triggers=["what's the weather"],
        keywords=["weather", "forecast"],
        steps=_steps(),
    )
    assert draft is not None and draft.status == "draft"
    assert match_skill(store, "what's the weather today") is None
    store.set_status(draft.skill_id, "active")
    hit = match_skill(store, "what's the weather today")
    assert hit is not None and hit.name == "check-weather"
    store.mark_used(hit.skill_id)
    used = store.get(hit.skill_id)
    assert used is not None and used.usage_count == 1 and used.last_used_at_ms == T0
    store.close()


def test_matching_is_deterministic_and_ignores_disabled() -> None:
    store = SkillStore(":memory:", Clock())
    weather = store.insert_draft(
        name="check-weather",
        description="Weather.",
        triggers=["what's the weather"],
        keywords=["weather"],
        steps=_steps(),
    )
    hevy = store.insert_draft(
        name="hevy-last",
        description="Workout.",
        triggers=["last workout"],
        keywords=["workout", "hevy"],
        steps=[SkillStep("get_time", "Date."), SkillStep("get_hevy", "Last workout.")],
    )
    assert weather is not None and hevy is not None
    store.set_status(weather.skill_id, "active")
    store.set_status(hevy.skill_id, "disabled")
    assert match_skill(store, "what's the weather") is not None
    assert match_skill(store, "last workout") is None
    store.close()


def test_multi_word_keywords_match_the_utterance() -> None:
    store = SkillStore(":memory:", Clock())
    skill = store.insert_draft(
        name="hevy-last",
        description="Workout.",
        triggers=["gym recap"],
        keywords=["last workout", "hevy"],
        steps=[SkillStep("get_time", "Date."), SkillStep("get_hevy", "Last workout.")],
    )
    assert skill is not None
    store.set_status(skill.skill_id, "active")
    hit = match_skill(store, "show my last workout from hevy")
    assert hit is not None and hit.name == "hevy-last"
    store.close()


def test_draft_json_refuses_unknown_tools_and_dollars() -> None:
    raw = (
        '{"name":"check-weather","description":"Weather.","triggers":["weather"],'
        '"keywords":["forecast"],"steps":[{"tool":"mcp_weather","instruction":"Look it up."},'
        '{"tool":"get_time","instruction":"Date."}],"parameters":[]}'
    )
    parsed = draft_from_model_json(raw, allowed_tools=["get_time", "mcp_weather"])
    assert parsed is not None
    bad_tool = raw.replace("mcp_weather", "shell_exec")
    assert draft_from_model_json(bad_tool, allowed_tools=["get_time", "mcp_weather"]) is None
    leaked = raw.replace("Weather.", "See $EMAIL_1")
    assert draft_from_model_json(leaked, allowed_tools=["get_time", "mcp_weather"]) is None
    ran_only = draft_from_model_json(raw, allowed_tools=["get_time"])
    assert ran_only is None


def test_draft_refuses_privacy_taint_reader_and_short_turns() -> None:
    base = TurnTrace("what's the weather", ("get_time", "mcp_weather"), False, False, False)
    assert base.eligible
    assert not TurnTrace("what's the weather", ("get_time", "mcp_weather"), False, True, False).eligible
    assert not TurnTrace("what's the weather", ("get_time", "mcp_weather"), True, False, False).eligible
    assert not TurnTrace("read that mail", ("read_index", "ask_reader"), False, False, True).eligible
    assert not TurnTrace("what time is it", ("get_time",), False, False, False).eligible
    assert not TurnTrace(
        "what's the weather", ("get_time", "mcp_weather"), False, False, False, succeeded=False
    ).eligible
    assert match_remember_how("remember how to do this")
    assert match_remember_how("please remember how to do that")
    assert not match_remember_how("remember that my name is Pat")


def test_skill_prompt_uses_only_user_words_and_tool_names() -> None:
    messages = skill_messages("what's the weather in Springfield", ["get_time", "mcp_weather"])
    body = messages[1].content
    assert "Springfield" in body
    assert "mcp_weather" in body
    assert "$" not in body
    with pytest.raises(ValueError):
        skill_messages("hello", ["get_time"])


def test_compact_guidance_stays_under_the_cap() -> None:
    store = SkillStore(":memory:", Clock())
    skill = store.insert_draft(
        name="check-weather",
        description="Look up the weather and say it briefly.",
        triggers=["weather"],
        keywords=["forecast"],
        steps=_steps(),
    )
    assert skill is not None
    parts = skill_parts(skill)
    assert parts is not None
    assert injected_skill_chars(parts) <= 800
    text = "".join(getattr(p, "text", "") for p in parts)
    assert "mcp_weather" in text
    store.close()


def test_skills_path_follows_memory_and_cli_is_ram(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    assert skills_path_for(":memory:") == ":memory:"
    assert skills_path_for(tmp_path / "memory.sqlite3") == str(tmp_path / SKILLS_DB_NAME)
    monkeypatch.chdir(tmp_path)
    out = io.StringIO()
    assert main([], io.StringIO("hello there\n/quit\n"), out) == 0
    assert list(tmp_path.rglob(SKILLS_DB_NAME)) == []
    assert skills_path_for(dev_memory()[0]) == ":memory:"


def test_privacy_remember_how_writes_nothing() -> None:
    async def go() -> None:
        core = build_core(peers=SameUserPeers())
        await core.control._run_text("remember how to do this", privacy=True)
        assert core.runtime.skills.count() == 0

    asyncio.run(go())


def test_wait_for_draft_swallows_a_failed_or_cancelled_task() -> None:
    async def go() -> None:
        core = build_core(peers=SameUserPeers())

        async def boom() -> None:
            raise RuntimeError("store failed")

        core.control._draft_task = asyncio.ensure_future(boom())
        await core.control._wait_for_draft()
        await core.control._run_text("what do you remember")

        async def hang() -> None:
            await asyncio.sleep(30)

        cancelled = asyncio.ensure_future(hang())
        core.control._draft_task = cancelled
        cancelled.cancel()
        await core.control._wait_for_draft()
        assert core.control._draft_task is None
        await core.control._run_text("what do you remember")

    asyncio.run(go())


def test_memory_command_clears_the_last_trace() -> None:
    async def go() -> None:
        core = build_core(peers=SameUserPeers())
        core.control._last_trace = TurnTrace(
            "what's the weather today", ("get_time", "mcp_weather"), False, False, False
        )
        await core.control._run_text("what do you remember")
        assert core.control._last_trace is None
        await core.control._run_text("remember how to do this")
        assert core.runtime.skills.count() == 0

    asyncio.run(go())


def test_draft_skill_stores_a_pending_row() -> None:
    raw = (
        '{"name":"check-weather","description":"Look up the weather.","triggers":["weather today"],'
        '"keywords":["forecast"],"steps":[{"tool":"get_time","instruction":"Note the date."},'
        '{"tool":"mcp_weather","instruction":"Look up the forecast."}],"parameters":[]}'
    )
    store = SkillStore(":memory:", Clock())
    llm = ScriptedBackend([text_turn(raw)])
    trace = TurnTrace("what's the weather today", ("get_time", "mcp_weather"), False, False, False)
    skill = asyncio.run(draft_skill(llm, store, trace))
    assert skill is not None and skill.status == "draft"
    assert store.pending_count() == 1
    refused = asyncio.run(
        draft_skill(llm, store, TurnTrace("what's the weather today", ("get_time", "mcp_weather"), False, True, False))
    )
    assert refused is None
    store.close()


def test_skill_ops_are_ui_only() -> None:
    assert {
        "skill.list",
        "skill.approve",
        "skill.edit",
        "skill.reject",
        "skill.disable",
        "skill.delete",
    } <= UI_OPS
    h = Harness()
    assert h.runtime.skills.count() == 0
