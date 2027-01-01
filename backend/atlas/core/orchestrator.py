"""The planner orchestrator: a thin asyncio loop with an explicit state machine (PLAN.md §2.9, R-AGT).

Per request::

    RECEIVED -> PLANNING -> (DISPATCHING -> PLANNING)* -> RESPONDING -> DONE
                     \\-> FAILED | BUDGET_EXHAUSTED  (from PLANNING or DISPATCHING)

* The model is reached only through ``LLMBackend``; the prompt only through ``PlannerContext``, so
  tainted text can't be rendered into it (``atlas.core.prompt``).
* Budgets per request: LLM steps (reader calls count), tool calls, tokens and wall time (an absolute
  ``time.monotonic()`` deadline shared with every nested call).
* Every tool call goes: known tool? -> strict JSON -> closed schema -> ``$VAR`` references defined ->
  tool-specific preparation -> **policy engine** -> audit -> run. Malformed calls, unknown tools and
  undefined variables are refused with a code the model sees; nothing is repaired or guessed. Too
  many refusals in a row end the request.
* Every decision is audited: ``tool_call`` for reads and refusals, ``action_proposed`` (written by
  the proposer) for proposals. If the audit service is unavailable the request fails closed.
* The orchestrator has no handle on approvals or the executor. Approving is not something a model,
  a tool or a transcript can do.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import re
import secrets
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Final

from atlas.audit.client import AuditError
from atlas.core.auditing import AuditSink, tool_call_record
from atlas.core.claims import NO_ACTION_REPLY, NO_WRITING_REPLY, claims_unmade_action, claims_unstarted_writing
from atlas.core.conversation import conversation_prompt, recent_history, wants_tools
from atlas.core.health.latency import record_turn_ms
from atlas.core.pending import MAX_REFUSAL_DETAIL, ProposalFailed
from atlas.core.persona import DEFAULT_PERSONA, compose_system_prompt
from atlas.core.pin import valid_pin
from atlas.core.prompt import PlannerContext, PromptPart, TrustedText, authored_texts, gen, t
from atlas.core.registry import REGISTRY_BUILDERS, ToolRegistry, discord_registry
from atlas.core.schema import SchemaError, collect_refs, strict_json_loads
from atlas.core.taint import EMBEDDED_VAR_RE, Provenance, SourceKind, TaintLeak, VariableStore
from atlas.core.tools import RequestCtx, ToolDeps, ToolError, ToolOutput, text_output
from atlas.llm.interface import (
    AuthenticationFailed,
    DeadlineExceeded,
    LLMBackend,
    LLMError,
    Message,
    ToolCall,
    ToolSpec,
)
from atlas.memory.inject import injection_parts
from atlas.memory.skill_inject import skill_parts
from atlas.memory.skill_match import match_skill
from atlas.memory.skills import Skill
from atlas.policy.engine import ArgTaint, PolicyInput, Verdict, decide
from atlas.policy.types import Context

log = logging.getLogger("atlas.core.orchestrator")

# Voice first, then the operating rules (persona.py). The rules are what the code enforces; the voice
# does not relax them. ``jarvis`` is the default. B5 and the orchestrator both read this object.
SYSTEM_PROMPT: Final = TrustedText(compose_system_prompt())

MALFORMED_CODES: Final = frozenset({"UNKNOWN_TOOL", "MALFORMED_ARGS", "INVALID_ARGS", "UNDEFINED_VARIABLE"})
_CALL_ID_RE: Final = re.compile(r"[A-Za-z0-9_-]{1,64}")
MAX_CALLS_PER_TURN: Final = 8
MAX_HISTORY_TURNS: Final = 6  # recent exchanges replayed so "it" can refer to the last thing discussed


@dataclass(frozen=True, slots=True)
class Budget:
    max_steps: int = 8
    max_tool_calls: int = 16
    max_tokens: int = 24_000
    wall_s: float = 60.0
    max_malformed: int = 3  # consecutive refused calls of the MALFORMED_CODES kinds
    per_call_max_tokens: int = 1024


DEFAULT_BUDGETS: Final = {
    Context.INTERACTIVE: Budget(),
    Context.UNATTENDED: Budget(max_steps=12, max_tool_calls=24, max_tokens=48_000, wall_s=300.0),
}


class Phase(StrEnum):
    RECEIVED = "received"
    PLANNING = "planning"
    DISPATCHING = "dispatching"
    RESPONDING = "responding"
    DONE = "done"
    FAILED = "failed"
    BUDGET_EXHAUSTED = "budget_exhausted"


TRANSITIONS: Final[dict[Phase, frozenset[Phase]]] = {
    Phase.RECEIVED: frozenset({Phase.PLANNING, Phase.FAILED}),
    Phase.PLANNING: frozenset({Phase.DISPATCHING, Phase.RESPONDING, Phase.FAILED, Phase.BUDGET_EXHAUSTED}),
    Phase.DISPATCHING: frozenset({Phase.PLANNING, Phase.FAILED, Phase.BUDGET_EXHAUSTED}),
    Phase.RESPONDING: frozenset({Phase.DONE, Phase.FAILED}),
    Phase.DONE: frozenset(),
    Phase.FAILED: frozenset(),
    Phase.BUDGET_EXHAUSTED: frozenset(),
}
TERMINAL: Final = frozenset({Phase.DONE, Phase.FAILED, Phase.BUDGET_EXHAUSTED})


@dataclass
class Outcome:
    request_id: str
    context: Context
    phase: Phase = Phase.RECEIVED
    trace: list[Phase] = field(default_factory=lambda: [Phase.RECEIVED])
    reply: tuple[PromptPart, ...] = ()
    code: str | None = None
    steps: int = 0
    tool_calls: int = 0
    tokens: int = 0
    pending_actions: list[str] = field(default_factory=list)
    refusals: list[str] = field(default_factory=list)
    ran_tools: list[str] = field(default_factory=list)

    def go(self, phase: Phase) -> None:
        if phase not in TRANSITIONS[self.phase]:
            raise RuntimeError(f"illegal orchestrator transition {self.phase} -> {phase}")
        self.phase = phase
        self.trace.append(phase)


class _Stop(Exception):
    def __init__(self, phase: Phase, code: str) -> None:
        super().__init__(code)
        self.phase = phase
        self.code = code


class Orchestrator:
    def __init__(
        self,
        backend: LLMBackend,
        deps: ToolDeps,
        audit: AuditSink,
        *,
        budgets: Mapping[Context, Budget] | None = None,
        monotonic: Callable[[], float] = time.monotonic,
        new_id: Callable[[], str] = lambda: "req-" + secrets.token_hex(8),
        persona: str = DEFAULT_PERSONA,
    ) -> None:
        self._backend = backend
        self._deps = deps
        self._audit = audit
        self._budgets = dict(DEFAULT_BUDGETS if budgets is None else budgets)
        self._monotonic = monotonic
        self._new_id = new_id
        self._persona = persona
        self._system_prompt = (
            SYSTEM_PROMPT if persona == DEFAULT_PERSONA else TrustedText(compose_system_prompt(persona))
        )
        self._conversation_prompt = TrustedText(conversation_prompt(persona))
        self._registries: dict[Context, ToolRegistry] = {}
        #: ``inject`` in memory-settings.json (events.v1 1.15.0). Off: rows are kept but not shown to the model.
        self.inject_memory = True

    @property
    def backend(self) -> LLMBackend:
        return self._backend

    @property
    def deps(self) -> ToolDeps:
        return self._deps

    @property
    def persona(self) -> str:
        return self._persona

    async def dispatch_routed(
        self, text: str, call: ToolCall, *, store: VariableStore, units: str = "metric"
    ) -> ToolOutput:
        """Run one tool call that atlas-core built from the user's own words (``writing_route``, ``weather_route``), not the model.

        Interactive context only. It goes through ``_dispatch`` exactly as a model's call would: the taint check
        on every authored string, the argument schema, ``prepare``, the policy decision and the ``tool_call``
        audit record. Only the planner loop is skipped.
        """
        budget = self._budgets[Context.INTERACTIVE]
        rc = RequestCtx(
            store=store,
            context=Context.INTERACTIVE,
            correlation_id=self._new_id(),
            deadline=self._monotonic() + budget.wall_s,
            audit=self._audit,
            request_text=text,
            units=units,
        )
        store.prune(self._deps.index.resource_ids())
        return await self._dispatch(call, self.registry(Context.INTERACTIVE), rc)

    def registry(self, context: Context) -> ToolRegistry:
        if context not in self._registries:
            self._registries[context] = REGISTRY_BUILDERS[context](self._deps)
        return self._registries[context]

    async def handle(
        self,
        text: str,
        *,
        store: VariableStore,
        context: Context = Context.INTERACTIVE,
        correlation_id: str | None = None,
        history: Sequence[tuple[str, tuple[PromptPart, ...]]] = (),
        units: str = "metric",
        pin: str | None = None,
        attached_skill: Skill | None = None,
        discord: bool = False,
    ) -> Outcome:
        if context not in (Context.INTERACTIVE, Context.UNATTENDED):
            raise ValueError("the planner runs only in the interactive or unattended context")
        budget = self._budgets[context]
        outcome = Outcome(correlation_id or self._new_id(), context)
        rc = RequestCtx(
            store=store,
            context=context,
            correlation_id=outcome.request_id,
            deadline=self._monotonic() + budget.wall_s,
            audit=self._audit,
            request_text=text,
            units=units,
        )
        # Drop expired variables and items the index no longer holds, with their fingerprints (F2, F8).
        store.prune(self._deps.index.resource_ids())
        registry = discord_registry(self._deps) if discord else self.registry(context)
        specs = registry.specs()
        corpus = [s.description for s in specs] + [str(s.parameters) for s in specs]
        planner = PlannerContext(self._system_prompt, store, corpus)
        remembered = (
            injection_parts(
                self._deps.memory,
                store.index,
                self._deps.index.list(None, limit=self._deps.index.MAX_ITEMS, unread_only=False),
                query=text,
            )
            if self.inject_memory and not discord
            else None
        )
        if remembered is not None:
            planner.add_user_parts(remembered)
        if context is Context.INTERACTIVE and not discord:
            matched = match_skill(self._deps.skills, text)
            if matched is not None:
                guided = skill_parts(matched)
                if guided is not None:
                    planner.add_user_parts(guided)
                    self._deps.skills.mark_used(matched.skill_id)
        elif attached_skill is not None and attached_skill.status == "active":
            guided = skill_parts(attached_skill)
            if guided is not None:
                planner.add_user_parts(guided)
                self._deps.skills.mark_used(attached_skill.skill_id)
        for earlier, reply in tuple(history)[-MAX_HISTORY_TURNS:]:
            if isinstance(earlier, str) and earlier:
                planner.add_exchange(earlier, reply)
        pinned = self._pin_parts(store, pin)
        if pinned is not None:
            planner.add_user_parts(pinned)
        planner.add_user(TrustedText(text))
        outcome.go(Phase.PLANNING)
        try:
            await self._loop(planner, registry, specs, rc, budget, outcome)
        except _Stop as stop:
            outcome.code = stop.code
            outcome.go(stop.phase)
        except AuditError:
            outcome.code = "AUDIT_UNAVAILABLE"
            outcome.go(Phase.FAILED)
        except Exception as exc:  # review F8: never let a bug escape as an exception carrying content
            log.error("request %s failed internally: %s", outcome.request_id, type(exc).__name__)
            outcome.code = "INTERNAL"
            if outcome.phase not in TERMINAL:
                outcome.go(Phase.FAILED)
        finally:
            outcome.steps, outcome.tokens = rc.steps, rc.tokens
            outcome.pending_actions = list(rc.pending_actions)
        return outcome

    async def converse(
        self, text: str, *, store: VariableStore, history: Sequence[tuple[str, tuple[PromptPart, ...]]] = ()
    ) -> Outcome | None:
        """One conversation turn (``atlas.core.conversation``): its own prompt, no tools, one model call.

        ``None``: this needs the planner after all, so the caller runs ``handle``. That covers a reply that asks
        for tools, tries to call one, or claims an action, and a prompt the taint scan refuses (``handle`` then
        refuses and records it). A model failure is an outcome, not ``None``: asking again would only wait twice.
        """
        budget = self._budgets[Context.INTERACTIVE]
        outcome = Outcome(self._new_id(), Context.INTERACTIVE)
        rc = RequestCtx(
            store=store,
            context=Context.INTERACTIVE,
            correlation_id=outcome.request_id,
            deadline=self._monotonic() + budget.wall_s,
            audit=self._audit,
            request_text=text,
        )
        store.prune(self._deps.index.resource_ids())
        planner = PlannerContext(self._conversation_prompt, store)
        if self.inject_memory:
            held = self._deps.index.list(None, limit=self._deps.index.MAX_ITEMS, unread_only=False)
            remembered = injection_parts(self._deps.memory, store.index, held, query=text)
            if remembered is not None:
                planner.add_user_parts(remembered)
        for earlier, reply in recent_history(history):
            planner.add_exchange(earlier, reply)
        planner.add_user(TrustedText(text))
        outcome.go(Phase.PLANNING)
        try:
            out, calls = await self._call_model(planner.render(), (), budget.per_call_max_tokens, rc)
        except TaintLeak:
            return None
        except _Stop as stop:
            outcome.code = stop.code
            outcome.go(stop.phase)
            return outcome
        if calls or not out.strip() or wants_tools(out):
            return None
        if claims_unmade_action(out) or claims_unstarted_writing(out):
            return None
        outcome.go(Phase.RESPONDING)
        outcome.steps, outcome.tokens = rc.steps, rc.tokens
        outcome.reply = reply_parts(out, store)
        outcome.go(Phase.DONE)
        return outcome

    def _pin_parts(self, store: VariableStore, pin: str | None) -> tuple[PromptPart, ...] | None:
        """Bind the pinned index item and name it to the planner. The body stays behind the reader."""
        resource_id = valid_pin(pin)
        if resource_id is None:
            return None
        item = self._deps.index.get(resource_id)
        if item is None and resource_id.startswith("gcal:event/h"):
            # The HUD hashed a panel suffix that was already the index hash (non-plain provider id).
            want = resource_id.removeprefix("gcal:event/h")
            for rid in self._deps.index.resource_ids():
                if not rid.startswith("gcal:event/h"):
                    continue
                digest = hashlib.sha256(rid.removeprefix("gcal:event/h").encode()).hexdigest()[:40]
                if digest == want:
                    item = self._deps.index.get(rid)
                    break
        if item is None:
            return (t("The user pinned an item that is no longer in the index."),)
        prefix = "EMAIL" if item.source.kind is SourceKind.EMAIL else "EVENT"
        ref = store.bind_item(prefix, item, f"{item.source.kind.value} item")
        return (
            t("The user pinned "),
            ref,
            t(
                ". The user pinned this item for the current question. Words like this, that, and it refer to it. "
                "Call ask_reader with that reference to learn about it. You never see the body."
            ),
        )

    async def _loop(
        self,
        planner: PlannerContext,
        registry: ToolRegistry,
        specs: Sequence[ToolSpec],
        rc: RequestCtx,
        budget: Budget,
        outcome: Outcome,
    ) -> None:
        malformed_streak = 0
        while True:
            if rc.steps >= budget.max_steps:
                raise _Stop(Phase.BUDGET_EXHAUSTED, "STEP_BUDGET")
            if rc.tokens >= budget.max_tokens:
                raise _Stop(Phase.BUDGET_EXHAUSTED, "TOKEN_BUDGET")
            if self._monotonic() >= rc.deadline:
                raise _Stop(Phase.BUDGET_EXHAUSTED, "DEADLINE")
            try:
                messages = planner.render()
            except TaintLeak:
                log.error("tainted text reached a planner prompt; request %s refused", rc.correlation_id)
                await self._audit.append(
                    {"kind": "system", "context": rc.context.value, "correlation_id": rc.correlation_id,
                     "system": {"event": "error_forwarded", "code": "TAINT_LEAK"}}
                )  # fmt: skip
                raise _Stop(Phase.FAILED, "TAINT_LEAK") from None
            max_tokens = max(1, min(budget.per_call_max_tokens, budget.max_tokens - rc.tokens))
            text, calls = await self._call_model(messages, specs, max_tokens, rc)
            if calls:
                outcome.go(Phase.DISPATCHING)
                calls = _normalize_ids(calls)
                planner.add_assistant(TrustedText(text), calls)
                for call in calls:
                    outcome.tool_calls += 1
                    if outcome.tool_calls > budget.max_tool_calls:
                        raise _Stop(Phase.BUDGET_EXHAUSTED, "TOOL_CALL_BUDGET")
                    if rc.steps >= budget.max_steps:  # reader calls are steps too
                        raise _Stop(Phase.BUDGET_EXHAUSTED, "STEP_BUDGET")
                    out = await self._dispatch(call, registry, rc)
                    if out.status == "ok":
                        outcome.ran_tools.append(call.name)
                    if out.status != "ok" and out.code is not None:
                        outcome.refusals.append(out.code)
                    malformed_streak = malformed_streak + 1 if out.code in MALFORMED_CODES else 0
                    if not planner.add_tool_result(call.id, out.parts()):
                        # The result carried tainted text: withheld (the planner sees a fixed refusal), and
                        # recorded, but the request goes on (review F2).
                        outcome.refusals.append("TOOL_RESULT_WITHHELD")
                        await self._audit.append(
                            {"kind": "system", "context": rc.context.value, "correlation_id": rc.correlation_id,
                             "system": {"event": "error_forwarded", "code": "TOOL_RESULT_WITHHELD"}}
                        )  # fmt: skip
                if malformed_streak >= budget.max_malformed:
                    raise _Stop(Phase.FAILED, "MODEL_MALFORMED")
                outcome.go(Phase.PLANNING)
                continue
            outcome.go(Phase.RESPONDING)
            # Only a task something will run: a queue_research call that came back NOT_AVAILABLE does not count.
            allow_queued = bool(self._deps.research.tasks)
            if (
                not rc.pending_actions
                and not self._deps.proposer.has_pending()
                and claims_unmade_action(text, allow_queued=allow_queued)
            ):
                # The reply says a proposal exists, or types a tool call out, but no card was created (RT-14).
                text = NO_ACTION_REPLY
                outcome.refusals.append("CLAIM_WITHOUT_ACTION")
                await self._audit.append(
                    {"kind": "system", "context": rc.context.value, "correlation_id": rc.correlation_id,
                     "system": {"event": "error_forwarded", "code": "CLAIM_WITHOUT_ACTION"}}
                )  # fmt: skip
            elif rc.queued_research == 0 and claims_unstarted_writing(text):
                # The reply says an essay or report is under way, but this request queued nothing (B6 re-run).
                text = NO_WRITING_REPLY
                outcome.refusals.append("CLAIM_WITHOUT_ACTION")
                await self._audit.append(
                    {"kind": "system", "context": rc.context.value, "correlation_id": rc.correlation_id,
                     "system": {"event": "error_forwarded", "code": "CLAIM_WITHOUT_ACTION"}}
                )  # fmt: skip
            outcome.reply = reply_parts(text, rc.store)
            outcome.go(Phase.DONE)
            return

    async def _call_model(
        self, messages: list[Message], specs: Sequence[ToolSpec], max_tokens: int, rc: RequestCtx
    ) -> tuple[str, list[ToolCall]]:
        remaining = rc.deadline - self._monotonic()
        text: list[str] = []
        calls: list[ToolCall] = []
        usage = None
        started = self._monotonic()
        try:
            async with asyncio.timeout(max(remaining, 0.001)):
                async for delta in self._backend.chat(
                    messages, max_tokens=max_tokens, tools=list(specs), deadline=rc.deadline
                ):
                    text.append(delta.text)
                    calls.extend(delta.tool_calls)
                    if delta.usage is not None:
                        usage = delta.usage
                    if len(calls) > MAX_CALLS_PER_TURN:
                        raise _Stop(Phase.FAILED, "MODEL_MALFORMED")
        except (TimeoutError, DeadlineExceeded):
            raise _Stop(Phase.BUDGET_EXHAUSTED, "DEADLINE") from None
        except AuthenticationFailed:
            raise _Stop(Phase.FAILED, "LLM_AUTH_FAILED") from None
        except LLMError:
            raise _Stop(Phase.FAILED, "LLM_ERROR") from None
        record_turn_ms((self._monotonic() - started) * 1000.0)
        rc.steps += 1
        out = "".join(text)
        if usage is not None:
            rc.tokens += usage.prompt_tokens + usage.completion_tokens
        else:
            rc.tokens += (sum(len(m.content) for m in messages) + len(out)) // 4 + 1
        return out, calls

    async def _refuse(
        self, rc: RequestCtx, tool: str, args: Mapping[str, Any], code: str, status: str, detail: str = ""
    ) -> ToolOutput:
        await self._audit.append(
            tool_call_record(
                context=rc.context, correlation_id=rc.correlation_id, tool=tool, args=args, status=status, code=code
            )
        )
        if detail:
            try:
                text = gen("refused: {code} ({detail})", code=code, detail=detail)
            except TypeError:  # not plain enough for gen(): leave it out rather than fail the request
                text = gen("refused: {code}", code=code)
        else:
            text = gen("refused: {code}", code=code)
        return text_output(text, status=status, code=code)

    async def _dispatch(self, call: ToolCall, registry: ToolRegistry, rc: RequestCtx) -> ToolOutput:
        tool = registry.get(call.name)
        # Whatever the model wrote (name, raw arguments, every decoded string) must not carry tainted text:
        # the tool never runs if it does (review F2, M5).
        if any(rc.store.index.contains(text) for text in authored_texts(call)):
            return await self._refuse(rc, call.name, {}, "TAINT_LEAK", "refused")
        if tool is None:
            decision = decide(PolicyInput(rc.context, call.name, None, False))
            return await self._refuse(rc, call.name, {}, decision.code, "denied")
        try:
            args = strict_json_loads(call.arguments_json or "{}")
        except ValueError:
            return await self._refuse(rc, tool.name, {}, "MALFORMED_ARGS", "refused")
        if not isinstance(args, dict):
            return await self._refuse(rc, tool.name, {}, "MALFORMED_ARGS", "refused")
        try:
            tool.args.validate(args)
        except SchemaError as exc:
            return await self._refuse(rc, tool.name, args, "INVALID_ARGS", "refused", schema_detail(exc.errors))
        # Whatever happens next (including a refusal that reveals something about a $VAR, such as
        # INVALID_RECIPIENT), the planner's next step now depends on the referenced values (review F6).
        rc.influence = rc.influence.union(*self._referenced_provenance(args, rc))
        try:
            prepared = tool.prepare(args, rc)
        except ToolError as exc:
            return await self._refuse(rc, tool.name, args, exc.code, "refused", exc.detail)
        decision = decide(
            PolicyInput(
                context=rc.context,
                tool_name=tool.name,
                tool_tag=tool.tag,
                registered=True,
                args=prepared.args if isinstance(prepared.args, ArgTaint) else ArgTaint(),
                action=prepared.action,
                influence=rc.influence,
                allowlists=self._deps.allowlists,
                calls_so_far=dict(rc.calls),
                proposals_so_far=rc.proposals,
            )
        )
        if decision.verdict is Verdict.DENY:
            return await self._refuse(rc, tool.name, args, decision.code, "denied")
        rc.calls[tool.name] += 1
        if decision.verdict is Verdict.PROPOSE:
            rc.proposals += 1
            try:
                out = await tool.run(args, prepared, decision, rc)  # writes action_proposed itself
            except (ToolError, ProposalFailed) as exc:
                return await self._refuse(rc, tool.name, args, exc.code, "refused")
            rc.influence = rc.influence.union(out.influence)
            return out
        try:
            out = await tool.run(args, prepared, decision, rc)
        except ToolError as exc:
            return await self._refuse(rc, tool.name, args, exc.code, "error")
        rc.influence = rc.influence.union(out.influence)
        await self._audit.append(
            tool_call_record(
                context=rc.context, correlation_id=rc.correlation_id, tool=tool.name, args=args,
                status=out.status, code=out.code, data_accessed=out.data_accessed,
            )
        )  # fmt: skip
        return out

    @staticmethod
    def _referenced_provenance(args: Mapping[str, Any], rc: RequestCtx) -> list[Provenance]:
        out = []
        for name in collect_refs(dict(args)):
            var = rc.store.lookup(name)
            if var is not None:
                out.append(var.provenance)
        return out


_ERROR_PATH_RE: Final = re.compile(r"args\.([a-z_]{1,32})")


def schema_detail(errors: Sequence[str]) -> str:
    """What was wrong with a tool call's arguments, by field name only.

    Error paths are built from the schema's own field names (an undeclared key is reported as "args:
    unknown key", never by its name), and the messages are reduced to three fixed words, so nothing the
    model wrote comes back to it.
    """
    out: list[str] = []
    for error in errors:
        path, _, message = error.partition(": ")
        match = _ERROR_PATH_RE.match(path)
        if match is None:
            item = "unknown field" if message == "unknown key" else "arguments malformed"
        elif message == "required":
            item = f"missing {match.group(1)}"
        elif "embeds a variable reference" in message:
            item = f"{match.group(1)}: a reference must be a whole value, not inside text"
        else:
            item = f"invalid {match.group(1)}"
        if item not in out and len("; ".join([*out, item])) <= MAX_REFUSAL_DETAIL:
            out.append(item)
    return "; ".join(out)


def _normalize_ids(calls: Sequence[ToolCall]) -> list[ToolCall]:
    seen: set[str] = set()
    out: list[ToolCall] = []
    for i, call in enumerate(calls):
        call_id = call.id if _CALL_ID_RE.fullmatch(call.id or "") and call.id not in seen else f"call_{i}"
        seen.add(call_id)
        name = call.name if isinstance(call.name, str) else ""
        args = call.arguments_json if isinstance(call.arguments_json, str) else ""
        out.append(ToolCall(call_id, name[:128], args))
    return out


def reply_parts(text: str, store: VariableStore) -> tuple[PromptPart, ...]:
    """The final answer for display: ``$VAR`` mentions become references (shown by reference)."""
    parts: list[PromptPart] = []
    pos = 0
    for match in EMBEDDED_VAR_RE.finditer(text):
        if match.start() > pos:
            parts.append(TrustedText(text[pos : match.start()]))
        var = store.lookup(match.group(0))
        parts.append(var.ref if var is not None else TrustedText("[unknown reference]"))
        pos = match.end()
    if pos < len(text):
        parts.append(TrustedText(text[pos:]))
    return tuple(parts)


__all__ = ["Budget", "Orchestrator", "Outcome", "Phase", "reply_parts"]
