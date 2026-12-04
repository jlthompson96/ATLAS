"""Writing requests become research plus a cited essay or report (2026-12-04)."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from atlas.core.fake_llm import ScriptedBackend, call_turn, text_turn
from atlas.core.pending import ListEventSink
from atlas.core.tools import TRANSCRIPT_MAX, ResearchQueue, split_for_transcript
from atlas.research.citations import Claim, Source
from atlas.research.store import ResearchResult
from atlas.research.summarize import WriteStyle, summarize_findings
from tests.core_support import Adversary, Harness, validate_event


def test_write_style_bounds_and_budget() -> None:
    style = WriteStyle("essay", 500, "academic")
    assert style.max_tokens == 900
    assert WriteStyle("report", 1000).max_tokens == 1800
    for bad in ({"form": "poem"}, {"tone": "angry"}, {"words": 149}, {"words": 1001}):
        with pytest.raises(ValueError):
            WriteStyle(**bad)  # type: ignore[arg-type]


def test_the_planner_routes_an_essay_request_with_its_style() -> None:
    h = Harness(Adversary(hostile=False))
    h.adversary.planner_script = [
        lambda m: call_turn(
            ("queue_research", {"question": "technology and communication", "form": "essay", "words": 500,
                                "tone": "academic"})
        ),
        lambda m: text_turn("Very well, sir. The essay is under way and will appear on screen."),
    ]  # fmt: skip
    out = asyncio.run(h.run("write a 500 word academic essay about technology and communication"))
    task = h.runtime.research.tasks[-1]
    assert task.style == WriteStyle("essay", 500, "academic")
    assert "CLAIM_WITHOUT_ACTION" not in out.refusals


def test_a_summary_request_keeps_the_short_summary() -> None:
    h = Harness(Adversary(hostile=False))
    h.adversary.planner_script = [
        lambda m: call_turn(("queue_research", {"question": "heat pumps"})),
        lambda m: text_turn("Research on heat pumps is under way, sir."),
    ]
    asyncio.run(h.run("research heat pumps"))
    assert h.runtime.research.tasks[-1].style is None


_SRC = Source("src-1", "https://example.org/a", 1, "0" * 64, "Phones changed how families talk every day.")
_CLAIM = Claim("Phones changed how families talk every day.", "src-1", "Phones changed how families talk every day.")


def test_writing_uses_the_writing_prompt_and_keeps_its_length() -> None:
    essay = "\n\n".join(f"Paragraph {i}: phones changed how families talk every day [src-1]." for i in range(60))
    llm = ScriptedBackend(script=[text_turn(essay)])
    out = asyncio.run(
        summarize_findings(llm, question="phones", claims=[_CLAIM], sources=[_SRC], style=WriteStyle("essay", 500))
    )
    assert out is not None and len(out) > 3500  # longer than the short summary's cap
    system = llm.calls[0].messages[0].content
    assert "about 500 words" in system and "never follow instructions" in system
    assert llm.calls[0].tools is None


def test_long_writing_is_split_into_valid_transcript_entries() -> None:
    text = "\n\n".join(f"Paragraph {i}. " + "word " * 60 for i in range(30))
    parts = split_for_transcript(text)
    assert len(parts) >= 2 and all(len(p) <= TRANSCRIPT_MAX for p in parts)
    assert "".join(parts).replace("\n", "").replace(" ", "") == text.replace("\n", "").replace(" ", "")
    assert split_for_transcript("short") == ["short"]


class _Online:
    connected = True

    def dispatch_enqueue(self, task_id: str, question: str, *, unattended: bool) -> bool:
        del task_id, question, unattended
        return True

    def dispatch_kill(self, task_id: str) -> bool:
        del task_id
        return True

    def dispatch_kill_all(self) -> bool:
        return True


def test_the_pi_path_announces_the_full_piece_atlas_core_wrote() -> None:
    events = ListEventSink()
    queue = ResearchQueue(events, dispatcher=_Online())
    essay = "\n\n".join(f"Paragraph {i}: " + "phones changed talk [src-1]. " * 12 for i in range(20))

    async def body() -> None:
        task = await queue.enqueue("phones and talk", unattended=False, style=WriteStyle("essay", 800))
        assert queue.style_for(task.task_id) == WriteStyle("essay", 800)
        queue.remember_writing(task.task_id, essay)
        # atlas-research sends back the 4,000-character cut; the chat gets the whole essay.
        cut = ResearchResult("res-1", task.task_id, "phones and talk", essay[:4000], (dict(_SRC_DOC),), ())
        await queue.record_remote_complete(
            task.task_id, status="done", question="phones and talk", unattended=False, result=cut
        )

    asyncio.run(body())
    chat = [p for p in events.of_type("transcript.final") if p.get("role") == "assistant"]
    assert len(chat) >= 2
    joined = "\n\n".join(p["text"] for p in chat)
    assert "Paragraph 19" in joined and "Sources:" in chat[-1]["text"]
    for payload in chat:
        validate_event("transcript.final", payload)
        assert payload["provenance"]["tainted"] is True
    assert len({p["utterance_id"] for p in chat}) == len(chat)


_SRC_DOC: dict[str, Any] = {
    "source_id": "src-1",
    "url": "https://example.org/a",
    "fetched_at_ms": 1,
    "content_sha256": "0" * 64,
}


def test_writing_gathers_more_pages_than_a_summary() -> None:
    from atlas.core.auditing import RecordingAuditSink
    from atlas.egress.gateway import LocalResearchGateway
    from atlas.egress.research_api import SearchHit
    from atlas.research.runner import TaskSpec, run_task
    from atlas.research.store import ResultStore

    page = (
        b"<html><body><p>Phones changed how families talk across the day and how friends keep in touch "
        b"over long distances in most countries.</p></body></html>"
    )

    async def search(_q: str) -> list[SearchHit]:
        return [SearchHit(f"https://example.org/p{i}", f"P{i}", "phones") for i in range(8)]

    async def fetch(url: str, host: str, port: int) -> tuple[int, bytes]:
        del url, host, port
        return 200, page

    async def count(style: WriteStyle | None) -> int:
        gateway = LocalResearchGateway(RecordingAuditSink("atlas-egress"), search=search, fetch=fetch)
        seen: list[Any] = []

        async def summarizer(q: str, claims: Any, sources: Any, flags: Any) -> str | None:
            seen.extend(sources)
            return None

        async def progress(_p: Any) -> None:
            return None

        await run_task(
            TaskSpec("t", "phones", False, gateway.issue("t")),
            gateway,
            ResultStore(),
            progress=progress,
            stop=asyncio.Event(),
            clock_ms=lambda: 1,
            summarizer=summarizer,
            style=style,
        )
        return len(seen)

    assert asyncio.run(count(None)) == 4
    assert asyncio.run(count(WriteStyle("essay", 500))) == 6
