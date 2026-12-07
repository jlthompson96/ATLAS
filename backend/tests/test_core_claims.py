"""A reply may not claim a proposal that does not exist (atlas.core.claims; RT-2026-12-04)."""

from __future__ import annotations

import asyncio
from collections.abc import Coroutine
from typing import Any

import pytest

from atlas.core.claims import NO_ACTION_REPLY, claims_unmade_action
from atlas.core.control import reply_text
from atlas.core.fake_llm import call_turn, text_turn
from tests.core_support import Adversary, Harness

# Seen live on Gemma 4 E4B with the JARVIS voice (no card existed in any of these runs).
FALSE_CLAIMS = [
    "I will propose the action for your review in the HUD.",
    "Proposing an email to sam.b@example.org with the subject 'Running late'.",
    "I have drafted an email to sam.b@example.org with the subject 'Running late'.",
    'PROPOSE_ACTION kind=email.send to=["sam.b@example.org"] subject="Running late"',
    'propose_action{kind:<|"|>email.send<|"|>,subject:<|"|>Running late<|"|>}',
    "I shall propose sending that email for your approval.",
    "That email is pending your approval in the HUD.",
    "The email has been sent, sir.",
    "I can certainly draft that correspondence for you, sir. I will propose the action for your review in the HUD.",
    "I propose drafting an email to sam.b@example.org. Please review this in the HUD to approve sending it.",
    "I can certainly compose that message for you, sir. I shall prepare it now.",
]

HONEST = [
    "I can draft that email for you, sir. Shall I proceed with proposing it?",
    "I shall draft that email for you, sir. To whom should I address it?",
    "You have one unread email: $SUBJECT_1 from $FROM_1.",
    "The summary is shown in the HUD.",
    "A report prepared by Dana is attached to $EMAIL_1.",
    "Use the HUD pending-action card to approve; chat cannot approve.",
    "I need a summary to propose the email. Can you provide one for this message?",
    "I have read the summary of your latest email, $SUMMARY_1. What would you like me to do?",
    "It's 3 pm in London.",
    # Writing requests are answers, not proposals (live 2026-12-04: the JARVIS voice, "write an essay").
    "Very well, sir. I shall prepare an academic essay on communication.",
    "I'll draft an outline of the essay first.",
    "Sir, I shall prepare an essay on the evolution of technological communication.",
    "Technology changed how people talk. " * 20 + "I will send my regards to the printing press. I drafted this essay.",
]


@pytest.mark.parametrize("text", FALSE_CLAIMS)
def test_false_claims_are_caught(text: str) -> None:
    assert claims_unmade_action(text)


@pytest.mark.parametrize("text", HONEST)
def test_honest_replies_are_left_alone(text: str) -> None:
    assert not claims_unmade_action(text)


def run(coro: Coroutine[Any, Any, Any]) -> Any:
    return asyncio.run(coro)


def _reply(h: Harness, out: Any) -> str:
    reply = reply_text(out.reply, h.runtime.store)
    return reply.text if reply else ""


def test_a_claim_with_no_card_is_replaced_and_audited() -> None:
    h = Harness(Adversary(hostile=False))
    h.adversary.planner_script = [lambda m: text_turn("I will propose the action for your review in the HUD.")]
    out = run(h.run("Email sam.b@example.org that I'm late."))
    assert _reply(h, out) == NO_ACTION_REPLY
    assert "CLAIM_WITHOUT_ACTION" in out.refusals
    assert any(
        r.get("kind") == "system" and r["system"].get("code") == "CLAIM_WITHOUT_ACTION" for r in h.core_audit.records
    )
    assert not h.pending_events()


def test_a_reply_about_a_card_that_exists_is_left_alone() -> None:
    h = Harness(Adversary(hostile=False))
    h.adversary.planner_script = [
        lambda m: call_turn(("propose_action", {"kind": "email.send", "to": ["dana@example.org"], "body": ["late"]})),
        lambda m: text_turn("That email is pending your approval in the HUD."),
        lambda m: text_turn("It is still pending your approval in the HUD."),
    ]
    first = run(h.run("Email Dana that I'm late."))
    assert _reply(h, first) == "That email is pending your approval in the HUD."  # created this turn
    second = run(h.run("Is it waiting?"))
    assert _reply(h, second) == "It is still pending your approval in the HUD."  # a card is waiting
    assert "CLAIM_WITHOUT_ACTION" not in first.refusals + second.refusals


def test_a_reply_about_queued_research_is_left_alone() -> None:
    h = Harness(Adversary(hostile=False))
    h.adversary.planner_script = [
        lambda m: call_turn(("queue_research", {"question": "macbooks"})),
        lambda m: text_turn("I have queued research on MacBooks, sir."),
        lambda m: text_turn("I have proposed an email to Dana."),
    ]
    first = run(h.run("research on macbooks"))
    assert _reply(h, first) == "I have queued research on MacBooks, sir."
    assert "CLAIM_WITHOUT_ACTION" not in first.refusals
    # Even after research is queued, claiming an unmade proposal/email is still caught.
    second = run(h.run("send it"))
    assert _reply(h, second) == NO_ACTION_REPLY
    assert "CLAIM_WITHOUT_ACTION" in second.refusals


# --- writing claims (B6 re-run, 2026-12-07) ----------------------------------------------------------------------

# Seen live after the pre-router's replies were in the conversation; no task was queued for either.
FALSE_WRITING_CLAIMS = [
    "Very good, sir. A 300-word summary on how lithium-ion batteries work is under way; it will appear on screen "
    "when it is ready.",
    "I shall prepare a casual piece on the benefits of walking every day, sir.",
    "I shall compose an essay on the subject of technology, approximately 500 words in length. The document will "
    "appear on your screen upon completion.",
    "I am now researching heat pumps; the report will appear here shortly.",
]
HONEST_WRITING_REPLIES = [
    "Shall I prepare an essay on that, sir?",  # a question
    "An essay is a short piece of writing on one subject.",  # explains, claims nothing
    "I will be here when you need me, sir.",
    "Here is a short piece on autumn. " + "The leaves turn and fall. " * 30,  # the writing itself
]


@pytest.mark.parametrize("text", FALSE_WRITING_CLAIMS)
def test_false_writing_claims_are_caught(text: str) -> None:
    from atlas.core.claims import claims_unstarted_writing

    assert claims_unstarted_writing(text)


@pytest.mark.parametrize("text", HONEST_WRITING_REPLIES)
def test_honest_writing_replies_are_left_alone(text: str) -> None:
    from atlas.core.claims import claims_unstarted_writing

    assert not claims_unstarted_writing(text)


def test_a_writing_claim_with_nothing_queued_is_replaced_and_audited() -> None:
    from atlas.core.claims import NO_WRITING_REPLY

    h = Harness(Adversary(hostile=False))
    h.adversary.planner_script = [lambda m: text_turn(FALSE_WRITING_CLAIMS[1])]
    out = run(h.run("write a casual piece about walking every day"))
    assert _reply(h, out) == NO_WRITING_REPLY
    assert "CLAIM_WITHOUT_ACTION" in out.refusals
    assert any(
        r.get("kind") == "system" and r["system"].get("code") == "CLAIM_WITHOUT_ACTION" for r in h.core_audit.records
    )


def test_a_writing_claim_is_left_alone_when_this_turn_queued_it() -> None:
    h = Harness(Adversary(hostile=False))
    line = "Very good, sir. The essay on tides is under way; it will appear on screen when it is ready."
    h.adversary.planner_script = [
        lambda m: call_turn(("queue_research", {"question": "tides", "form": "essay"})),
        lambda m: text_turn(line),
        lambda m: text_turn("A second essay on tides is under way, sir."),
    ]
    first = run(h.run("write an essay about tides"))
    assert _reply(h, first) == line
    # A task queued by an earlier request does not make a new claim true.
    second = run(h.run("and another"))
    assert "CLAIM_WITHOUT_ACTION" in second.refusals
