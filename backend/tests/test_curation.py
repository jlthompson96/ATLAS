"""Skill curator and learning timeline (proposal 2026-12-29-curation-timeline)."""

from __future__ import annotations

import asyncio
from pathlib import Path

from atlas.core.control import UI_OPS, SameUserPeers
from atlas.memory.curator import looks_duplicate, run_curator
from atlas.memory.learning import LEARNING_DB_NAME, LearningLog, learning_path_for
from atlas.memory.settings import MemorySettings
from atlas.memory.skill_match import match_skill
from atlas.memory.skills import SKILLS_DB_NAME, SkillStep, SkillStore
from atlas.memory.store import DAY_MS
from atlas.ui_server.dev import build_core, dev_memory

T0 = 1_795_900_000_000


class Clock:
    def __init__(self) -> None:
        self.now = T0

    def __call__(self) -> int:
        return self.now


def _steps() -> list[SkillStep]:
    return [SkillStep("get_time", "Note the date."), SkillStep("mcp_weather", "Look up the forecast.")]


def _active(store: SkillStore, name: str, trigger: str) -> int:
    draft = store.insert_draft(
        name=name,
        description="Look up the weather.",
        triggers=[trigger],
        keywords=["weather", "forecast"],
        steps=_steps(),
    )
    assert draft is not None
    store.set_status(draft.skill_id, "active")
    return draft.skill_id


def test_curator_marks_stale_then_archives_and_never_deletes() -> None:
    clock = Clock()
    store = SkillStore(":memory:", clock)
    skill_id = _active(store, "check-weather", "what's the weather")
    clock.now = T0 + 31 * DAY_MS
    counts = run_curator(store, now_ms=clock.now, stale_days=30, archive_days=60)
    assert counts["stale"] == 1
    stale = store.get(skill_id)
    assert stale is not None and stale.status == "stale"
    assert match_skill(store, "what's the weather today") is not None
    clock.now = T0 + 61 * DAY_MS
    counts = run_curator(store, now_ms=clock.now, stale_days=30, archive_days=60)
    assert counts["archived"] == 1
    archived = store.get(skill_id)
    assert archived is not None and archived.status == "archived"
    assert match_skill(store, "what's the weather today") is None
    assert store.count() == 0
    store.close()


def test_restore_puts_an_archived_skill_back_on_matching() -> None:
    store = SkillStore(":memory:", Clock())
    skill_id = _active(store, "check-weather", "what's the weather")
    assert store.archive(skill_id)
    assert match_skill(store, "what's the weather") is None
    assert store.restore(skill_id)
    hit = match_skill(store, "what's the weather")
    assert hit is not None and hit.status == "active"
    restored = store.get(skill_id)
    assert restored is not None and restored.last_used_at_ms == T0
    store.close()


def test_duplicate_suggestion_is_stored_and_not_merged() -> None:
    clock = Clock()
    store = SkillStore(":memory:", clock)
    left = _active(store, "check-weather", "what's the weather")
    right = _active(store, "weather-brief", "what's the weather")
    a, b = store.get(left), store.get(right)
    assert a is not None and b is not None
    assert looks_duplicate(a, b)
    run_curator(store, now_ms=clock.now)
    dups = store.list_duplicates()
    assert len(dups) == 1
    assert store.get(left) is not None and store.get(right) is not None
    store.close()


def test_learning_log_filters_and_hides_text() -> None:
    log = LearningLog(":memory:", Clock())
    log.record(kind="memory", action="learned", resource_id="memory:row/1", text="likes tea")
    log.record(kind="skill", action="archived", resource_id="skill:row/2", text="old weather")
    events, truncated = log.list_events("skill")
    assert truncated is False
    assert len(events) == 1 and events[0].kind == "skill"
    from atlas.memory.learning import event_payload

    hidden = event_payload(events[0], hide_text=True)
    assert "text" not in hidden
    shown = event_payload(events[0])
    assert shown["text"] == "old weather"
    log.close()


def test_learning_path_is_ram_on_the_default_dev_memory() -> None:
    assert learning_path_for(":memory:") == ":memory:"
    assert learning_path_for(Path("atlas-mem") / "memory.sqlite3").endswith(LEARNING_DB_NAME)
    path, _persist = dev_memory()
    assert path == ":memory:"


def test_curator_ops_are_ui_only_and_daily() -> None:
    assert {"skill.restore", "skill.duplicate.dismiss", "learning.timeline"} <= UI_OPS
    core = build_core(peers=SameUserPeers())
    first = core.control.maybe_run_curator()
    assert first is not None
    assert core.control.maybe_run_curator() is None
    settings = MemorySettings()
    assert settings.skill_stale_days == 30 and settings.skill_archive_days == 60


def test_restore_and_timeline_ops() -> None:
    core = build_core(peers=SameUserPeers())
    store = core.runtime.skills
    skill_id = _active(store, "check-weather", "what's the weather")
    store.archive(skill_id)

    async def go() -> None:
        restored = await core.control._op_skill_restore({"row": f"skill:row/{skill_id}"})
        assert restored["ok"] is True
        listed = await core.control._op_learning_timeline({"kind": "skill"})
        assert listed["ok"] is True
        hidden = await core.control._op_learning_timeline({"hide_text": True})
        assert all("text" not in event for event in hidden["events"])

    asyncio.run(go())
    skill = store.get(skill_id)
    assert skill is not None and skill.status == "active"


def test_existing_skill_db_migrates_status_check(tmp_path: Path) -> None:
    path = tmp_path / SKILLS_DB_NAME
    store = SkillStore(path, Clock())
    skill_id = _active(store, "check-weather", "what's the weather")
    store.close()
    again = SkillStore(path, Clock())
    assert again.mark_stale(skill_id)
    row = again.get(skill_id)
    assert row is not None and row.status == "stale"
    again.close()
