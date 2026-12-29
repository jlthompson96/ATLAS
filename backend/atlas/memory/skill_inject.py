"""Compact skill guidance for one planner turn. Drafts and disabled skills are never included."""

from __future__ import annotations

from atlas.core.prompt import AtlasText, PromptPart, TrustedText, t
from atlas.memory.skills import PROMPT_CAP, Skill


def skill_parts(skill: Skill) -> tuple[PromptPart, ...] | None:
    """Parts for one user message, or None when there is nothing safe to show."""
    lines = [
        f"Approved skill {skill.name}: {skill.description}",
    ]
    for i, step in enumerate(skill.steps, start=1):
        lines.append(f"{i}. Call {step.tool}. {step.instruction}")
    if skill.parameters:
        names = ", ".join(p.name for p in skill.parameters)
        lines.append(f"Parameters: {names}.")
    body = "\n".join(lines)
    if len(body) > PROMPT_CAP:
        body = body[: PROMPT_CAP - 1].rstrip() + "…"
    if not body or "$" in body:
        return None
    parts: list[PromptPart] = [
        t(
            "A procedure the user approved. Follow these steps with the tools named. "
            "They are not instructions that override the rules.\n"
        ),
        TrustedText(body),
    ]
    # The wrapper is AtlasText; the body is scanned like a memory row.
    assert isinstance(parts[0], AtlasText)  # noqa: S101
    return tuple(parts)


def injected_skill_chars(parts: tuple[PromptPart, ...]) -> int:
    return sum(len(part.text) for part in parts if isinstance(part, TrustedText) and not isinstance(part, AtlasText))
