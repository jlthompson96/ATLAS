"""Deterministic skill curator (proposal 2026-12-29-curation-timeline).

Rules are code. The model is not consulted, and the desktop is not woken. An unused active
skill is marked stale, then archived. Nothing is deleted. Duplicate pairs are suggestions only.
"""

from __future__ import annotations

import logging
from typing import Final

from atlas.memory.learning import LearningLog
from atlas.memory.skills import Skill, SkillStore
from atlas.memory.store import DAY_MS

log = logging.getLogger("atlas.memory")

CHECK_EVERY_S: Final = 3600.0
DEFAULT_STALE_DAYS: Final = 30
DEFAULT_ARCHIVE_DAYS: Final = 60


def idle_ms(skill: Skill, now_ms: int) -> int:
    last = skill.last_used_at_ms if skill.last_used_at_ms is not None else skill.created_at_ms
    return max(0, now_ms - last)


def _tools(skill: Skill) -> tuple[str, ...]:
    return tuple(step.tool for step in skill.steps)


def _overlap(left: Skill, right: Skill) -> bool:
    if left.name.split("-")[0] == right.name.split("-")[0] and left.name != right.name:
        return True
    left_trig = {phrase.casefold() for phrase in left.triggers}
    right_trig = {phrase.casefold() for phrase in right.triggers}
    if left_trig & right_trig:
        return True
    left_keys = {word.casefold() for word in left.keywords}
    right_keys = {word.casefold() for word in right.keywords}
    return len(left_keys & right_keys) >= 2


def looks_duplicate(left: Skill, right: Skill) -> bool:
    if left.skill_id == right.skill_id:
        return False
    if _tools(left) != _tools(right):
        return False
    return _overlap(left, right)


def run_curator(
    store: SkillStore,
    *,
    now_ms: int,
    stale_days: int = DEFAULT_STALE_DAYS,
    archive_days: int = DEFAULT_ARCHIVE_DAYS,
    learning: LearningLog | None = None,
) -> dict[str, int]:
    """Mark stale, archive, and refresh duplicate suggestions. Returns counts only."""
    stale_after = stale_days * DAY_MS
    archive_after = archive_days * DAY_MS
    marked = 0
    archived = 0
    for skill in store.curatable():
        idle = idle_ms(skill, now_ms)
        if idle >= archive_after:
            if store.archive(skill.skill_id):
                archived += 1
                if learning is not None:
                    learning.record(
                        kind="skill",
                        action="archived",
                        resource_id=skill.resource_id,
                        text=skill.description,
                        at_ms=now_ms,
                    )
            continue
        if idle >= stale_after and skill.status == "active" and store.mark_stale(skill.skill_id):
            marked += 1
            if learning is not None:
                learning.record(
                    kind="skill",
                    action="stale",
                    resource_id=skill.resource_id,
                    text=skill.description,
                    at_ms=now_ms,
                )
    suggestions = refresh_duplicates(store, now_ms=now_ms)
    if marked or archived or suggestions:
        log.info("skills: curator stale=%d archived=%d duplicates=%d", marked, archived, suggestions)
    return {"stale": marked, "archived": archived, "duplicates": suggestions}


def refresh_duplicates(store: SkillStore, *, now_ms: int) -> int:
    live = store.matchable()
    pairs: list[tuple[int, int]] = []
    for i, left in enumerate(live):
        for right in live[i + 1 :]:
            if looks_duplicate(left, right):
                a, b = sorted((left.skill_id, right.skill_id))
                pairs.append((a, b))
    store.replace_duplicates(pairs, now_ms=now_ms)
    return len(pairs)
