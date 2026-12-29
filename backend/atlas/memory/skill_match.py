"""Deterministic skill matching. The planner never chooses which skill applies.

Only ``active`` and ``stale`` skills are considered. Archived skills are ignored. A trigger phrase contained in the utterance wins; keyword
overlap is next; FTS5 rank breaks ties. At most one skill is returned.
"""

from __future__ import annotations

from atlas.memory.skills import Skill, SkillStore
from atlas.memory.store import _QUERY_STOP, _TERM_RE


def _terms(text: str) -> set[str]:
    return {term for term in _TERM_RE.findall(text.casefold()) if term not in _QUERY_STOP}


def _keyword_hit(keyword: str, body: str, words: set[str]) -> bool:
    """A keyword hits when the whole phrase is in the utterance, or a single term matches."""
    key = " ".join(keyword.split()).casefold()
    if not key:
        return False
    if " " in key:
        return key in body
    return key in words


def match_skill(store: SkillStore, utterance: str) -> Skill | None:
    """The best active skill for this utterance, or None."""
    body = " ".join(utterance.split()).casefold()
    if not body:
        return None
    words = _terms(utterance)
    ranked = store.fts_rank(utterance)
    best: tuple[int, int, int, int, Skill] | None = None
    for skill in store.active():
        trigger_hits = sum(1 for phrase in skill.triggers if phrase.casefold() in body)
        keyword_hits = sum(1 for keyword in skill.keywords if _keyword_hit(keyword, body, words))
        if trigger_hits == 0 and keyword_hits < 2:
            continue
        fts = ranked.get(skill.skill_id, 10_000)
        # Higher trigger/keyword scores first; lower FTS rank first; newer id last as a stable tie-break.
        score = (trigger_hits, keyword_hits, -fts, skill.skill_id, skill)
        if best is None or score[:4] > best[:4]:
            best = score
    return None if best is None else best[4]
