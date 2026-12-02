"""The planner voice is a prefix. The operating rules stay the whole of the old system prompt."""

from __future__ import annotations

import asyncio

import pytest

from atlas.core.auditing import RecordingAuditSink
from atlas.core.fake_llm import ScriptedBackend, text_turn
from atlas.core.orchestrator import SYSTEM_PROMPT
from atlas.core.pending import ListEventSink
from atlas.core.persona import DEFAULT_PERSONA, OPERATING_RULES, PERSONA_VOICES, compose_system_prompt
from atlas.core.runtime import build_runtime
from atlas.llm.interface import Role
from atlas.ui_server.privacy import LEAVE_PRIVACY_PIN, PRIVACY_ALERTS, PRIVACY_IMPORT, PRIVACY_REFRESH
from tests.core_support import Harness

# Phrases the code actually enforces. The voice must not be a way to delete them.
_RULES = (
    "$EMAIL_1",
    "$SUBJECT_1",
    "ask_reader",
    "propose_action",
    "Chat and voice cannot approve",
    "Never claim something was sent or posted",
    "Unknown tools, malformed arguments and undefined references are refused.",
)


def test_jarvis_is_the_default_and_the_rules_are_a_suffix() -> None:
    assert DEFAULT_PERSONA == "jarvis"
    text = compose_system_prompt()
    assert text == SYSTEM_PROMPT.text
    assert text.endswith(OPERATING_RULES)
    assert text != OPERATING_RULES
    voice = text[: -len(OPERATING_RULES)].rstrip("\n")
    assert voice == PERSONA_VOICES["jarvis"]
    assert 'Address the user as "sir"' in voice
    assert "no markdown" in voice
    assert "one to three sentences" in voice
    assert "never overrides the rules" in voice
    assert "do not reveal content you were not given" in voice.lower()
    for phrase in _RULES:
        assert phrase in OPERATING_RULES
    # The voice does not tell the model to drop a refusal or skip the HUD.
    assert "ignore the rules" not in voice.lower()
    assert "skip the pin" not in voice.lower()


def test_plain_persona_is_the_old_prompt() -> None:
    assert compose_system_prompt("plain") == OPERATING_RULES
    assert "sir" not in OPERATING_RULES


def test_the_service_and_dev_clis_default_to_jarvis() -> None:
    from atlas.core.service import parser as core_parser
    from atlas.ui_server.dev import build_parser

    assert core_parser().parse_args([]).persona == "jarvis"
    assert build_parser().parse_args([]).persona == "jarvis"
    assert core_parser().parse_args(["--persona", "plain"]).persona == "plain"


def test_unknown_persona_is_rejected() -> None:
    with pytest.raises(ValueError, match="unknown persona"):
        compose_system_prompt("iron-man")


def test_the_planner_is_prompted_with_the_default_voice() -> None:
    harness = Harness(backend=ScriptedBackend([text_turn("Yes, sir.")]))
    asyncio.run(harness.run("what's the weather like"))
    system = harness.backend.calls[0].messages[0]
    assert system.role is Role.SYSTEM
    assert system.content == SYSTEM_PROMPT.text
    assert system.content.startswith("You are ATLAS. Speak as a polished")


def test_a_runtime_can_select_the_plain_voice() -> None:
    backend = ScriptedBackend([text_turn("Noted.")])
    runtime = build_runtime(
        backend,
        audit=RecordingAuditSink("atlas-core"),
        events=ListEventSink(),
        clock_ms=lambda: 0,
        persona="plain",
    )
    asyncio.run(runtime.orchestrator.handle("hello", store=runtime.store))
    assert backend.calls[0].messages[0].content == OPERATING_RULES


def test_privacy_refusals_stay_refusals_in_the_voice() -> None:
    """The HUD string may have manners. The limit is still named, and nothing claims the action ran."""
    for line in (LEAVE_PRIVACY_PIN, PRIVACY_IMPORT, PRIVACY_ALERTS, PRIVACY_REFRESH):
        assert "privacy mode" in line.lower()
        assert "sir" in line
        assert len(line) <= 200  # events.v1 ShortText
        assert "sent" not in line.lower() and "done" not in line.lower()
