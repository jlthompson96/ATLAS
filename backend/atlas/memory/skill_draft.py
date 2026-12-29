"""Draft a skill from the owner's words and the tools that ran. Never from untrusted content.

The model proposes closed JSON (``skill_messages`` in ``atlas.core.prompt``). Code validates it
and stores a ``draft``. Privacy mode, a tainted reply, a quarantined ``ask_reader`` call, and a
turn with fewer than two tools write nothing. The draft call never wakes the desktop.
"""

from __future__ import annotations

import json
import logging
import re
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any, Final

from atlas.core.prompt import skill_messages
from atlas.llm.interface import LLMBackend, LLMError
from atlas.memory.skills import (
    SKILL_TOOLS,
    Skill,
    SkillParam,
    SkillStep,
    SkillStore,
    parse_parameters,
    parse_phrases,
    parse_steps,
    slug_name,
)

log = logging.getLogger("atlas.memory")

MAX_TOKENS: Final = 400
DEADLINE_S: Final = 45.0
MIN_TOOLS: Final = 2

_LEAD: Final = re.compile(
    r"^(?:(?:hey|ok|okay)\s+)?(?:atlas\s+)?(?:(?:please|could you|can you|would you)\s+)*",
    re.IGNORECASE,
)
_REMEMBER_HOW: Final = re.compile(
    r"^(?:remember how to do (?:this|that)|save this as a skill|make this a skill|"
    r"learn this procedure|remember this procedure)\s*[.!?]*$",
    re.IGNORECASE,
)
_JSON: Final = re.compile(r"\{.*\}", re.DOTALL)


@dataclass(frozen=True, slots=True)
class TurnTrace:
    """What a planner turn may contribute to a draft. RAM only."""

    user_text: str
    tools: tuple[str, ...]
    tainted: bool
    privacy: bool
    used_reader: bool
    succeeded: bool = True

    @property
    def eligible(self) -> bool:
        return (
            self.succeeded
            and not self.privacy
            and not self.tainted
            and not self.used_reader
            and len(self.tools) >= MIN_TOOLS
            and "$" not in self.user_text
            and all(name in SKILL_TOOLS for name in self.tools)
        )


def match_remember_how(text: str) -> bool:
    if not text or len(text) > 2000 or "$" in text:
        return False
    body = _LEAD.sub("", " ".join(text.split())).strip()
    return _REMEMBER_HOW.match(body) is not None


def draft_from_model_json(raw: str, *, allowed_tools: Sequence[str]) -> dict[str, Any] | None:
    """Closed skill fields from the model's JSON, or None."""
    match = _JSON.search(raw)
    if match is None:
        return None
    try:
        data = json.loads(match.group(0))
    except json.JSONDecodeError:
        return None
    if not isinstance(data, dict):
        return None
    name = data.get("name")
    description = data.get("description")
    if not isinstance(name, str) or slug_name(name) is None:
        return None
    if not isinstance(description, str):
        return None
    triggers = parse_phrases(data.get("triggers"), limit=8, each=80, required=True)
    keywords = parse_phrases(data.get("keywords") or [], limit=12, each=32, required=False)
    steps = parse_steps(data.get("steps"))
    parameters = parse_parameters(data.get("parameters") or [])
    if triggers is None or keywords is None or steps is None or parameters is None:
        return None
    allowed = frozenset(allowed_tools)
    if any(step.tool not in allowed for step in steps):
        return None
    if "$" in description or any("$" in t for t in triggers) or any("$" in k for k in keywords):
        return None
    return {
        "name": name,
        "description": description,
        "triggers": triggers,
        "keywords": keywords,
        "steps": steps,
        "parameters": parameters,
    }


async def draft_skill(
    llm: LLMBackend,
    store: SkillStore,
    trace: TurnTrace,
    *,
    monotonic: Callable[[], float] = time.monotonic,
) -> Skill | None:
    """One draft from an eligible turn. None when refused, the model failed, or JSON was unusable."""
    if not trace.eligible:
        log.info("skills: draft refused")
        return None
    parts: list[str] = []
    size = 0
    try:
        async for delta in llm.chat(
            skill_messages(trace.user_text, trace.tools),
            max_tokens=MAX_TOKENS,
            tools=None,
            response_schema=None,
            deadline=monotonic() + DEADLINE_S,
        ):
            if delta.tool_calls:
                log.info("skills: draft refused (the model proposed a tool call)")
                return None
            if delta.text:
                parts.append(delta.text)
                size += len(delta.text)
                if size > 4000:
                    break
    except LLMError as exc:
        log.info("skills: draft not written: %s", type(exc).__name__)
        return None
    except Exception as exc:
        log.error("skills: draft failed: %s", type(exc).__name__)
        return None
    parsed = draft_from_model_json("".join(parts), allowed_tools=trace.tools)
    if parsed is None:
        log.info("skills: draft JSON was unusable")
        return None
    try:
        skill = store.insert_draft(
            name=str(parsed["name"]),
            description=str(parsed["description"]),
            triggers=parsed["triggers"],
            keywords=parsed["keywords"],
            steps=parsed["steps"],
            parameters=parsed["parameters"],
        )
    except Exception as exc:
        log.error("skills: draft not stored: %s", type(exc).__name__)
        return None
    if skill is None:
        log.info("skills: draft not stored")
        return None
    log.info("skills: drafted %s (%d steps)", skill.resource_id, len(skill.steps))
    return skill


# Re-export for type checkers that import draft helpers from this module.
__all__ = [
    "SkillParam",
    "SkillStep",
    "TurnTrace",
    "draft_from_model_json",
    "draft_skill",
    "match_remember_how",
]
