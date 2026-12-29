"""Quiet-stretch learning review (proposal 2026-12-29-learning-review).

Modeled on ``episodes.py``. After a quiet stretch, and only if the model is already up, one
``tools=None`` call reads Joey's own lines from recent history and the current trusted facts.
The output is schema-checked, size-capped, scanned for injection-like text, and stored as
pending. Nothing is applied. Privacy-mode turns are not in history. Tainted turns, replies,
and ``ask_reader`` output are not reviewed.
"""

from __future__ import annotations

import json
import logging
import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Final

from atlas.core.prompt import review_messages
from atlas.llm.interface import LLMBackend, LLMError
from atlas.memory.history import HistoryStore
from atlas.memory.pending import (
    KINDS,
    MAX_PER_REVIEW,
    MAX_TEXT,
    clean_pending_text,
    looks_like_injection,
)
from atlas.memory.skill_draft import draft_from_model_json
from atlas.memory.skills import SKILL_TOOLS, SkillStore
from atlas.memory.store import MemoryStore

log = logging.getLogger("atlas.memory")

MAX_LINES: Final = 40
MAX_INPUT_CHARS: Final = 6000
MAX_TOKENS: Final = 500
DEADLINE_S: Final = 60.0
CHECK_EVERY_S: Final = 300.0
MAX_REVIEWS_PER_DAY: Final = 4
STALE_MS: Final = 2 * 24 * 3600 * 1000
_JSON: Final = re.compile(r"\{.*\}", re.DOTALL)
_ROW: Final = re.compile(r"^memory:row/([0-9]{1,12})$")


@dataclass
class ReviewGate:
    """When a review may run. RAM only."""

    last_turn_ms: int | None = None
    last_review_ms: int | None = None
    day: str = ""
    reviews_today: int = 0
    stretch_failures: int = 0

    def note_turn(self, at_ms: int) -> None:
        self.last_turn_ms = at_ms
        self.stretch_failures = 0

    def due(self, now_ms: int, quiet_ms: int) -> bool:
        if self.last_turn_ms is None:
            return False
        if now_ms - self.last_turn_ms < quiet_ms:
            return False
        return not (self.last_review_ms is not None and self.last_review_ms >= self.last_turn_ms)

    def stale(self, now_ms: int) -> bool:
        return self.last_turn_ms is not None and now_ms - self.last_turn_ms >= STALE_MS

    def allow_today(self, now_ms: int) -> bool:
        day = datetime.fromtimestamp(now_ms / 1000, UTC).strftime("%Y-%m-%d")
        if day != self.day:
            self.day = day
            self.reviews_today = 0
        return self.reviews_today < MAX_REVIEWS_PER_DAY

    def note_attempt(self, now_ms: int) -> None:
        """Count one model call toward the daily cap, including a failed review."""
        day = datetime.fromtimestamp(now_ms / 1000, UTC).strftime("%Y-%m-%d")
        if day != self.day:
            self.day = day
            self.reviews_today = 0
        self.reviews_today += 1

    def mark(self, now_ms: int) -> None:
        self.last_review_ms = now_ms
        self.stretch_failures = 0

    def note_failure(self, now_ms: int) -> None:
        """A failed review may retry, but not without bound on the same stretch."""
        self.stretch_failures += 1
        if self.stretch_failures >= MAX_REVIEWS_PER_DAY:
            self.last_review_ms = now_ms


def review_input(history: HistoryStore, memory: MemoryStore) -> tuple[list[str], list[tuple[str, str]]] | None:
    """Joey's untainted history lines and current trusted facts. None when there is nothing to review."""
    lines = history.review_user_lines(limit=MAX_LINES)
    kept: list[str] = []
    used = 0
    for line in reversed(lines):
        if used + len(line) > MAX_INPUT_CHARS:
            break
        kept.append(line)
        used += len(line)
    kept.reverse()
    facts = [(f"memory:row/{ref.row_id}", ref.text[:MAX_TEXT]) for ref in memory.trusted_refs()[:40]]
    if not kept:
        return None
    return kept, facts


def parse_review_json(raw: str, memory: MemoryStore) -> tuple[list[dict[str, Any]], dict[str, Any] | None] | None:
    """Closed review JSON, or None. Drops any proposal that fails schema, caps, ids, or the injection scan."""
    match = _JSON.search(raw)
    if match is None:
        return None
    try:
        data = json.loads(match.group(0))
    except json.JSONDecodeError:
        return None
    if not isinstance(data, dict):
        return None
    extra = set(data) - {"proposals", "skill"}
    if extra:
        return None
    raw_proposals = data.get("proposals")
    if raw_proposals is None:
        raw_proposals = []
    if not isinstance(raw_proposals, list) or len(raw_proposals) > MAX_PER_REVIEW:
        return None
    proposals: list[dict[str, Any]] = []
    for item in raw_proposals:
        parsed = _parse_proposal(item, memory)
        if parsed is None:
            log.info("memory: dropped a review proposal that failed the schema or the scan")
            continue
        proposals.append(parsed)
    skill = data.get("skill")
    skill_fields: dict[str, Any] | None = None
    if skill is not None:
        if not isinstance(skill, dict):
            return None
        skill_fields = draft_from_model_json(json.dumps(skill), allowed_tools=tuple(SKILL_TOOLS))
        if skill_fields is None:
            log.info("memory: dropped a review skill draft that failed validation")
        elif _skill_injected(skill_fields):
            log.info("memory: dropped a review skill draft that looked like an injection")
            skill_fields = None
    return proposals, skill_fields


def _parse_proposal(item: object, memory: MemoryStore) -> dict[str, Any] | None:
    if not isinstance(item, dict):
        return None
    kind = item.get("kind")
    if kind not in KINDS:
        return None
    extra = set(item) - {"kind", "text", "target", "merge"}
    if extra:
        return None
    target = _row_id(item.get("target"))
    merge = _row_id(item.get("merge"))
    text_raw = item.get("text", "")
    if kind == "expire":
        if target is None or not _trusted_fact(memory, target):
            return None
        current = memory.get_trusted(target)
        text = clean_pending_text(current or "expire", allow_empty=False)
        if text is None:
            text = "expire this fact"
        return {"kind": kind, "text": text, "target_id": target, "merge_id": None}
    if not isinstance(text_raw, str):
        return None
    text = clean_pending_text(text_raw)
    if text is None:
        return None
    if kind == "add":
        if target is not None or merge is not None:
            return None
        return {"kind": kind, "text": text, "target_id": None, "merge_id": None}
    if kind == "edit":
        if target is None or merge is not None or not _trusted_fact(memory, target):
            return None
        return {"kind": kind, "text": text, "target_id": target, "merge_id": None}
    if kind == "merge":
        if target is None or merge is None or target == merge:
            return None
        if not _trusted_fact(memory, target) or not _trusted_fact(memory, merge):
            return None
        return {"kind": kind, "text": text, "target_id": target, "merge_id": merge}
    return None


def _row_id(value: object) -> int | None:
    if value is None:
        return None
    if not isinstance(value, str):
        return None
    match = _ROW.fullmatch(value)
    if match is None:
        return None
    return int(match.group(1))


def _trusted_fact(memory: MemoryStore, row_id: int) -> bool:
    row = memory.get_row(row_id)
    return row is not None and not row.tainted and row.category == "fact"


def _skill_injected(fields: dict[str, Any]) -> bool:
    blobs: list[str] = [str(fields.get("description", ""))]
    blobs.extend(str(x) for x in fields.get("triggers") or [])
    blobs.extend(str(x) for x in fields.get("keywords") or [])
    for step in fields.get("steps") or []:
        blobs.append(getattr(step, "instruction", ""))
    return any(looks_like_injection(blob) for blob in blobs)


async def run_review(
    llm: LLMBackend,
    memory: MemoryStore,
    history: HistoryStore,
    skills: SkillStore,
    *,
    ttl_ms: int,
    monotonic: Callable[[], float] = time.monotonic,
) -> int | None:
    """One review. Stored count on success, including zero. None when the model failed or JSON was unusable."""
    packed = review_input(history, memory)
    if packed is None:
        return 0
    lines, facts = packed
    parts: list[str] = []
    size = 0
    try:
        async for delta in llm.chat(
            review_messages(lines, facts),
            max_tokens=MAX_TOKENS,
            tools=None,
            response_schema=None,
            deadline=monotonic() + DEADLINE_S,
        ):
            if delta.tool_calls:
                log.info("memory: review refused (the model proposed a tool call)")
                return None
            if delta.text:
                parts.append(delta.text)
                size += len(delta.text)
                if size > 8000:
                    break
    except LLMError as exc:
        log.info("memory: review not written: %s", type(exc).__name__)
        return None
    except Exception as exc:
        log.error("memory: review failed: %s", type(exc).__name__)
        return None
    parsed = parse_review_json("".join(parts), memory)
    if parsed is None:
        log.info("memory: review JSON was unusable")
        return None
    proposals, skill_fields = parsed
    stored = 0
    for proposal in proposals:
        item = memory.insert_pending(
            kind=proposal["kind"],
            text=str(proposal["text"]),
            origin="review",
            ttl_ms=ttl_ms,
            target_id=proposal["target_id"],
            merge_id=proposal["merge_id"],
        )
        if item is not None:
            stored += 1
    if skill_fields is not None:
        try:
            skill = skills.insert_draft(
                name=str(skill_fields["name"]),
                description=str(skill_fields["description"]),
                triggers=skill_fields["triggers"],
                keywords=skill_fields["keywords"],
                steps=skill_fields["steps"],
                parameters=skill_fields["parameters"],
            )
        except Exception as exc:
            log.error("memory: review skill draft not stored: %s", type(exc).__name__)
            skill = None
        if skill is not None:
            log.info("memory: review drafted %s", skill.resource_id)
    log.info("memory: review stored %d pending proposal(s) from %d line(s)", stored, len(lines))
    return stored


__all__ = [
    "CHECK_EVERY_S",
    "MAX_REVIEWS_PER_DAY",
    "ReviewGate",
    "parse_review_json",
    "review_input",
    "run_review",
]
