"""Writing requests go to queue_research without the model's help (B6, 2026-12-07: Gemma routed 0 of 10)."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from atlas.core.auditing import RecordingAuditSink
from atlas.core.control import EventHub, SameUserPeers
from atlas.core.fake_llm import ScriptedBackend, text_turn
from atlas.core.writing_route import WritingRequest, acknowledgement, match_writing_request
from atlas.egress.gateway import LocalResearchGateway
from atlas.ui_server.dev import build_core
from tests.ui_support import InstantExecutor


@pytest.mark.parametrize(
    ("text", "want"),
    [
        ("write a 500 word essay about technology", ("technology", "essay", 500, "neutral")),
        (
            "Write me an essay on the history of the printing press.",
            ("the history of the printing press", "essay", 500, "neutral"),
        ),
        (
            "Can you write a report on heat pumps for cold climates?",
            ("heat pumps for cold climates", "report", 500, "neutral"),
        ),
        (
            "Write a short essay about why bees matter for agriculture.",
            ("why bees matter for agriculture", "essay", 500, "neutral"),
        ),
        (
            "Draft a report about the James Webb Space Telescope's discoveries so far.",
            ("the James Webb Space Telescope's discoveries so far", "report", 500, "neutral"),
        ),
        (
            "Write an academic essay on the causes of the 2008 financial crisis.",
            ("the causes of the 2008 financial crisis", "essay", 500, "academic"),
        ),
        (
            "Could you write a casual piece about the benefits of walking every week?",
            None,  # "every week" reads as a schedule: the model decides
        ),
        (
            "Could you write a casual piece about the benefits of walking?",
            ("the benefits of walking", "essay", 500, "casual"),
        ),
        ("Write a 700 word report on desalination technology.", ("desalination technology", "report", 700, "neutral")),
        (
            "Write an essay comparing nuclear and solar power.",
            ("comparing nuclear and solar power", "essay", 500, "neutral"),
        ),
        ("write an essay of 300 words about tides", ("tides", "essay", 300, "neutral")),
        ("I'd like a write-up on mesh routers", None),  # no verb from the list: left to the model
        ("I would like a write-up on mesh routers", ("mesh routers", "report", 500, "neutral")),
        ("write a 50 word essay on cats", ("cats", "essay", 150, "neutral")),
        ("write a 2000-word report on rail freight", ("rail freight", "report", 1000, "neutral")),
    ],
)
def test_matches_plain_writing_requests(text: str, want: tuple[str, str, int, str] | None) -> None:
    got = match_writing_request(text)
    assert (None if got is None else (got.question, got.form, got.words, got.tone)) == want


@pytest.mark.parametrize(
    "text",
    [
        "I need a 300-word summary of how lithium-ion batteries work.",  # a summary, not a write-up
        "write an email to Dana about the meeting",
        "draft a report on sales and post it to Discord",
        "write a report on the markets and send it to me",
        "every morning write a report on the markets",
        "write an essay about that",
        "write an essay on it",
        "write a report on $EMAIL_1",
        "what makes a good essay?",
        "tell me about the report you wrote",
        "write me a poem about autumn",
        "remind me to write an essay on Kant tomorrow",
        "",
        "write an essay on " + "x" * 500,
    ],
)
def test_leaves_everything_else_to_the_model(text: str) -> None:
    assert match_writing_request(text) is None


def test_the_call_is_a_schema_valid_queue_research_call() -> None:
    from atlas.core.schema import strict_json_loads
    from atlas.core.tools import QueueResearch

    req = match_writing_request("write a 500 word essay about technology")
    assert req is not None
    call = req.tool_call("route-1")
    assert call.name == "queue_research"
    QueueResearch.args.validate(strict_json_loads(call.arguments_json))


def test_acknowledgement_only_says_it_is_under_way() -> None:
    req = WritingRequest("technology", "essay", 500, "neutral")
    assert acknowledgement(req, persona="jarvis") == (
        "Very good, sir. A 500-word essay on technology is under way; it will appear on screen when it is ready."
    )
    assert "sir" not in acknowledgement(req, persona="plain")
    long = WritingRequest("x" * 200, "report", 500, "neutral")
    assert len(acknowledgement(long, persona="plain")) < 200


class _Recorder(EventHub):
    def __init__(self) -> None:
        super().__init__()
        self.seen: list[tuple[str, dict[str, Any]]] = []

    async def emit(self, type_: str, payload: Any) -> None:
        self.seen.append((type_, dict(payload)))
        await super().emit(type_, payload)

    def chat(self) -> list[str]:
        return [p["text"] for t, p in self.seen if t == "transcript.final" and p.get("role") == "assistant"]


def _core(*, research: bool) -> tuple[Any, _Recorder, list[int]]:
    model_calls: list[int] = []

    def responder(messages: Any, tools: Any, schema: Any) -> Any:
        model_calls.append(1 if tools else 0)  # 1: a planner step (it has tools); 0: a research summary
        return text_turn("I shall compose an essay forthwith.")

    hub = _Recorder()
    kwargs: dict[str, Any] = (
        {"research_gateway": LocalResearchGateway(RecordingAuditSink("atlas-egress"))}
        if research
        else {"research_unavailable": "Web research is off on this dev server."}
    )
    core = build_core(
        peers=SameUserPeers(),
        executor=InstantExecutor(),
        backend=ScriptedBackend(responder=responder),
        hub=hub,
        demo_mail=False,
        **kwargs,
    )
    return core, hub, model_calls


def test_a_writing_request_is_queued_through_policy_and_audit_without_the_planner() -> None:
    core, hub, model_calls = _core(research=True)

    async def go() -> None:
        await core.control._run_text("write a 500 word essay about technology")

    asyncio.run(go())
    assert 1 not in model_calls  # the planner never ran (a research summary may have)
    calls = [r for r in core.audit.records if r["kind"] == "tool_call"]
    assert [(r["tool"], r["result"]["status"]) for r in calls][:1] == [("queue_research", "ok")]
    assert calls[0]["context"] == "interactive"
    statuses = [p["status"] for t, p in hub.seen if t == "task.progress"]
    assert statuses[:1] == ["queued"]
    assert hub.chat()[0] == (
        "Very good, sir. A 500-word essay on technology is under way; it will appear on screen when it is ready."
    )


def test_without_research_it_says_nothing_was_queued() -> None:
    core, hub, model_calls = _core(research=False)

    asyncio.run(core.control._run_text("Draft a report about heat pumps."))
    assert 1 not in model_calls
    calls = [r for r in core.audit.records if r["kind"] == "tool_call"]
    assert [(r["tool"], r["result"].get("code")) for r in calls] == [("queue_research", "NOT_AVAILABLE")]
    assert "Web research is not running here, so nothing was queued." in hub.chat()
    assert not any("under way" in line for line in hub.chat())


def test_anything_else_still_goes_to_the_model() -> None:
    core, _hub, model_calls = _core(research=True)

    asyncio.run(core.control._run_text("write me a poem about autumn"))
    assert model_calls[:1] == [1]
    assert not [r for r in core.audit.records if r["kind"] == "tool_call"]
