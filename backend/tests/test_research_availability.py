"""Research that cannot run says so (2026-12-04: the Pi had no atlas-research, every task failed as "queued")."""

from __future__ import annotations

import asyncio
from typing import Any

from atlas.core.claims import NO_ACTION_REPLY
from atlas.core.control import reply_text
from atlas.core.fake_llm import call_turn, text_turn
from atlas.core.pending import ListEventSink
from atlas.core.tools import RESEARCH_NOT_CONNECTED, ResearchQueue
from tests.core_support import Adversary, Harness


class _Offline:
    """A remote dispatcher whose atlas-research peer is not connected."""

    connected = False

    def dispatch_enqueue(self, task_id: str, question: str, *, unattended: bool) -> bool:
        del task_id, question, unattended
        return False

    def dispatch_kill(self, task_id: str) -> bool:
        del task_id
        return False

    def dispatch_kill_all(self) -> bool:
        return False


def _statuses(events: ListEventSink) -> list[str]:
    return [p["status"] for p in events.of_type("task.progress")]


def _chat(events: ListEventSink) -> list[str]:
    return [p["text"] for p in events.of_type("transcript.final") if p.get("role") == "assistant"]


def test_without_a_backend_the_queue_still_only_records_queued() -> None:
    events = ListEventSink()
    queue = ResearchQueue(events)
    task = asyncio.run(queue.enqueue("solar panels", unattended=False))
    assert task.dispatched
    assert _statuses(events) == ["queued"]
    assert queue.tasks == [task]


def test_a_server_without_research_fails_the_task_at_once_with_its_line() -> None:
    events = ListEventSink()
    queue = ResearchQueue(events, unavailable="Web research is off on this dev server.")
    task = asyncio.run(queue.enqueue("solar panels", unattended=False))
    assert not task.dispatched
    assert _statuses(events) == ["queued", "failed"]
    assert any(text.startswith("Web research is off on this dev server.") for text in _chat(events))
    assert queue.tasks == []


def test_a_disconnected_research_peer_fails_the_task_and_says_why() -> None:
    events = ListEventSink()
    queue = ResearchQueue(events, dispatcher=_Offline())
    task = asyncio.run(queue.enqueue("solar panels", unattended=False))
    assert not task.dispatched
    assert _statuses(events) == ["queued", "failed"]
    assert any(text.startswith(RESEARCH_NOT_CONNECTED) for text in _chat(events))
    assert queue.tasks == []


def _reply(h: Harness, out: Any) -> str:
    reply = reply_text(out.reply, h.runtime.store)
    return reply.text if reply else ""


def test_the_planner_hears_not_available_and_cannot_claim_it_queued() -> None:
    h = Harness(Adversary(hostile=False))
    h.runtime.research.set_dispatcher(_Offline())
    seen: list[str] = []

    def after_tool(messages: Any) -> Any:
        seen.append(str(messages[-1].content))
        return text_turn("I have queued research on heat pumps, sir.")

    h.adversary.planner_script = [
        lambda m: call_turn(("queue_research", {"question": "heat pumps"})),
        after_tool,
    ]
    out = asyncio.run(h.run("research heat pumps"))
    assert "NOT_AVAILABLE" in out.refusals
    assert seen and "research unavailable" in seen[0]
    assert _reply(h, out) == NO_ACTION_REPLY  # "I have queued" is not true, so the guard replaces it


# --- why a run failed, and trying past refused pages (runner) ---------------------------------------

_GOOD = (
    b"<html><body><h1>Heat pumps</h1><p>Heat pumps move heat from outside air into a home and use far less "
    b"electricity than resistance heaters in most climates across the year.</p></body></html>"
)


def _run(search: Any, fetch: Any) -> tuple[str, list[str], list[Any]]:
    from atlas.core.auditing import RecordingAuditSink
    from atlas.egress.gateway import LocalResearchGateway
    from atlas.research.runner import TaskSpec, run_task
    from atlas.research.store import ResultStore

    gateway = LocalResearchGateway(RecordingAuditSink("atlas-egress"), search=search, fetch=fetch)
    store = ResultStore()
    reasons: list[str] = []
    fetched: list[Any] = []

    async def summarizer(question: str, claims: Any, sources: Any, flags: Any) -> str | None:
        del question, claims, flags
        fetched.extend(sources)
        return None

    async def progress(payload: Any) -> None:
        del payload

    async def body() -> str:
        token = gateway.issue("t1")
        return await run_task(
            TaskSpec("t1", "heat pumps", False, token),
            gateway,
            store,
            progress=progress,
            stop=asyncio.Event(),
            clock_ms=lambda: 1_700_000_000_000,
            summarizer=summarizer,
            on_failure=reasons.append,
        )

    return asyncio.run(body()), reasons, fetched


def _hits(n: int) -> Any:
    from atlas.egress.research_api import SearchHit

    async def search(_query: str) -> list[SearchHit]:
        return [SearchHit(f"https://example.org/page-{i}", f"Page {i}", "heat pumps") for i in range(n)]

    return search


def test_the_runner_keeps_trying_past_refused_pages() -> None:
    async def fetch(url: str, host: str, port: int) -> tuple[int, bytes]:
        del host, port
        n = int(url.rsplit("-", 1)[1])
        return (403, b"<html><body>Access denied</body></html>") if n < 3 else (200, _GOOD)

    status, reasons, sources = _run(_hits(8), fetch)
    assert status == "done" and not reasons
    assert [s.url for s in sources] == [f"https://example.org/page-{i}" for i in (3, 4, 5, 6)]  # 4 usable, then stop


def test_a_run_where_every_page_is_refused_says_so() -> None:
    async def fetch(url: str, host: str, port: int) -> tuple[int, bytes]:
        del url, host, port
        return 403, b"<html><body>Access denied</body></html>"

    status, reasons, _ = _run(_hits(3), fetch)
    assert status == "failed"
    assert reasons == ["The search found 3 page(s), but none could be used: 3 refused the request."]


def test_a_search_with_no_results_says_so() -> None:
    async def fetch(url: str, host: str, port: int) -> tuple[int, bytes]:
        raise AssertionError("nothing to fetch")

    status, reasons, _ = _run(_hits(0), fetch)
    assert status == "failed"
    assert reasons == ["The search returned no results for that question."]


def test_a_search_engine_failure_names_the_engine() -> None:
    from atlas.egress.gateway import SearxError

    async def search(_query: str) -> list[Any]:
        raise SearxError("SearXNG unreachable at http://127.0.0.1:8888")

    async def fetch(url: str, host: str, port: int) -> tuple[int, bytes]:
        raise AssertionError("nothing to fetch")

    status, reasons, _ = _run(search, fetch)
    assert status == "failed"
    assert reasons == ["Research could not search: the search engine (SearXNG) did not answer or refused the query."]
