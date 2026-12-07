"""Run one interactive research task: search → fetch → cited LLM summary (PLAN §2.13).

No private data enters this path: the only input is the user's question string. The gateway enforces
budgets, provenance and the private-address block. Kill sets ``stop`` and revokes the capability.
Verified quotes are summarized by the same Mac LLM path the core uses; chat never gets a raw
title/snippet dump.
"""

from __future__ import annotations

import asyncio
import logging
import secrets
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Final

from atlas.egress.research_api import (
    BUDGET_INTERACTIVE,
    BUDGET_UNATTENDED,
    FetchRequest,
    GatewayError,
    ResearchGateway,
    SearchRequest,
)
from atlas.llm.interface import LLMBackend
from atlas.research.citations import Claim, Source, check_summary_citations, collapse_ws, extractive_claims, verify
from atlas.research.page_text import extract_research_text
from atlas.research.store import ResearchResult, ResultStore
from atlas.research.summarize import SUMMARIZE_DEADLINE_S, WriteStyle, short_fallback, summarize_findings
from atlas.research.trail import TrailFn, record, trail_url

log = logging.getLogger("atlas.research")

MAX_FETCHES: Final = 4  # usable pages to gather
MAX_FETCHES_WRITING: Final = 6  # an essay or report needs more to draw on
MAX_STORED_SUMMARY: Final = 4000  # the research.complete limit on the Pi; in-process writing keeps more
MAX_TRIES: Final = 8  # search hits to try for them: many pages refuse a script (403), redirect or are too big
LOW_COVERAGE_HITS: Final = 2

ProgressFn = Callable[[Mapping[str, Any]], Awaitable[None]]
FailureFn = Callable[[str], None]

# Why a task failed, for the chat line. Codes come from the gateway; no page text is ever in these.
_SEARCH_FAILURE: Final = {
    "SEARCH_FAILED": "the search engine (SearXNG) did not answer or refused the query",
    "SEARCH_UNCONFIGURED": "no search engine is configured for research",
    "BAD_QUERY": "the question could not be used as a search query",
}
_SKIP_LABELS: Final = {
    "refused": "refused the request",
    "redirect": "redirected elsewhere (not followed)",
    "failed": "could not be downloaded",
    "unreadable": "had no readable text",
}


UNLINKED_NOTE: Final = (
    "\n\n(Some statements above aren't linked to a fetched source: they have no [src-N] "
    "or an [unverified] one. Treat them as the model's own words.)"
)


def checked_narrative(narrative: str, evidence_ids: set[str]) -> tuple[str, bool]:
    """The model's narrative with unknown [src-N] marked and, if too little is linked, the note (review F7).

    Returns the text and whether enough statements are linked to stored source text.
    """
    cited = check_summary_citations(narrative, evidence_ids)
    log.info(
        "research summary citations: %d/%d statements linked, %d unknown id(s)",
        cited.linked,
        cited.statements,
        len(cited.unknown_ids),
    )
    return (cited.text if cited.ok else cited.text + UNLINKED_NOTE), cited.ok


def search_failure_line(code: str) -> str:
    if code.startswith("BUDGET_"):
        return "Research stopped: the task's budget ran out before the search."
    return "Research could not search: " + _SEARCH_FAILURE.get(code, f"the search failed ({code})") + "."


def fetch_failure_line(n_hits: int, skipped: Mapping[str, int]) -> str:
    if n_hits == 0:
        return "The search returned no results for that question."
    parts = [f"{n} {_SKIP_LABELS[k]}" for k, n in skipped.items() if n and k in _SKIP_LABELS]
    detail = ": " + ", ".join(parts) if parts else ""
    return f"The search found {n_hits} page(s), but none could be used{detail}."


SummarizerFn = Callable[[str, Sequence[Claim], Sequence[Source], Sequence[str]], Awaitable[str | None]]


@dataclass
class TaskSpec:
    task_id: str
    question: str
    unattended: bool
    token: str


async def run_task(
    spec: TaskSpec,
    gateway: ResearchGateway,
    store: ResultStore,
    *,
    progress: ProgressFn,
    stop: asyncio.Event,
    clock_ms: Callable[[], int],
    llm: LLMBackend | None = None,
    summarizer: SummarizerFn | None = None,
    on_failure: FailureFn | None = None,
    style: WriteStyle | None = None,
    trail: TrailFn | None = None,
) -> str:
    """Drive one task to ``done``, ``failed`` or ``killed``. Returns that final status.

    On ``failed``, ``on_failure`` (if given) gets one plain line saying why, for the chat. ``trail`` (if given) gets
    one ``TrailEntry`` per step (events.v1 1.12.0): the query, page addresses, counts, codes and timings, never text.
    """
    budget = dict(BUDGET_UNATTENDED if spec.unattended else BUDGET_INTERACTIVE)
    # task.progress Budget has steps/time_s/tokens/bytes — drop pages before emitting.
    emit_budget = {k: budget[k] for k in ("steps", "time_s", "tokens", "bytes")}
    used = {"steps": 0, "time_s": 0, "tokens": 0, "bytes": 0}
    flags: list[str] = []
    started = clock_ms()

    async def emit(
        status: str, *, step: int, result_ref: str | None = None, extra_flags: list[str] | None = None
    ) -> None:
        used["time_s"] = max(0, (clock_ms() - started) // 1000)
        used["steps"] = step
        payload: dict[str, Any] = {
            "task_id": spec.task_id,
            "kind": "research",
            "status": status,
            "title": spec.question[:120],
            "redacted": False,
            "step": step,
            "budget": dict(emit_budget),
            "used": dict(used),
            "unattended": spec.unattended,
        }
        all_flags = list(dict.fromkeys([*(extra_flags or []), *flags]))
        if all_flags:
            payload["flags"] = all_flags[:4]
        if result_ref is not None:
            payload["result_ref"] = result_ref
        await progress(payload)

    async def note(kind: str, *, step: int, **fields: Any) -> None:
        await record(trail, {"at": clock_ms(), "step": step, "kind": kind, **fields})

    def ms_since(t0: float) -> int:
        return max(0, int((time.monotonic() - t0) * 1000))

    async def finish(code: str, *, step: int, n_sources: int | None = None) -> None:
        extra: dict[str, Any] = {} if n_sources is None else {"counts": {"sources": n_sources}}
        await note("finished", step=step, code=code, **extra)

    await note("started", step=0, unattended=spec.unattended)
    await emit("running", step=0)
    if stop.is_set():
        await emit("killed", step=0)
        await finish("KILLED", step=0)
        return "killed"

    query = spec.question[:200]
    t_search = time.monotonic()
    try:
        hits = await gateway.search(SearchRequest(task_id=spec.task_id, query=spec.question, token=spec.token))
    except GatewayError as exc:
        if exc.reason == "kill_switch" or stop.is_set():
            await emit("killed", step=1)
            await finish("KILL_SWITCH" if exc.reason == "kill_switch" else "KILLED", step=1)
            return "killed"
        log.warning("research search failed: %s", exc.code)
        await note("search", step=1, query=query, code=exc.code, ms=ms_since(t_search))
        if on_failure is not None:
            on_failure(search_failure_line(exc.code))
        await emit("failed", step=1)
        await finish("FAILED", step=1)
        return "failed"

    used["steps"] = 1
    await note("search", step=1, query=query, hits=min(len(hits), 1000), ms=ms_since(t_search))
    if len(hits) < LOW_COVERAGE_HITS:
        flags.append("low_source_coverage")
    await emit("running", step=1)

    sources: list[Source] = []
    skipped = {"refused": 0, "redirect": 0, "failed": 0, "unreadable": 0}
    step = 1
    wanted = MAX_FETCHES_WRITING if style is not None else MAX_FETCHES
    for hit in hits[:MAX_TRIES]:
        if len(sources) >= wanted:
            break
        if stop.is_set():
            await emit("killed", step=step)
            await finish("KILLED", step=step)
            return "killed"
        step += 1
        where = {"url": u} if (u := trail_url(hit.url)) else {}
        t_fetch = time.monotonic()
        try:
            page = await gateway.fetch(FetchRequest(task_id=spec.task_id, url=hit.url, token=spec.token))
        except GatewayError as exc:
            if exc.reason == "kill_switch" or stop.is_set():
                await emit("killed", step=step)
                await finish("KILL_SWITCH" if exc.reason == "kill_switch" else "KILLED", step=step)
                return "killed"
            # The page's address is in the trail (sensitive, never logged); the journal keeps the code only.
            log.info("research fetch skipped: %s", exc.code)
            await note("skip", step=step, code=exc.code, ms=ms_since(t_fetch), **where)
            if exc.code.startswith("BUDGET_"):
                break  # the gateway will refuse every further fetch too
            skipped["redirect" if exc.code == "REDIRECT" else "failed"] += 1
            await emit("running", step=step)
            continue
        used["bytes"] = min(emit_budget["bytes"], used["bytes"] + len(page.body))
        if u := trail_url(page.url):
            where = {"url": u}
        extracted = await asyncio.to_thread(extract_research_text, page.body, status=page.status)
        if extracted is None:
            log.info("research fetch skipped: non_content")
            refused = 400 <= page.status < 500
            status = {"http_status": page.status} if 400 <= page.status <= 599 else {}
            await note(
                "skip", step=step, code="REFUSED" if refused else "UNREADABLE", ms=ms_since(t_fetch), **status, **where
            )
            skipped["refused" if refused else "unreadable"] += 1
            await emit("running", step=step)
            continue
        text = collapse_ws(extracted.text)
        if not text:
            log.info("research fetch skipped: empty_text")
            await note("skip", step=step, code="EMPTY_TEXT", ms=ms_since(t_fetch), **where)
            skipped["unreadable"] += 1
            await emit("running", step=step)
            continue
        sid = f"src-{len(sources) + 1}"
        await note("fetch", step=step, source_id=sid, bytes=len(page.body), ms=ms_since(t_fetch), **where)
        sources.append(
            Source(
                source_id=sid,
                url=page.url,
                fetched_at_ms=clock_ms(),
                content_sha256=page.content_sha256,
                text=text,
            )
        )
        await emit("running", step=step)

    if len(sources) < LOW_COVERAGE_HITS:
        flags.append("low_source_coverage")
    if not sources:
        if on_failure is not None:
            on_failure(fetch_failure_line(len(hits), skipped))
        await emit("failed", step=step, extra_flags=flags)
        await finish("NO_SOURCES", step=step, n_sources=0)
        return "failed"

    claims = extractive_claims(sources, question=spec.question)
    report = verify(claims, {s.source_id: s for s in sources})
    if report.failures:
        flags.append("citation_failures")
    counted = {"claims": len(claims), "verified": len(report.claims), "sources": len(sources)}
    await note("checked", step=step, counts={k: min(v, 10_000) for k, v in counted.items()})

    if stop.is_set():
        await emit("killed", step=step)
        await finish("KILLED", step=step, n_sources=len(sources))
        return "killed"
    t_summary = time.monotonic()

    # Chat-facing body: LLM narrative over verified quotes, else a short non-raw fallback.
    if summarizer is not None:
        narrative = await summarizer(spec.question, report.claims, sources, flags)
    else:
        narrative = await summarize_findings(
            llm,
            question=spec.question,
            claims=report.claims,
            sources=sources,
            flags=flags,
            deadline=time.monotonic() + SUMMARIZE_DEADLINE_S,
            style=style,
        )
    if stop.is_set():
        await emit("killed", step=step)
        await finish("KILLED", step=step, n_sources=len(sources))
        return "killed"
    if narrative is None:
        summary = short_fallback(spec.question, n_sources=len(sources), flags=flags)
        await note("summarized", step=step, fallback=True, ms=ms_since(t_summary))
    else:
        # The model's [src-N] markers must name the evidence it was given, and its statements must be
        # linked to that stored text (review F7; the extractive check above only proves the quotes exist).
        evidence_ids = {c.source_id for c in report.claims}
        cited = check_summary_citations(narrative, evidence_ids)
        await note(
            "summarized",
            step=step,
            fallback=False,
            ms=ms_since(t_summary),
            counts={"statements": min(cited.statements, 10_000), "linked": min(cited.linked, 10_000)},
        )
        narrative, linked_ok = checked_narrative(narrative, evidence_ids)
        if not linked_ok and "citation_failures" not in flags:
            flags.append("citation_failures")
        summary = f"Research finished: {spec.question[:120]}\n\n{narrative}"

    result_id = "res-" + secrets.token_hex(6)
    store.put(
        ResearchResult(
            result_id=result_id,
            task_id=spec.task_id,
            question=spec.question,
            summary=summary[: MAX_STORED_SUMMARY if style is None else max(MAX_STORED_SUMMARY, style.max_chars + 600)],
            sources=tuple(
                {
                    "source_id": s.source_id,
                    "url": s.url,
                    "fetched_at_ms": s.fetched_at_ms,
                    "content_sha256": s.content_sha256,
                }
                for s in sources
            ),
            flags=tuple(flags),
        )
    )
    await emit("done", step=step, result_ref=result_id, extra_flags=flags)
    await finish("DONE", step=step, n_sources=len(sources))
    return "done"
