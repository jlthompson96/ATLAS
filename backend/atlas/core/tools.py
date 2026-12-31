"""Planner tools (PLAN.md §2.9): ``read_index``, ``search_memory``, ``queue_research``,
``propose_action``, ``ask_reader``, plus the read-only ``get_time`` and ``get_portfolio``.

None of these acts on the outside world. Each tool has a fixed tag (``atlas.policy.types.ToolTag``)
that the registry and the policy engine key off, a closed argument schema, and returns a
``ToolOutput`` made only of ``TrustedText`` and ``VarRef`` parts, so its result can go back into the
planner prompt. Data derived from untrusted items is bound as ``$VAR`` references; what the planner
saw that was *influenced* by untrusted data (enums, metadata) is reported as ``influence`` so later
proposals carry the provenance flag.

Write tools do not exist here. They live only in ``atlas.executor.senders`` (UW-1).
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import logging
import math
import re
import secrets
import time
from abc import ABC, abstractmethod
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta, tzinfo
from typing import Any, ClassVar, Final, Protocol

from atlas.core.auditing import AuditSink, DataRef, tool_call_record
from atlas.core.health_figures import HealthFigures
from atlas.core.inbox_route import MailRow
from atlas.core.index import ItemIndex
from atlas.core.mcp_link import SocketMcpLink
from atlas.core.pending import (
    PROPOSE_ARGS,
    ActionProposer,
    Draft,
    DraftError,
    EventSink,
    default_summary,
    draft_payload,
)
from atlas.core.portfolio_figures import PortfolioFigures, wants_amounts
from atlas.core.prompt import AtlasText, PromptPart, TrustedText, gen, t
from atlas.core.reader import QuarantinedReader, ReaderRefused, ReaderTask
from atlas.core.schema import Bool, Enum, Int, Obj, PlainText, Ref, Str, collect_refs
from atlas.core.taint import (
    EMPTY_PROVENANCE,
    Provenance,
    SourceKind,
    UndefinedVariable,
    UntrustedContent,
    VariableStore,
    VarRef,
    size_bucket,
)
from atlas.egress.research_api import BUDGET_INTERACTIVE, BUDGET_UNATTENDED, ResearchGateway
from atlas.llm.interface import LLMBackend, ToolSpec
from atlas.memory.history import HistoryStore, clip
from atlas.memory.learning import LearningLog
from atlas.memory.skills import SkillStore
from atlas.memory.store import MemoryStore
from atlas.policy.engine import Allowlists, ArgTaint, Decision, ProposedAction
from atlas.policy.types import Context, ToolTag
from atlas.research.store import ResearchResult, ResultStore
from atlas.research.summarize import DEFAULT_WORDS, MAX_WORDS, MIN_WORDS, WRITE_FORMS, WRITE_TONES, WriteStyle
from atlas.research.trail import TrailStore, check_entry

log = logging.getLogger("atlas.core.tools")


class ToolError(Exception):
    """A tool call that can't proceed. ``code`` is UPPER_SNAKE and safe to show the planner.

    ``detail`` says what to fix, built only from ATLAS constants such as field and kind names, so the
    model can correct the call in the same request. The audit record keeps the code only.
    """

    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


@dataclass
class RequestCtx:
    """Per-request state shared by the orchestrator and the tools."""

    store: VariableStore
    context: Context
    correlation_id: str
    deadline: float  # absolute time.monotonic()
    audit: AuditSink
    influence: Provenance = EMPTY_PROVENANCE
    request_text: str = ""  # the owner's own words for this request (get_portfolio: amounts only when asked, D23)
    units: str = "metric"  # what the asking device reads (events.v1 1.17.0): "metric" or "imperial"
    calls: Counter[str] = field(default_factory=Counter)
    proposals: int = 0
    tokens: int = 0
    steps: int = 0
    pending_actions: list[str] = field(default_factory=list)
    queued_research: int = 0  # tasks this request started (that something will run)


@dataclass(frozen=True, slots=True)
class Prepared:
    args: ArgTaint
    action: ProposedAction | None = None
    draft: Draft | None = None


@dataclass(frozen=True, slots=True)
class ToolOutput:
    lines: tuple[tuple[PromptPart, ...], ...]
    data_accessed: tuple[DataRef, ...] = ()
    influence: Provenance = EMPTY_PROVENANCE
    status: str = "ok"  # audit result status
    code: str | None = None
    figures: Mapping[str, Any] | None = None  # ATLAS's own numbers for a routed reply (weather); never prompt text
    rows: tuple[MailRow, ...] = ()  # read_index: the same references as ``lines``, for a routed reply (inbox)

    def parts(self) -> list[PromptPart]:
        out: list[PromptPart] = []
        for i, line in enumerate(self.lines):
            if i:
                out.append(t("\n"))
            out.extend(line)
        return out


def text_output(text: AtlasText, *, status: str = "ok", code: str | None = None) -> ToolOutput:
    if not isinstance(text, AtlasText):
        raise TypeError("text_output takes ATLAS-generated text (t() or gen())")
    return ToolOutput(((text,),), status=status, code=code)


def arg_taint(args: Mapping[str, Any], store: VariableStore) -> ArgTaint:
    refs = collect_refs(dict(args))
    provenance = EMPTY_PROVENANCE
    items = False
    for name in refs:
        try:
            var = store.get(name)
        except UndefinedVariable:
            raise ToolError("UNDEFINED_VARIABLE") from None
        provenance = provenance.union(var.provenance)
        items |= var.is_item
    return ArgTaint(has_refs=bool(refs), refs_to_items=items, provenance=provenance)


class Tool(ABC):
    name: ClassVar[str]
    tag: ClassVar[ToolTag]
    # Not a ClassVar: ProposeAction rewrites it per instance so the model sees the live channel list.
    description: str
    args: ClassVar[Obj]

    def spec(self) -> ToolSpec:
        return ToolSpec(self.name, self.description, self.args.json_schema())

    def prepare(self, args: Mapping[str, Any], rc: RequestCtx) -> Prepared:
        return Prepared(arg_taint(args, rc.store))

    @abstractmethod
    async def run(
        self, args: Mapping[str, Any], prepared: Prepared, decision: Decision, rc: RequestCtx
    ) -> ToolOutput: ...


def _iso(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, UTC).strftime("%Y-%m-%dT%H:%MZ")


# --- read tools ------------------------------------------------------------------------------------


def _utc_offset(offset: timedelta | None) -> str:
    minutes = int((offset or timedelta()).total_seconds()) // 60
    sign = "-" if minutes < 0 else "+"
    return f"UTC{sign}{abs(minutes) // 60:02d}:{abs(minutes) % 60:02d}"


class GetTime(Tool):
    """The time as a person reads it, in the Pi's own time zone, plus UTC for precision.

    A model shown only UTC would tell the owner the wrong hour: it doesn't know where the Pi is.
    """

    name = "get_time"
    tag = ToolTag.READ
    description = "Current local date and time, with the time zone and UTC offset, and the same moment in UTC."
    args = Obj({})

    def __init__(self, clock_ms: Callable[[], int], tz: tzinfo | None = None) -> None:
        self._clock = clock_ms
        self._tz = tz  # None: the system's zone (/etc/localtime on the Pi)

    async def run(self, args: Mapping[str, Any], prepared: Prepared, decision: Decision, rc: RequestCtx) -> ToolOutput:
        utc = datetime.fromtimestamp(self._clock() / 1000, UTC)
        local = utc.astimezone(self._tz)
        clock = f"{local.hour % 12 or 12}:{local.minute:02d} {'AM' if local.hour < 12 else 'PM'}"
        day = f"{local:%A}, {local:%B} {local.day}, {local.year}"
        return text_output(
            gen(
                "now: {clock}, {day} ({zone}, {offset}); UTC {utc}",
                clock=clock,
                day=day,
                zone=local.tzname() or "local",
                offset=_utc_offset(local.utcoffset()),
                utc=utc.strftime("%Y-%m-%dT%H:%M:%SZ"),
            )
        )


def _p(value: float) -> str:
    return f"{value:+.2f}"


class GetPortfolio(Tool):
    """Read-only portfolio figures computed by atlas-market (PLAN.md §2.16). Interactive context only.

    The model only phrases these numbers; it never computes them. Dollar amounts are included only when the
    owner's own request asks for one (``wants_amounts``, D23): percentages otherwise. No account numbers exist here.
    """

    name = "get_portfolio"
    tag = ToolTag.READ
    description = (
        "The owner's investment portfolio, read-only: view 'summary' (today's change and overall gain), 'holdings' "
        "(each holding's weight, today's change and overall gain) or 'symbol' (one holding; pass symbol). "
        "Figures are computed by ATLAS; repeat them, never recompute. Dollar amounts appear only if the owner "
        "asked for them. Use this for any question about the owner's portfolio, investments, holdings or stocks."
    )
    args = Obj(
        {
            "view": Enum(("summary", "holdings", "symbol")),
            "symbol": Str(12, 1, pattern=r"[A-Z0-9.^-]{1,12}", description="ticker for view 'symbol', e.g. NVDA"),
        },
        required=frozenset({"view"}),
    )
    MAX_LINES: ClassVar[int] = 25

    def __init__(self, figures: PortfolioFigures) -> None:
        self._figures = figures

    async def run(self, args: Mapping[str, Any], prepared: Prepared, decision: Decision, rc: RequestCtx) -> ToolOutput:
        fig = self._figures.latest
        if fig is None:
            return text_output(t("portfolio: locked or not set up; the owner unlocks it in the HUD's Portfolio panel"))
        amounts = wants_amounts(rc.request_text)
        s = fig["summary"]
        when, day, n = _iso(fig["as_of"]), _p(s["day_change_pct"]), len(fig["holdings"])
        head = (
            gen(
                "portfolio as of {when}: today {day}%, overall {gain}%, {n} holdings",
                when=when,
                day=day,
                gain=_p(s["total_gain_pct"]),
                n=n,
            )
            if "total_gain_pct" in s
            else gen("portfolio as of {when}: today {day}%, overall unknown, {n} holdings", when=when, day=day, n=n)
        )
        lines: list[tuple[PromptPart, ...]] = [(head,)]
        if amounts:
            lines.append(
                (
                    gen(
                        "amounts (USD): total {total}, today {day}, overall {gain}",
                        total=s["total_value"],
                        day=s["day_change"],
                        gain=s.get("total_gain", "unknown"),
                    ),
                )
            )
        if "nav_as_of" in s:
            lines.append((gen("mutual funds are valued at their NAV as of {d}", d=s["nav_as_of"]),))
        rows = fig["holdings"]
        if args["view"] == "symbol":
            sym = args.get("symbol")
            if not sym:
                raise ToolError("INVALID_ARGS", "view 'symbol' needs symbol")
            rows = [r for r in rows if r["symbol"] == sym]
            if not rows:
                lines.append((gen("{sym}: not held", sym=sym),))
        if args["view"] in ("holdings", "symbol"):
            for r in rows[: self.MAX_LINES]:
                vals = {
                    "sym": r["symbol"],
                    "kind": r["kind"],
                    "w": f"{r['weight_pct']:.2f}",
                    "d": _p(r["day_change_pct"]),
                }
                line = (
                    gen("{sym} ({kind}): weight {w}%, today {d}%, overall {g}%", g=_p(r["gain_pct"]), **vals)
                    if r["gain_pct"] is not None
                    else gen("{sym} ({kind}): weight {w}%, today {d}%, overall unknown", **vals)
                )
                lines.append((line, gen(", value {v} USD", v=r["value"])) if amounts else (line,))
            if len(rows) > self.MAX_LINES:
                lines.append((gen("and {n} smaller holdings", n=len(rows) - self.MAX_LINES),))
        if not amounts:
            lines.append((t("dollar amounts left out: the owner didn't ask for one; answer in percentages"),))
        return ToolOutput(tuple(lines))


_SOURCE_PREFIX: Final = {
    SourceKind.EMAIL: "EMAIL",
    SourceKind.DISCORD: "DISCORD",
    SourceKind.CALENDAR: "EVENT",
    SourceKind.WEB: "PAGE",
}


class ReadIndex(Tool):
    name = "read_index"
    tag = ToolTag.READ
    description = (
        "List recent email, Discord or calendar items as metadata only. Each item comes back as a $VAR "
        "reference; sender and subject are $VAR references too. Use ask_reader to learn about an item."
    )
    args = Obj(
        {
            "source": Enum(("email", "discord", "calendar", "all")),
            "limit": Int(1, 20),
            "unread_only": Bool(),
        },
        required=frozenset({"source"}),
    )

    def __init__(self, index: ItemIndex) -> None:
        self._index = index

    async def run(self, args: Mapping[str, Any], prepared: Prepared, decision: Decision, rc: RequestCtx) -> ToolOutput:
        source = None if args["source"] == "all" else SourceKind(args["source"])
        items = self._index.list(source, limit=args.get("limit", 10), unread_only=args.get("unread_only", False))
        lines: list[tuple[PromptPart, ...]] = []
        rows: list[MailRow] = []
        accessed: list[DataRef] = []
        influence = EMPTY_PROVENANCE
        for item in items:
            prefix = _SOURCE_PREFIX.get(item.source.kind, "ITEM")
            ref = rc.store.bind_item(prefix, item, f"{item.source.kind.value} item")
            parts: list[PromptPart] = [
                ref,
                gen(
                    " {rid}, received {at}, {size}{unread}; from ",
                    rid=item.source.resource_id,
                    at=_iso(item.source.observed_at_ms),
                    size=size_bucket(item.byte_len),
                    unread=", unread" if item.unread else "",
                ),
            ]
            contact = self._index.contact_name(item)
            if contact is not None:
                try:
                    parts.append(gen("contact '{name}' (claimed)", name=contact))
                except TypeError:
                    parts.append(t("a configured contact (claimed)"))
            elif item.sender is not None:
                parts.append(rc.store.bind_text("FROM", item.sender, "sender"))
            else:
                parts.append(t("(unknown)"))
            sender = parts[-1]
            subject = None
            if item.subject is not None:
                subject = rc.store.bind_text("SUBJECT", item.subject, "subject")
                parts += [t("; subject "), subject]
            rows.append(MailRow(ref, sender, subject))
            lines.append(tuple(parts))
            accessed.append(DataRef(item.source.resource_id, item.byte_len, item.sha256(), True))
            influence = influence.union(item.provenance)
        if not lines:
            lines.append((t("no items"),))
        return ToolOutput(tuple(lines), tuple(accessed), influence, rows=tuple(rows))


class SearchMemory(Tool):
    name = "search_memory"
    tag = ToolTag.READ
    description = (
        "Keyword search of ATLAS's memory. Things the user said come back as text; anything learned from "
        "email, Discord, calendar or the web comes back as a tainted $MEM reference."
    )
    args = Obj(
        {"query": PlainText(200, min_len=1, single_line=True), "limit": Int(1, 10)}, required=frozenset({"query"})
    )

    def __init__(self, memory: MemoryStore) -> None:
        self._memory = memory

    async def run(self, args: Mapping[str, Any], prepared: Prepared, decision: Decision, rc: RequestCtx) -> ToolOutput:
        hits = self._memory.search(args["query"], args.get("limit", 5))
        lines: list[tuple[PromptPart, ...]] = []
        accessed: list[DataRef] = []
        influence = EMPTY_PROVENANCE
        for hit in hits:
            if hit.tainted_value is not None:
                ref = rc.store.bind_text("MEM", hit.tainted_value, "memory from an untrusted source")
                lines.append((gen("{rid} (learned from untrusted content): ", rid=hit.resource_id), ref))
                accessed.append(DataRef(hit.resource_id, hit.tainted_value.byte_len, hit.tainted_value.sha256(), True))
                influence = influence.union(hit.tainted_value.provenance)
            elif hit.text is not None:
                # The row text is the user's words, not ATLAS's: TrustedText, so it is leak-scanned (F2).
                lines.append((gen("{rid} (the user said): ", rid=hit.resource_id), TrustedText(hit.text)))
                raw = hit.text.encode("utf-8")
                accessed.append(DataRef(hit.resource_id, len(raw), hashlib.sha256(raw).hexdigest(), False))
        if not lines:
            lines.append((t("no matching memories"),))
        return ToolOutput(tuple(lines), tuple(accessed), influence)


class SearchHistory(Tool):
    name = "search_history"
    tag = ToolTag.READ
    description = (
        "Keyword search of past conversations with the user. Returns short snippets of what the user said "
        "and what ATLAS answered. A reply that quoted untrusted content comes back as a tainted $HIST reference."
    )
    args = Obj(
        {"query": PlainText(200, min_len=1, single_line=True), "limit": Int(1, 5)}, required=frozenset({"query"})
    )

    def __init__(self, history: HistoryStore) -> None:
        self._history = history

    async def run(self, args: Mapping[str, Any], prepared: Prepared, decision: Decision, rc: RequestCtx) -> ToolOutput:
        hits = self._history.search(args["query"], args.get("limit", 3))
        lines: list[tuple[PromptPart, ...]] = []
        accessed: list[DataRef] = []
        influence = EMPTY_PROVENANCE
        for hit in hits:
            turn = hit.turn
            user = clip(turn.user_text)
            lines.append((gen("{rid} (the user said): ", rid=turn.resource_id), TrustedText(user)))
            raw = user.encode("utf-8")
            accessed.append(DataRef(turn.resource_id, len(raw), hashlib.sha256(raw).hexdigest(), False))
            if hit.tainted_reply is not None:
                ref = rc.store.bind_text("HIST", hit.tainted_reply, "a past reply that quoted untrusted content")
                lines.append((t("ATLAS answered with untrusted content: "), ref))
                accessed.append(DataRef(turn.resource_id, hit.tainted_reply.byte_len, hit.tainted_reply.sha256(), True))
                influence = influence.union(hit.tainted_reply.provenance)
            else:
                reply = clip(turn.assistant_text)
                lines.append((t("ATLAS answered: "), TrustedText(reply)))
        if not lines:
            lines.append((t("no matching history"),))
        return ToolOutput(tuple(lines), tuple(accessed), influence)


class AskReader(Tool):
    name = "ask_reader"
    tag = ToolTag.READER
    description = (
        "Have the quarantined reader process one item ($EMAIL_n, $DISCORD_n, $EVENT_n) with a fixed task. "
        "Returns classifications, and free text only as tainted $VAR references."
    )
    args = Obj(
        {"item": Ref(), "task": Enum(tuple(t_.value for t_ in ReaderTask))}, required=frozenset({"item", "task"})
    )

    def __init__(self, reader: QuarantinedReader) -> None:
        self._reader = reader

    async def run(self, args: Mapping[str, Any], prepared: Prepared, decision: Decision, rc: RequestCtx) -> ToolOutput:
        ref = VarRef(args["item"])
        var = rc.store.get(ref)
        if not isinstance(var.value, UntrustedContent):
            return text_output(t("refused: NOT_AN_ITEM"), status="refused", code="NOT_AN_ITEM")
        item = var.value
        task = ReaderTask(args["task"])
        accessed = (DataRef(item.source.resource_id, item.byte_len, item.sha256(), True),)
        rc.steps += 1
        try:
            result = await self._reader.read(rc.store, ref, task, deadline=rc.deadline)
        except ReaderRefused as exc:
            await rc.audit.append(
                tool_call_record(
                    context=Context.QUARANTINED, correlation_id=rc.correlation_id, tool=f"reader.{task.value}",
                    args={"item": ref.name}, status="refused", code=exc.code, data_accessed=accessed,
                )
            )  # fmt: skip
            return ToolOutput(
                ((gen("reader refused this item: {code}", code=exc.code),),),
                accessed,
                item.provenance,
                "refused",
                exc.code,
            )
        rc.tokens += result.prompt_tokens + result.completion_tokens
        await rc.audit.append(
            tool_call_record(
                context=Context.QUARANTINED, correlation_id=rc.correlation_id, tool=f"reader.{task.value}",
                args={"item": ref.name}, status="ok", data_accessed=accessed,
            )
        )  # fmt: skip
        lines = ((ref, gen(" {task}:", task=task.value)), *result.lines)
        return ToolOutput(lines, accessed, item.provenance)


# --- queue -----------------------------------------------------------------------------------------

TRANSCRIPT_MAX: Final = 4000  # events.v1 Transcript.text maxLength


def split_for_transcript(text: str, limit: int = TRANSCRIPT_MAX) -> list[str]:
    """Split at paragraph breaks (else line breaks, else hard) into parts of at most ``limit`` characters."""
    parts: list[str] = []
    rest = text.strip()
    while len(rest) > limit:
        cut = rest.rfind("\n\n", 0, limit + 1)
        if cut <= 0:
            cut = rest.rfind("\n", 0, limit + 1)
        if cut <= 0:
            cut = rest.rfind(" ", 0, limit + 1)
        if cut <= 0:
            cut = limit
        parts.append(rest[:cut].rstrip())
        rest = rest[cut:].lstrip()
    if rest or not parts:
        parts.append(rest)
    return parts


RESEARCH_NOT_CONNECTED: Final = (
    "Web research is unavailable: the research service (atlas-research) is not connected, so nothing was queued."
)


@dataclass(frozen=True)
class ResearchTask:
    task_id: str
    question: str
    unattended: bool
    dispatched: bool = True  # False: nothing will run it (no gateway, research peer not connected)
    style: WriteStyle | None = None  # an essay or report from the findings, instead of a short summary


class RemoteResearchDispatcher(Protocol):
    """Dispatches research tasks and kills to the ``atlas-research`` peer over ``core.sock``."""

    @property
    def connected(self) -> bool: ...

    def dispatch_enqueue(self, task_id: str, question: str, *, unattended: bool) -> bool: ...

    def dispatch_kill(self, task_id: str) -> bool: ...

    def dispatch_kill_all(self) -> bool: ...


@dataclass
class _ActiveResearch:
    task: asyncio.Task[None]
    stop: asyncio.Event
    token: str


class ResearchQueue:
    """Research task queue (Phase 5). Emits events.v1 ``task.progress``.

    Without a gateway or remote dispatcher this only records ``queued`` (unit tests / planner
    plumbing), unless ``unavailable`` is given: then the task fails at once with that line, so a
    server started without research says so instead of leaving a task queued forever. With an
    in-process gateway (Mac ``--research``) each enqueue runs locally; with a remote dispatcher
    (Pi ``atlas-core`` -> ``atlas-research``) tasks are pushed over ``core.sock``.
    """

    BUDGET_INTERACTIVE: Final = {k: BUDGET_INTERACTIVE[k] for k in ("steps", "time_s", "tokens", "bytes")}
    BUDGET_UNATTENDED: Final = {k: BUDGET_UNATTENDED[k] for k in ("steps", "time_s", "tokens", "bytes")}

    def __init__(
        self,
        events: EventSink,
        *,
        gateway: ResearchGateway | None = None,
        dispatcher: RemoteResearchDispatcher | None = None,
        store: ResultStore | None = None,
        core_audit: AuditSink | None = None,
        clock_ms: Callable[[], int] | None = None,
        llm: LLMBackend | None = None,
        unavailable: str | None = None,
        trail: TrailStore | None = None,
    ) -> None:
        self._events = events
        self.trail = trail  # events.v1 1.12.0: what each task did, for task.trail.get
        self._gateway = gateway
        self._dispatcher = dispatcher
        self._unavailable = unavailable
        self.store = store or ResultStore()
        self._core_audit = core_audit
        self._clock = clock_ms or (lambda: int(time.time() * 1000))
        self._llm = llm
        self.tasks: list[ResearchTask] = []
        self._active: dict[str, _ActiveResearch] = {}
        self._remote_active: dict[str, ResearchTask] = {}
        self._remote_known: dict[str, ResearchTask] = {}
        self._announced: set[str] = set()
        self._written: dict[str, str] = {}  # task_id -> writing atlas-core produced for a remote task (Pi)
        self._reported: dict[str, None] = {}  # tasks atlas-research reported in research.progress (trail may follow)

    def set_dispatcher(self, dispatcher: RemoteResearchDispatcher | None) -> None:
        self._dispatcher = dispatcher

    def has_remote_task(self, task_id: str) -> bool:
        return task_id in self._remote_active or task_id in self._remote_known

    async def enqueue(self, question: str, *, unattended: bool, style: WriteStyle | None = None) -> ResearchTask:
        task = ResearchTask("task-" + secrets.token_hex(6), question, unattended, style=style)
        budget = dict(self.BUDGET_UNATTENDED if unattended else self.BUDGET_INTERACTIVE)
        await self._events.emit(
            "task.progress",
            {
                "task_id": task.task_id,
                "kind": "research",
                "status": "queued",
                "title": question[:120],
                "redacted": False,
                "step": 0,
                "budget": budget,
                "used": {"steps": 0, "time_s": 0, "tokens": 0, "bytes": 0},
                "unattended": unattended,
            },
        )
        self.note_trail(task.task_id, {"at": self._clock(), "step": 0, "kind": "queued"})
        if self._gateway is not None:
            token = self._gateway.issue(task.task_id, unattended=unattended)
            stop = asyncio.Event()
            worker = asyncio.create_task(self._run(task, token, stop), name=f"research-{task.task_id}")
            self._active[task.task_id] = _ActiveResearch(worker, stop, token)

            def _done(_t: asyncio.Task[None], tid: str = task.task_id) -> None:
                self._active.pop(tid, None)

            worker.add_done_callback(_done)
        elif self._dispatcher is not None:
            if self._dispatcher.dispatch_enqueue(task.task_id, task.question, unattended=task.unattended):
                self._remote_active[task.task_id] = task
                self._remote_known[task.task_id] = task
                if len(self._remote_known) > 512:
                    oldest = next(iter(self._remote_known))
                    self._remote_known.pop(oldest, None)
            else:
                await self._fail_unavailable(task, budget, RESEARCH_NOT_CONNECTED)
                return replace(task, dispatched=False)
        elif self._unavailable is not None:
            await self._fail_unavailable(task, budget, self._unavailable)
            return replace(task, dispatched=False)
        self.tasks.append(task)  # only tasks something will run: "I've queued it" is true for these
        return task

    async def _fail_unavailable(self, task: ResearchTask, budget: dict[str, int], line: str) -> None:
        await self._events.emit(
            "task.progress",
            {
                "task_id": task.task_id,
                "kind": "research",
                "status": "failed",
                "title": task.question[:120],
                "redacted": False,
                "step": 0,
                "budget": budget,
                "used": {"steps": 0, "time_s": 0, "tokens": 0, "bytes": 0},
                "unattended": task.unattended,
            },
        )
        self.note_trail(task.task_id, {"at": self._clock(), "step": 0, "kind": "finished", "code": "FAILED"})
        await self._announce(task, status="failed", result=None, unavailable=line)

    # --- the research trail (events.v1 1.12.0, contracts/README.md "Research trail") ---

    def note_trail(self, task_id: str, entry: Mapping[str, Any]) -> None:
        """Keep one entry for a task atlas-core runs or dispatched. A trail that fails never stops research."""
        if self.trail is None:
            return
        try:
            self.trail.append(task_id, entry)
        except (OSError, ValueError) as exc:
            log.warning("research trail entry dropped: %s", type(exc).__name__)

    async def _local_trail(self, task_id: str, entry: Mapping[str, Any]) -> None:
        self.note_trail(task_id, entry)

    def record_remote_trail(self, task_id: str, entry: object) -> bool:
        """``research.trail`` from atlas-research. False: not a task it reported. ``TrailError`` if malformed."""
        if task_id not in self._reported and not self.has_remote_task(task_id):
            return False
        if self.trail is not None:
            self.trail.append(task_id, check_entry(entry))
        return True

    async def trail_for(self, task_id: str) -> tuple[list[dict[str, Any]], bool] | None:
        if self.trail is None:
            return None
        return await asyncio.to_thread(self.trail.get, task_id)

    async def _run(self, task: ResearchTask, token: str, stop: asyncio.Event) -> None:
        from atlas.research.runner import TaskSpec, run_task

        if self._gateway is None:
            return
        reasons: list[str] = []
        try:
            status = await run_task(
                TaskSpec(task.task_id, task.question, task.unattended, token),
                self._gateway,
                self.store,
                progress=lambda payload: self._events.emit("task.progress", payload),
                stop=stop,
                clock_ms=self._clock,
                llm=self._llm,
                on_failure=reasons.append,
                style=task.style,
                trail=lambda entry: self._local_trail(task.task_id, entry),
            )
            await self._announce(
                task, status=status, result=self.store.for_task(task.task_id), reason=reasons[0] if reasons else None
            )
        except asyncio.CancelledError:
            self.note_trail(task.task_id, {"at": self._clock(), "step": 0, "kind": "finished", "code": "KILLED"})
            await self._events.emit(
                "task.progress",
                {
                    "task_id": task.task_id,
                    "kind": "research",
                    "status": "killed",
                    "title": task.question[:120],
                    "redacted": False,
                    "step": 0,
                    "budget": dict(self.BUDGET_INTERACTIVE),
                    "used": {"steps": 0, "time_s": 0, "tokens": 0, "bytes": 0},
                    "unattended": task.unattended,
                },
            )
            await self._announce(task, status="killed", result=None)
            raise
        except Exception as exc:
            log.error("research task %s crashed: %s", task.task_id, type(exc).__name__)
            self.note_trail(task.task_id, {"at": self._clock(), "step": 0, "kind": "finished", "code": "FAILED"})
            await self._events.emit(
                "task.progress",
                {
                    "task_id": task.task_id,
                    "kind": "research",
                    "status": "failed",
                    "title": task.question[:120],
                    "redacted": False,
                    "step": 0,
                    "budget": dict(self.BUDGET_INTERACTIVE),
                    "used": {"steps": 0, "time_s": 0, "tokens": 0, "bytes": 0},
                    "unattended": task.unattended,
                },
            )
            await self._announce(task, status="failed", result=None)
        finally:
            self._gateway.revoke(token)

    async def _announce(
        self,
        task: ResearchTask,
        *,
        status: str,
        result: object | None,
        unavailable: str | None = None,
        reason: str | None = None,
    ) -> None:
        """Put the research outcome in the chat (transcript) so it is not only a panel chip.

        On success ``result.summary`` is already an LLM narrative (or a short non-raw fallback)
        from the runner — never the extractive host/snippet bullet list.
        """
        if task.task_id in self._announced:
            return
        self._announced.add(task.task_id)
        if len(self._announced) > 512:
            self._announced.clear()

        uid = "utt-res-" + secrets.token_hex(6)
        if isinstance(result, ResearchResult) and status == "done":
            lines = [result.summary]
            if result.sources:
                lines.append("")
                lines.append("Sources:")
                for src in result.sources[:8]:
                    lines.append(f"- {src.get('url', '')}"[:200])
            if result.flags and "Flags:" not in result.summary:
                lines.append("")
                lines.append("Flags: " + ", ".join(result.flags))
            text = "\n".join(lines)
            provenance = {
                "tainted": True,
                "sources": [
                    {"kind": "web", "ref": f"web:{s.get('source_id', 'src')}", "label": str(s.get("url", ""))[:120]}
                    for s in result.sources[:20]
                ],
            }
        elif status == "killed":
            text = f"Research stopped: {task.question[:120]}"
            provenance = {"tainted": False, "sources": [{"kind": "system", "ref": task.task_id}]}
        elif unavailable is not None:
            text = f"{unavailable}\n\nTopic: {task.question[:120]}"[:4000]
            provenance = {"tainted": False, "sources": [{"kind": "system", "ref": task.task_id}]}
        elif self._gateway is None and self._dispatcher is not None:
            text = f"Research found no usable sources for: {task.question[:120]}"[:4000]
            provenance = {"tainted": False, "sources": [{"kind": "system", "ref": task.task_id}]}
        elif reason is not None:
            text = f"{reason}\n\nTopic: {task.question[:120]}"[:4000]
            provenance = {"tainted": False, "sources": [{"kind": "system", "ref": task.task_id}]}
        else:
            text = (
                f"Research found no usable sources for: {task.question[:120]}\n\n"
                "If you started with --searx-url, check SearXNG is up on loopback "
                "(deploy/searxng; docs/runbooks/research-dev.md) and that search.formats "
                "includes json. Without --searx-url the Mac fake corpus only covers "
                "solar panels, hiking boots, TTS voices, and Saturn."
            )[:4000]
            provenance = {"tainted": False, "sources": [{"kind": "system", "ref": task.task_id}]}
        # A transcript entry holds at most 4,000 characters (events.v1): longer writing goes out in parts.
        for i, part in enumerate(split_for_transcript(text)):
            await self._events.emit(
                "transcript.final",
                {
                    "utterance_id": uid if i == 0 else f"{uid}-{i + 1}",
                    "role": "assistant",
                    "text": part,
                    "source": "text",
                    "provenance": provenance,
                },
            )

    async def record_remote_progress(self, payload: Mapping[str, Any]) -> None:
        task_id = str(payload["task_id"])
        self._reported[task_id] = None
        while len(self._reported) > 512:
            self._reported.pop(next(iter(self._reported)))
        if payload["status"] in ("done", "failed", "killed"):
            self._remote_active.pop(task_id, None)
        await self._events.emit("task.progress", payload)

    async def record_remote_complete(
        self,
        task_id: str,
        *,
        status: str,
        question: str,
        unattended: bool,
        result: ResearchResult | None,
    ) -> None:
        known = self._remote_active.pop(task_id, None) or self._remote_known.get(task_id)
        written = self._written.pop(task_id, None)
        if result is not None and written is not None and status == "done":
            # research.complete carries at most 4,000 characters; the full piece is the one atlas-core wrote.
            result = replace(result, summary=f"Research finished: {result.question[:120]}\n\n{written}")
        if result is not None:
            self.store.put(result)
        task = known or ResearchTask(task_id, question, unattended)
        await self._announce(task, status=status, result=result)

    def style_for(self, task_id: str) -> WriteStyle | None:
        """The writing style of a task dispatched to atlas-research (its ``research.summarize`` names the task)."""
        task = self._remote_active.get(task_id) or self._remote_known.get(task_id)
        return task.style if task is not None else None

    def remember_writing(self, task_id: str, text: str) -> None:
        """Keep the full essay or report atlas-core wrote for a remote task, for ``record_remote_complete``."""
        self._written[task_id] = text
        while len(self._written) > 32:
            self._written.pop(next(iter(self._written)))

    async def on_remote_disconnect(self) -> None:
        for task_id, task in list(self._remote_active.items()):
            self._remote_active.pop(task_id, None)
            budget = dict(self.BUDGET_UNATTENDED if task.unattended else self.BUDGET_INTERACTIVE)
            await self._events.emit(
                "task.progress",
                {
                    "task_id": task_id,
                    "kind": "research",
                    "status": "failed",
                    "title": task.question[:120],
                    "redacted": False,
                    "step": 0,
                    "budget": budget,
                    "used": {"steps": 0, "time_s": 0, "tokens": 0, "bytes": 0},
                    "unattended": task.unattended,
                },
            )
            await self._announce(
                task,
                status="failed",
                result=None,
                unavailable="Research service (atlas-research) disconnected before finishing.",
            )

    async def _emit_remote_killed(self, remote: ResearchTask) -> None:
        budget = dict(self.BUDGET_UNATTENDED if remote.unattended else self.BUDGET_INTERACTIVE)
        await self._events.emit(
            "task.progress",
            {
                "task_id": remote.task_id,
                "kind": "research",
                "status": "killed",
                "title": remote.question[:120],
                "redacted": False,
                "step": 0,
                "budget": budget,
                "used": {"steps": 0, "time_s": 0, "tokens": 0, "bytes": 0},
                "unattended": remote.unattended,
            },
        )
        await self._audit_killed(remote.task_id)

    async def kill(self, task_id: str) -> bool:
        """Stop one task. Returns False if it is unknown to the runner (hub may still know it)."""
        active = self._active.get(task_id)
        if active is not None:
            if self._gateway is not None:
                self._gateway.revoke(active.token)
            active.stop.set()
            active.task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await active.task
            await self._audit_killed(task_id)
            return True
        remote = self._remote_active.pop(task_id, None)
        if remote is not None and self._dispatcher is not None:
            self._dispatcher.dispatch_kill(task_id)
            await self._emit_remote_killed(remote)
            return True
        return False

    async def kill_all(self) -> int:
        ids = list(self._active)
        n = 0
        for task_id in ids:
            if await self.kill(task_id):
                n += 1
        if self._remote_active and self._dispatcher is not None:
            self._dispatcher.dispatch_kill_all()
            for task_id, remote in list(self._remote_active.items()):
                self._remote_active.pop(task_id, None)
                await self._emit_remote_killed(remote)
                n += 1
        return n

    async def _audit_killed(self, task_id: str) -> None:
        if self._core_audit is None:
            return
        await self._core_audit.append(
            {
                "kind": "system",
                "context": "system",
                "system": {"event": "task_killed", "task_id": task_id},
            }
        )


class McpWeather(Tool):
    """Home weather via atlas-mcp (Open-Meteo); structured ATLAS fields only."""

    name = "mcp_weather"
    tag = ToolTag.READ
    description = (
        "Current weather at the owner's home (Open-Meteo via ATLAS). Returns temperature, condition and wind. "
        "Use for 'what's the weather' questions about home; not for arbitrary cities."
    )
    args = Obj({})

    def __init__(self, mcp: SocketMcpLink | None) -> None:
        self._mcp = mcp

    async def run(self, args: Mapping[str, Any], prepared: Prepared, decision: Decision, rc: RequestCtx) -> ToolOutput:
        if self._mcp is None:
            return text_output(
                t("weather unavailable: mcp bridge is not configured"), status="error", code="NOT_AVAILABLE"
            )
        reply = await self._mcp.call("call_tool", name="weather.get", args={})
        if not reply.get("ok"):
            code = str(reply.get("code") or "NOT_AVAILABLE")
            return text_output(gen("weather unavailable ({code})", code=code), status="error", code=code)
        result = reply.get("result")
        if not isinstance(result, dict):
            return text_output(t("weather unavailable: bad reply"), status="error", code="NOT_AVAILABLE")
        label = str(result.get("location_label") or "home")[:40]
        condition = str(result.get("condition") or "Unknown").replace(" ", "-")[:40]

        imperial = rc.units == "imperial"  # converted here, so the model never does the arithmetic (1.17.0)

        def _figure(key: str, convert: Callable[[float], float]) -> float | None:
            value = result.get(key)
            if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value):
                return convert(float(value)) if imperial else float(value)
            return None

        figures = {
            "units": "imperial" if imperial else "metric",
            "condition": result.get("condition"),
            "temp": _figure("temp_c", c_to_f),
            "feels_like": _figure("feels_like_c", c_to_f),
            "high": _figure("high_c", c_to_f),
            "low": _figure("low_c", c_to_f),
            "wind": _figure("wind_kph", kph_to_mph),
        }

        def _n(key: str) -> str:
            value = figures[key]
            return f"{value:.1f}" if isinstance(value, float) else "n/a"  # gen() refuses "?"

        out = text_output(
            gen(
                "weather at {label}: {temp} degrees {t} (feels {feels}), {condition}, high {high} / low {low}, "
                "wind {wind} {w}",
                label=label,
                temp=_n("temp"),
                t="Fahrenheit" if imperial else "Celsius",
                feels=_n("feels_like"),
                condition=condition,
                high=_n("high"),
                low=_n("low"),
                wind=_n("wind"),
                w="mph" if imperial else "kph",
            )
        )
        return replace(out, figures=figures)


def c_to_f(c: float) -> float:
    return c * 9 / 5 + 32


def kph_to_mph(kph: float) -> float:
    return kph * 0.621371  # the factor the HUD's Weather panel uses (frontend/hud/src/lib/panels/weather.ts)


class McpSearch(Tool):
    """Web search equivalent: enqueue research summary (never returns page text)."""

    name = "mcp_search"
    tag = ToolTag.QUEUE
    description = (
        "Search the web for a current fact and summarize it; the write-up appears in chat when done. "
        "Use instead of inventing up-to-date facts. Never returns page text to you directly."
    )
    args = Obj(
        {"question": PlainText(300, min_len=1, single_line=True)},
        required=frozenset({"question"}),
    )

    def __init__(self, queue: ResearchQueue) -> None:
        self._queue = queue

    async def run(self, args: Mapping[str, Any], prepared: Prepared, decision: Decision, rc: RequestCtx) -> ToolOutput:
        task = await self._queue.enqueue(args["question"], unattended=False, style=None)
        if not task.dispatched:
            return text_output(
                t("search unavailable: web research is not running here, so nothing was queued"),
                status="error",
                code="NOT_AVAILABLE",
            )
        rc.queued_research += 1
        return text_output(gen("queued search as research task {task_id}", task_id=task.task_id))


_DAY_RE: Final = re.compile(r"\d{4}-\d{2}-\d{2}")
_TITLE_UNSAFE: Final = re.compile(r"[^A-Za-z0-9 _.,:;/@+=()\[\]'#-]+")


def _fig_num(block: Mapping[str, Any], key: str, convert: Callable[[float], float] | None = None) -> str:
    """One figure for gen(): a finite number (converted if asked), one decimal unless whole; else "n/a"."""
    value = block.get(key)
    if not isinstance(value, (int, float)) or isinstance(value, bool) or not math.isfinite(value):
        return "n/a"  # gen() refuses "?"
    number = convert(float(value)) if convert is not None else float(value)
    return str(int(number)) if number.is_integer() else f"{number:.1f}"


def _fig_day(block: Mapping[str, Any], key: str) -> str:
    value = block.get(key)
    return value if isinstance(value, str) and _DAY_RE.fullmatch(value) else "unknown day"


def _fig_title(block: Mapping[str, Any], key: str) -> str:
    """A workout title cut down to what gen() accepts: other characters become spaces, at most 80."""
    value = block.get(key)
    if not isinstance(value, str):
        return "untitled"
    cleaned = " ".join(_TITLE_UNSAFE.sub(" ", value).split())[:80].strip()
    return cleaned or "untitled"


def kg_to_lb(kg: float) -> float:
    return kg * 2.20462


class GetWithings(Tool):
    name = "get_withings"
    tag = ToolTag.READ
    description = (
        "The owner's latest Withings weight and the day it was measured, held by ATLAS. Weight is the only "
        "Withings figure ATLAS has: repeat it with its day and unit; do not mention or invent other measures."
    )
    args = Obj({})

    def __init__(self, health: HealthFigures) -> None:
        self._health = health

    async def run(self, args: Mapping[str, Any], prepared: Prepared, decision: Decision, rc: RequestCtx) -> ToolOutput:
        fig = self._health.latest
        block = fig.get("withings") if isinstance(fig, dict) else None
        if not isinstance(block, dict) or not block:
            return text_output(t("withings: not connected or no recent figures"))
        if _fig_num(block, "weight_kg") == "n/a":
            return text_output(t("withings: connected, but no weight among the recent measures"))
        imperial = rc.units == "imperial"  # events.v1 1.17.0: converted here, never by the model
        return text_output(
            gen(
                "withings: weight {weight} {unit}, measured {day}",
                weight=_fig_num(block, "weight_kg", kg_to_lb if imperial else None),
                unit="lb" if imperial else "kg",
                day=_fig_day(block, "weight_day"),
            )
        )


class GetOura(Tool):
    name = "get_oura"
    tag = ToolTag.READ
    description = (
        "The owner's latest Oura daily scores (sleep, readiness, activity; 0 to 100) and their days, held by "
        "ATLAS. Repeat the numbers; do not invent scores."
    )
    args = Obj({})

    def __init__(self, health: HealthFigures) -> None:
        self._health = health

    async def run(self, args: Mapping[str, Any], prepared: Prepared, decision: Decision, rc: RequestCtx) -> ToolOutput:
        fig = self._health.latest
        block = fig.get("oura") if isinstance(fig, dict) else None
        if not isinstance(block, dict) or not block:
            return text_output(t("oura: not connected or no recent figures"))
        return text_output(
            gen(
                "oura: sleep score {sleep} ({sleep_day}), readiness score {ready} ({ready_day}), "
                "activity score {act} ({act_day}); n/a means no score",
                sleep=_fig_num(block, "sleep_score"),
                sleep_day=_fig_day(block, "sleep_day"),
                ready=_fig_num(block, "readiness_score"),
                ready_day=_fig_day(block, "readiness_day"),
                act=_fig_num(block, "activity_score"),
                act_day=_fig_day(block, "activity_day"),
            )
        )


class GetHevy(Tool):
    name = "get_hevy"
    tag = ToolTag.READ
    description = (
        "The owner's latest Hevy workout summary held by ATLAS (title, day, duration, exercise and set counts). "
        "Repeat those fields; do not invent workouts, weights or set details."
    )
    args = Obj({})

    def __init__(self, health: HealthFigures) -> None:
        self._health = health

    async def run(self, args: Mapping[str, Any], prepared: Prepared, decision: Decision, rc: RequestCtx) -> ToolOutput:
        fig = self._health.latest
        block = fig.get("hevy") if isinstance(fig, dict) else None
        if not isinstance(block, dict) or "last_day" not in block:
            return text_output(t("hevy: not connected or no recent workout"))
        return text_output(
            gen(
                "hevy: last workout {title} on {day}, {minutes} minutes, {exercises} exercises, {sets} sets; "
                "n/a means not recorded",
                title=_fig_title(block, "last_title"),
                day=_fig_day(block, "last_day"),
                minutes=_fig_num(block, "duration_min"),
                exercises=_fig_num(block, "exercise_count"),
                sets=_fig_num(block, "set_count"),
            )
        )


class QueueResearch(Tool):
    name = "queue_research"
    tag = ToolTag.QUEUE
    description = (
        "Research a topic on the web and write up the result; it appears in the chat when done. Use it for "
        "essays, reports, articles and other write-ups the user asks for (form essay or report, with words "
        "and tone), and for current facts (form summary, the default). question is a short search query in "
        "your own words: research never sees email, Discord, calendar or memory data, and $VAR references "
        "are refused."
    )
    args = Obj(
        {
            "question": PlainText(300, min_len=1, single_line=True),
            "form": Enum(("summary", *WRITE_FORMS)),
            "words": Int(MIN_WORDS, MAX_WORDS),
            "tone": Enum(WRITE_TONES),
        },
        required=frozenset({"question"}),
    )

    def __init__(self, queue: ResearchQueue) -> None:
        self._queue = queue

    async def run(self, args: Mapping[str, Any], prepared: Prepared, decision: Decision, rc: RequestCtx) -> ToolOutput:
        form = args.get("form", "summary")
        style = (
            WriteStyle(form, int(args.get("words", DEFAULT_WORDS)), str(args.get("tone", "neutral")))
            if form in WRITE_FORMS
            else None
        )
        task = await self._queue.enqueue(args["question"], unattended=rc.context is Context.UNATTENDED, style=style)
        if not task.dispatched:
            # Nothing will run it: say so, so the reply cannot claim research is under way.
            return text_output(
                t("research unavailable: web research is not running here, so nothing was queued"),
                status="error",
                code="NOT_AVAILABLE",
            )
        rc.queued_research += 1
        return text_output(gen("queued research task {task_id}", task_id=task.task_id))


# --- propose ---------------------------------------------------------------------------------------


class ProposeAction(Tool):
    name = "propose_action"
    tag = ToolTag.PROPOSE
    description = (
        "Propose an email, Discord post or research schedule. Nothing is sent: the user reviews the exact "
        "payload in the HUD and approves it with a PIN. Give kind and exactly the fields of that kind; summary "
        "(one line for the card) is optional:\n"
        "- email.send: to, body; optional subject, cc, in_reply_to (the $EMAIL_n being answered). "
        'For the account owner use to: ["myself"] (or me/self) — a real address is fine too.\n'
        "- discord.post: content; optional channel_id when exactly one channel is allowlisted (omit it then).\n"
        "- research.schedule: question, every_minutes (60 to 10080).\n"
        "When the user asks you to post or email, gather what you need and call propose_action in the same "
        "turn — do not ask them to confirm the draft in chat (the HUD + PIN is the confirmation).\n"
        "Text fields take literal text or a $VAR name. body and content are lists of parts joined in order. "
        'A $VAR must be a whole value or a whole list entry, never inside other text: ["Summary: ", "$SUMMARY_1"].'
    )
    args = PROPOSE_ARGS

    def __init__(
        self,
        proposer: ActionProposer,
        channel_labels: Mapping[str, str],
        *,
        self_address: str | None = None,
    ) -> None:
        self._proposer = proposer
        self._labels = dict(channel_labels)
        self._self_address = self_address
        # Instance description so the model sees the live allowlist (same idea as myself for email).
        if len(channel_labels) == 1:
            cid, label = next(iter(channel_labels.items()))
            self.description = (
                f"{type(self).description} Only Discord channel: {label} ({cid}). "
                "For discord.post omit channel_id (or pass that #name); never ask the user for a channel id."
            )
        elif channel_labels:
            listed = ", ".join(
                f"{label} → {cid}" for cid, label in sorted(channel_labels.items(), key=lambda kv: kv[1].casefold())
            )
            self.description = (
                f"{type(self).description} Allowlisted Discord channels (pass #name or channel_id): {listed}."
            )
        else:
            self.description = (
                f"{type(self).description} No Discord channels are allowlisted; do not propose discord.post."
            )

    def prepare(self, args: Mapping[str, Any], rc: RequestCtx) -> Prepared:
        arg_taint(args, rc.store)  # undefined references fail first, with the same code as elsewhere
        try:
            draft = draft_payload(args, rc.store, self._labels, self_address=self._self_address)
        except DraftError as exc:
            raise ToolError(exc.code, exc.detail) from None
        return Prepared(draft.args, draft.action, draft)

    async def run(self, args: Mapping[str, Any], prepared: Prepared, decision: Decision, rc: RequestCtx) -> ToolOutput:
        assert prepared.draft is not None  # noqa: S101 - set by prepare()
        action = await self._proposer.propose(
            prepared.draft,
            decision,
            args.get("summary") or default_summary(prepared.draft, args),
            context=rc.context,
            correlation_id=rc.correlation_id,
        )
        rc.pending_actions.append(action.action_id)
        warnings = ", ".join(w.value for w in action.warnings) or "none"
        flag = "tainted" if action.provenance.tainted else "trusted"
        return text_output(
            gen(
                "action {action_id} ({kind}) is pending the user's approval in the HUD; "
                "provenance: {flag}; warnings: {warnings}. It has not been sent.",
                action_id=action.action_id,
                kind=action.kind,
                flag=flag,
                warnings=warnings,
            )
        )


@dataclass(frozen=True)
class ToolDeps:
    clock_ms: Callable[[], int]
    index: ItemIndex
    memory: MemoryStore
    history: HistoryStore
    skills: SkillStore
    research: ResearchQueue
    proposer: ActionProposer
    reader: QuarantinedReader
    allowlists: Allowlists = field(default_factory=Allowlists)
    channel_labels: Mapping[str, str] = field(default_factory=dict)
    portfolio: PortfolioFigures = field(default_factory=PortfolioFigures)
    health: HealthFigures = field(default_factory=HealthFigures)
    mcp: SocketMcpLink | None = None
    learning: LearningLog | None = None


def all_tool_types() -> Sequence[type[Tool]]:
    return (
        GetTime,
        GetPortfolio,
        ReadIndex,
        SearchMemory,
        SearchHistory,
        AskReader,
        QueueResearch,
        McpWeather,
        McpSearch,
        GetWithings,
        GetOura,
        GetHevy,
        ProposeAction,
    )
