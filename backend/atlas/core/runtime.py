"""Wiring for the planner side of atlas-core (used by the CLI and tests).

The approval side (``atlas.core.approvals.ApprovalService``) is wired separately on purpose: the
planner runtime shares only the ``PendingActionStore`` with it, and holds no reference to approvals,
the signing key or the executor.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path

from atlas.core.auditing import AuditSink
from atlas.core.index import ItemIndex
from atlas.core.mcp_link import SocketMcpLink
from atlas.core.orchestrator import Budget, Orchestrator
from atlas.core.pending import ActionProposer, EventSink, PendingActionStore
from atlas.core.persona import DEFAULT_PERSONA
from atlas.core.reader import QuarantinedReader
from atlas.core.taint import VariableStore
from atlas.core.tools import ResearchQueue, ToolDeps
from atlas.egress.research_api import ResearchGateway
from atlas.jobs.store import JobStore, jobs_path_for
from atlas.llm.interface import LLMBackend
from atlas.memory.history import HistoryStore, history_path_for
from atlas.memory.learning import LearningLog, learning_path_for
from atlas.memory.skills import SkillStore, skills_path_for
from atlas.memory.store import MemoryStore
from atlas.policy.engine import Allowlists
from atlas.policy.types import Context
from atlas.research.store import ResultStore
from atlas.research.trail import TrailStore


@dataclass
class CoreRuntime:
    store: VariableStore
    index: ItemIndex
    memory: MemoryStore
    history: HistoryStore
    skills: SkillStore
    learning: LearningLog
    jobs: JobStore
    pending: PendingActionStore
    research: ResearchQueue
    proposer: ActionProposer
    reader: QuarantinedReader
    deps: ToolDeps
    orchestrator: Orchestrator


def build_runtime(
    backend: LLMBackend,
    *,
    audit: AuditSink,
    events: EventSink,
    clock_ms: Callable[[], int],
    memory_path: Path | str = ":memory:",
    allowlists: Allowlists | None = None,
    contacts: Mapping[str, str] | None = None,
    channel_labels: Mapping[str, str] | None = None,
    monotonic: Callable[[], float] = time.monotonic,
    budgets: Mapping[Context, Budget] | None = None,
    reader_backend: LLMBackend | None = None,
    research_gateway: ResearchGateway | None = None,
    research_store: ResultStore | None = None,
    research_unavailable: str | None = None,
    persona: str = DEFAULT_PERSONA,
    trail_dir: Path | None = None,
    mcp: SocketMcpLink | None = None,
) -> CoreRuntime:
    store = VariableStore(clock_ms)
    index = ItemIndex(contacts)
    memory = MemoryStore(memory_path, clock_ms)
    history = HistoryStore(history_path_for(memory_path), clock_ms)
    skills = SkillStore(skills_path_for(memory_path), clock_ms)
    learning = LearningLog(learning_path_for(memory_path), clock_ms)
    jobs = JobStore(jobs_path_for(memory_path), clock_ms)
    pending = PendingActionStore()
    research = ResearchQueue(
        events,
        gateway=research_gateway,
        store=research_store,
        core_audit=audit,
        clock_ms=clock_ms,
        llm=backend if research_gateway is not None else None,
        unavailable=research_unavailable,
        trail=TrailStore(trail_dir) if trail_dir is not None else None,
    )
    proposer = ActionProposer(pending, audit, events, clock_ms)
    # Same model, separate context (§2.8 two-model policy): the reader gets its own backend handle.
    reader = QuarantinedReader(reader_backend or backend, monotonic=monotonic)
    deps = ToolDeps(
        clock_ms=clock_ms,
        index=index,
        memory=memory,
        history=history,
        skills=skills,
        learning=learning,
        research=research,
        proposer=proposer,
        reader=reader,
        allowlists=allowlists or Allowlists(),
        channel_labels=dict(channel_labels or {}),
        mcp=mcp,
    )
    orchestrator = Orchestrator(backend, deps, audit, budgets=budgets, monotonic=monotonic, persona=persona)
    return CoreRuntime(
        store, index, memory, history, skills, learning, jobs, pending, research, proposer, reader, deps, orchestrator
    )
