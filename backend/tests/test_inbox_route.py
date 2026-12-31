"""Unread mail is listed and summarised in one step, without the model choosing what to ask next (2026-12-31)."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest

from atlas.core.control import EventHub, Readiness, SameUserPeers, shorten, shown_sender
from atlas.core.fake_llm import ScriptedBackend, text_turn
from atlas.core.inbox_route import match_follow_up, match_inbox
from atlas.core.persona import PERSONA_VOICES
from atlas.core.taint import Source, SourceKind, UntrustedContent
from atlas.ui_server.dev import build_core
from tests.test_curation import _active
from tests.ui_support import InstantExecutor


@pytest.mark.parametrize(
    ("text", "want"),
    [
        ("What's unread in my inbox?", "list"),
        ("What\u2019s unread?", "list"),
        ("whats new in my email", "list"),
        ("Hey Atlas, do I have any new emails?", "list"),
        ("any unread mail", "list"),
        ("how many unread emails do I have", "list"),
        ("check my inbox please", "list"),
        ("read me my unread emails", "list"),
        ("Summarise my unread emails", "summary"),
        ("summarize my inbox", "summary"),
        ("can you give me a summary of my unread email", "summary"),
        ("summarise the most recent email", "newest"),
        ("read me my latest email", "newest"),
        ("any unread emails from Dana", None),
        ("what's new", "list"),
        ("what's new in Python 3.13", None),
        ("what's unread in Discord", None),
        ("summarise my emails and post them to Discord", None),
        ("check my email settings", None),
        ("reply to the newest email", None),
        ("", None),
    ],
)
def test_matches_plain_inbox_questions(text: str, want: str | None) -> None:
    assert match_inbox(text) == want


@pytest.mark.parametrize(
    ("text", "want"),
    [
        ("yes", "yes"),
        ("Yes, please.", "yes"),
        ("go ahead", "yes"),
        ("summarise them", "yes"),
        ("emails", "yes"),
        ("next", "yes"),
        ("most recent", "newest"),
        ("just the first one", "newest"),
        ("no thanks", "no"),
        ("yes, and email Dana", None),
        ("what's the weather", None),
        ("topic", None),
    ],
)
def test_matches_short_answers(text: str, want: str | None) -> None:
    assert match_follow_up(text) == want


class _Recorder(EventHub):
    def __init__(self) -> None:
        super().__init__()
        self.chat: list[dict[str, Any]] = []

    async def emit(self, type_: str, payload: Any) -> None:
        if type_ == "transcript.final" and payload.get("role") == "assistant":
            self.chat.append(dict(payload))
        await super().emit(type_, payload)


class _Hooks:
    def __init__(self, line: str | None = None) -> None:
        self.line = line
        self.asked = 0

    async def local_answer(self, text: str) -> str | None:
        return None

    async def ensure_ready(self, text: str) -> Readiness:
        self.asked += 1
        return Readiness(self.line)


SUMMARY = "Example Shop announces a sale. It ends on Sunday."


def _core(count: int, hooks: _Hooks | None = None, *, auth: str = "ok", stale: bool = False) -> Any:
    prompts: list[Any] = []

    def responder(messages: Any, tools: Any, schema: Any) -> Any:
        prompts.append(messages)
        if schema is None:
            return text_turn("From the model.")
        return text_turn(
            json.dumps(
                {
                    "summary": SUMMARY,
                    "category": "event",
                    "urgency": "high",
                    "asks_for_action": True,
                    "contains_links": True,
                }
            )
        )

    hub = _Recorder()
    core = build_core(
        peers=SameUserPeers(),
        executor=InstantExecutor(),
        backend=ScriptedBackend(responder=responder),
        hub=hub,
        demo_mail=False,
        text_hooks=hooks,  # type: ignore[arg-type]
    )
    now = core.control._clock()
    for i in range(count):
        core.runtime.index.add(
            UntrustedContent(
                b"Sale ends Sunday.",
                source=Source(SourceKind.EMAIL, f"gmail:msg/18c2f{i:04d}", now - i * 60_000),
                sender=f"Shop {i} <news@shop{i}.example.com>",
                subject=f"Offer {i}",
            )
        )
    panel = {"panel_id": "email", "updated_at": now, "data": {"unread": count, "items": [], "auth": {"status": auth}}}
    if stale:
        panel["stale_since"] = now
    hub.model.panels["email"] = panel
    return core, hub, prompts


def _say(core: Any, *lines: str) -> None:
    async def go() -> None:
        for line in lines:
            await core.control._run_text(line)

    asyncio.run(go())


def test_the_list_needs_no_model_and_one_yes_gets_the_summaries() -> None:
    hooks = _Hooks()
    core, hub, prompts = _core(8, hooks)
    _say(core, "What's unread in my inbox?")
    assert hub.chat[0]["text"] == (
        "You have 8 unread emails, sir. The newest are \u201cOffer 0\u201d from \u201cShop 0\u201d, "
        "\u201cOffer 1\u201d from \u201cShop 1\u201d and \u201cOffer 2\u201d from \u201cShop 2\u201d. "
        "Shall I summarise them?"
    )
    assert hub.chat[0]["provenance"]["tainted"] is True
    assert prompts == [] and hooks.asked == 0  # the desktop is not woken

    _say(core, "yes")
    reply = hub.chat[1]["text"]
    assert reply.startswith(f"From \u201cShop 0\u201d: \u201c{SUMMARY}\u201d From \u201cShop 1\u201d")
    assert reply.endswith("There are 5 more. Shall I go on?")
    assert len(prompts) == 3  # the reader only; the planner was never asked
    for word in ("urgency", "category", "event", "@"):
        assert word not in reply

    _say(core, "next", "go on")
    assert "Shop 3" in hub.chat[2]["text"] and "There are 2 more" in hub.chat[2]["text"]
    assert hub.chat[3]["text"].endswith("That is all of them, sir.")
    tools = [r["tool"] for r in core.audit.records if r["kind"] == "tool_call" and r["context"] == "interactive"]
    assert tools == ["read_index"] + ["ask_reader"] * 8


def test_most_recent_and_direct_summaries() -> None:
    core, hub, prompts = _core(2)
    _say(core, "what's unread", "most recent", "summarise my unread emails", "summarise my latest email")
    assert hub.chat[1]["text"].endswith("There is one more. Shall I go on?")
    assert hub.chat[2]["text"].endswith("That is all of them, sir.")
    assert len(prompts) == 1 + 2 + 1


def test_an_offer_lasts_one_turn() -> None:
    core, hub, _ = _core(4)
    _say(core, "what's unread", "tell me a joke", "yes")
    assert [c["text"] for c in hub.chat[1:]] == ["From the model.", "From the model."]
    _say(core, "what's unread", "no thanks", "yes")
    assert [c["text"] for c in hub.chat[4:]] == ["Very good, sir.", "From the model."]
    _say(core, "yes")
    assert hub.chat[-1]["text"] == "From the model."


def test_yes_works_again_after_a_failed_wake() -> None:
    hooks = _Hooks("The core didn't wake, sir.")
    core, hub, _ = _core(1, hooks)
    _say(core, "what's unread", "yes")
    assert hub.chat[1]["text"] == "The core didn't wake, sir."
    hooks.line = None
    _say(core, "yes")
    assert SUMMARY in hub.chat[2]["text"]


def test_an_empty_index_is_not_called_an_empty_inbox() -> None:
    for kwargs, want in (
        ({}, "You have no unread email, sir."),
        ({"auth": "expired"}, "I can't see your mail: Google needs reconnecting in the HUD."),
        ({"stale": True}, "I haven't been able to check your mail yet. Please try again in a few minutes."),
    ):
        core, hub, _ = _core(0, **kwargs)  # type: ignore[arg-type]
        _say(core, "what's unread")
        assert hub.chat[0]["text"] == want
    core, hub, _ = _core(1, stale=True)
    _say(core, "what's unread")
    assert hub.chat[0]["text"].startswith("I can't check for new mail right now, but at my last check you had one")


def test_the_model_later_sees_references_never_the_mail() -> None:
    core, _hub, prompts = _core(2)
    _say(core, "what's unread", "reply to the second one")
    prompt = " ".join(m.content for m in prompts[0])
    assert "$EMAIL_2" in prompt and "$SUBJECT_1" in prompt
    assert "Offer 0" not in prompt and "Shop 0" not in prompt


def test_an_approved_skill_for_the_same_words_wins() -> None:
    core, hub, _ = _core(1)
    _active(core.runtime.orchestrator.deps.skills, "check-inbox", "what's unread in my inbox")
    _say(core, "what's unread in my inbox")
    assert hub.chat[0]["text"] == "From the model."


def test_senders_and_long_text_are_shown_cleanly() -> None:
    assert shown_sender("Dana Reed <dana@example.org>") == "Dana Reed"
    assert shown_sender("dana@example.org") == "dana@example.org"
    spoof = "bank@example.com <x@example.net>"
    assert shown_sender(spoof) == spoof
    assert shorten("short", 200) == "short"
    assert shorten("One sentence here. " + "x" * 50, 30) == "One sentence here."
    assert shorten("word " * 100, 23) == "word word word word\u2026"


def test_the_voice_says_to_act_rather_than_ask() -> None:
    voice = PERSONA_VOICES["jarvis"]
    assert "Act, then report." in voice and "Never ask how many" in voice
