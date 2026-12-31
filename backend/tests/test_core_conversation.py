"""Conversation mode: which lines are conversation, and that such a turn can do less than a planner turn, never more."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from atlas.core.control import SameUserPeers
from atlas.core.conversation import (
    MAX_CONVERSATION_TURNS,
    MAX_HISTORY_CHARS,
    conversation_prompt,
    is_conversation,
    recent_history,
    wants_tools,
)
from atlas.core.fake_llm import ScriptedBackend, Turn, call_turn, text_turn
from atlas.core.prompt import TrustedText
from atlas.core.taint import Provenance, Source, SourceKind, TaintedStr
from atlas.ui_server.dev import CoreStack, build_core
from tests.ui_support import InstantExecutor

TALK = [
    "hey atlas",
    "I'm pretty wiped out, long day",
    "my boss moved the deadline up again",
    "what would you do",
    "do you think a hot dog is a sandwich",
    "tell me a short story about a lighthouse",
    "why is the sky dark at night",
    "how are you doing today?",
    "thanks, atlas!",
    "tell me a joke",
]
PLANNER = [
    "what's unread in my inbox",
    "is Dana coming on Saturday?",
    "did anyone write to me about the car",
    "send Dana an email",
    "post that to discord",
    "remind me to stretch",
    "how's my portfolio",
    "do I need an umbrella",
    "who won the game last night",
    "what's the latest news",
    "how did I sleep",
    "write an essay about lighthouses",
    "what did we talk about yesterday",
    "am I free at 3",
    "look up lighthouse history",
    "what is in $EMAIL_1",
    "remember that I like tea",
    "",
]


@pytest.mark.parametrize("line", TALK)
def test_plain_talk_is_conversation(line: str) -> None:
    assert is_conversation(line)


@pytest.mark.parametrize("line", PLANNER)
def test_data_live_facts_and_actions_go_to_the_planner(line: str) -> None:
    assert not is_conversation(line)


def test_a_follow_up_to_data_goes_to_the_planner_but_thanks_does_not() -> None:
    assert not is_conversation("and the second one?", after_data=True)
    assert not is_conversation("what would you do", after_data=True)
    assert is_conversation("thanks!", after_data=True)


@pytest.mark.parametrize(
    "reply",
    [
        "NEEDS_TOOLS",
        "needs tools.",
        "I don't have access to your emails.",
        "I can\u2019t check your calendar from here.",
    ],
)
def test_a_reply_that_needs_the_planner_is_recognised(reply: str) -> None:
    assert wants_tools(reply)


def test_an_ordinary_reply_is_not_mistaken_for_one() -> None:
    assert not wants_tools("I can't say I blame you. That deadline was never real.")


def test_history_keeps_the_newest_turns_that_fit() -> None:
    many = [(f"u{i}", (TrustedText("ok"),)) for i in range(30)]
    assert [u for u, _ in recent_history(many)] == [f"u{i}" for i in range(30 - MAX_CONVERSATION_TURNS, 30)]
    big = [(f"u{i}", (TrustedText("x" * (MAX_HISTORY_CHARS // 2 - 10)),)) for i in range(5)]
    assert [u for u, _ in recent_history(big)] == ["u3", "u4"]


def test_the_prompt_follows_the_persona() -> None:
    assert '"sir"' in conversation_prompt("jarvis") and '"sir"' not in conversation_prompt("plain")
    with pytest.raises(ValueError):
        conversation_prompt("nobody")


class Model:
    """Answers conversation turns (no tools offered) with ``talk`` and planner turns with ``plan``."""

    def __init__(self, talk: Turn, plan: Turn | None = None) -> None:
        self.talk, self.plan = talk, plan or text_turn("From the planner.")
        self.calls: list[tuple[bool, list[Any]]] = []
        self.backend = ScriptedBackend(responder=self.answer)

    def answer(self, messages: Any, tools: Any, schema: Any) -> Turn:
        self.calls.append((bool(tools), list(messages)))
        return self.plan if tools else self.talk

    def core(self) -> CoreStack:
        return build_core(peers=SameUserPeers(), executor=InstantExecutor(), backend=self.backend, demo_mail=False)


def ask(core: CoreStack, *lines: str) -> list[str]:
    async def go() -> list[str]:
        return [(await core.control._ask(line)).text for line in lines]

    return asyncio.run(go())


def test_talk_gets_the_conversation_prompt_and_no_tools() -> None:
    model = Model(text_turn("Rough day. What happened?"))
    assert ask(model.core(), "long day") == ["Rough day. What happened?"]
    [(tools, messages)] = model.calls
    assert not tools and messages[0].content == conversation_prompt()


def test_a_request_goes_straight_to_the_planner() -> None:
    model = Model(text_turn("chat"))
    assert ask(model.core(), "is Dana coming on Saturday?") == ["From the planner."]
    assert [tools for tools, _ in model.calls] == [True]


@pytest.mark.parametrize(
    "talk",
    [
        text_turn("NEEDS_TOOLS"),
        text_turn("I have sent the email to Dana."),
        text_turn("I can't see your messages."),
        text_turn("  "),
        call_turn(("propose_action", {"kind": "email.send"})),
    ],
)
def test_a_reply_conversation_may_not_give_is_dropped_and_the_planner_answers(talk: Turn) -> None:
    model = Model(talk)
    core = model.core()
    assert ask(core, "what about the car") == ["From the planner."]
    assert [tools for tools, _ in model.calls] == [False, True]
    assert not core.runtime.proposer.has_pending()


def test_the_conversation_carries_more_than_the_planners_six_turns() -> None:
    model = Model(text_turn("Mm."))
    ask(model.core(), *[f"thought number {i}" for i in range(10)])
    said = [m.content for m in model.calls[-1][1]]
    assert all(f"thought number {i}" in said for i in range(10))


def test_a_turn_that_showed_mail_never_puts_its_text_in_the_conversation() -> None:
    model = Model(text_turn("Any time."), text_turn("The subject is $SUBJECT_1."))
    core = model.core()
    phrase = "Saturday plans at the park"
    core.runtime.store.bind_text(
        "SUBJECT", TaintedStr(phrase, Provenance.of(Source(SourceKind.EMAIL, "gmail:msg/demo1", 1))), "subject"
    )
    first, _, _ = ask(core, "look at my email", "and the other one", "thanks")
    assert phrase in first
    assert [tools for tools, _ in model.calls] == [True, True, False]  # the short follow-up stayed with the planner
    assert phrase not in "\n".join(m.content for m in model.calls[-1][1])
