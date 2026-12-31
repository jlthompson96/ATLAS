"""Pending actions: ``propose_action`` builds the exact payload a human will approve (PLAN.md §2.9, §4.5).

1. ``draft_payload`` resolves the planner's arguments into the exact payload. ``$VAR`` references
   are resolved here, in code the planner never sees the output of: the payload goes to the HUD (as
   ``payload_canonical``) and later to the executor, never back into a planner prompt. The union of
   the referenced values' provenance travels with the draft.
2. The policy engine decides (always ``PROPOSE`` for a valid draft, or ``DENY``).
3. ``ActionProposer.propose`` canonicalizes the payload with JCS, hashes it, writes the
   ``action_proposed`` audit record (durable, fail closed), stores the action and emits
   ``action.pending`` exactly as events.v1 defines it.

The planner learns only the action ID and that approval is pending.
"""

from __future__ import annotations

import re
import secrets
import unicodedata
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Final, Protocol

from atlas.core.auditing import AuditSink, action_record
from atlas.core.schema import Array, Enum, Int, Obj, PlainText, Ref, RefOr
from atlas.core.taint import (
    EMPTY_PROVENANCE,
    VAR_NAME_RE,
    Provenance,
    TaintedStr,
    UntrustedContent,
    VariableStore,
)
from atlas.policy.engine import ArgTaint, Decision, ProposedAction, Recipient, Verdict
from atlas.policy.payloads import (
    EMAIL_RE,
    MAX_EMAIL_BODY,
    PROPOSABLE_KINDS,
    canonical_text,
    display_clean,
    mailbox_address,
    payload_sha256,
    valid_email,
    validate_payload,
)
from atlas.policy.types import ActionState, Context, ProposalWarning

DEFAULT_TTL_MS: Final = 60 * 60 * 1000  # one hour, as in the mock scenarios
MAX_PARTS: Final = 20


class EventSink(Protocol):
    """Where atlas-core sends events.v1 server payloads (atlas-ui adds the envelope)."""

    async def emit(self, type_: str, payload: Mapping[str, Any]) -> None: ...


MAX_REFUSAL_DETAIL: Final = 120  # shown to the planner through gen(), which takes values up to 128 characters


class DraftError(Exception):
    """``code`` is UPPER_SNAKE; ``detail`` names fields only (ATLAS constants, never model text)."""

    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


# Bare addresses, or me/myself/self (resolved to the account owner when configured on the Mac).
_EMAIL_TEXT = PlainText(
    254,
    pattern=rf"(?:{EMAIL_RE.pattern}|me|myself|self)",
    single_line=True,
)

PROPOSE_ARGS: Final = Obj(
    {
        "kind": Enum(tuple(sorted(k.value for k in PROPOSABLE_KINDS)), description="What to do."),
        "summary": PlainText(
            200,
            min_len=1,
            single_line=True,
            description="Optional one line for the approval card; ATLAS writes one from the payload if left out.",
        ),
        "to": Array(
            RefOr(_EMAIL_TEXT),
            max_items=10,
            description="email.send (required): addresses, me/myself/self, or $VAR names.",
        ),
        "cc": Array(RefOr(_EMAIL_TEXT), max_items=10, description="email.send (optional)."),
        "subject": RefOr(PlainText(200, single_line=True), description="email.send (optional; empty if left out)."),
        "body": Array(
            RefOr(PlainText(4000)),
            max_items=MAX_PARTS,
            min_items=1,
            description="email.send (required): text parts and/or $VAR names, joined in order.",
        ),
        "in_reply_to": Ref(description="email.send (optional): the $EMAIL_n item being answered."),
        "channel_id": PlainText(
            80,
            pattern=r"(?:[0-9]{17,20}|#?[A-Za-z0-9][A-Za-z0-9 _\-.]{0,39})",
            single_line=True,
            description=(
                "discord.post: allowlisted channel snowflake or #name. Optional when exactly one "
                "channel is allowlisted (omit it then)."
            ),
        ),
        "content": Array(
            RefOr(PlainText(4000)),
            max_items=MAX_PARTS,
            min_items=1,
            description="discord.post (required): text parts and/or $VAR names, joined in order.",
        ),
        "question": PlainText(
            300, min_len=1, single_line=True, description="research.schedule (required): the question."
        ),
        "every_minutes": Int(1, 10080, description="research.schedule (required): minutes between runs, 60 or more."),
    },
    required=frozenset({"kind"}),
)

_KIND_FIELDS: Final[dict[str, tuple[frozenset[str], frozenset[str]]]] = {
    "email.send": (frozenset({"to", "body"}), frozenset({"cc", "subject", "in_reply_to"})),
    "discord.post": (frozenset({"content"}), frozenset({"channel_id"})),
    "research.schedule": (frozenset({"question", "every_minutes"}), frozenset()),
}


@dataclass(frozen=True, slots=True)
class Draft:
    kind: str
    payload: dict[str, Any]
    args: ArgTaint
    action: ProposedAction


def _text_of(value: str, store: VariableStore, used: list[Provenance]) -> tuple[str, bool]:
    """Resolve one literal-or-$VAR value. Returns (text, came_from_var)."""
    if VAR_NAME_RE.fullmatch(value) is None:
        return value, False
    var = store.lookup(value)
    if var is None:
        raise DraftError("UNDEFINED_VARIABLE")
    if not isinstance(var.value, TaintedStr):
        raise DraftError("ITEM_NOT_TEXT")  # an item ref can only be in_reply_to
    used.append(var.provenance)
    return var.value._reveal(), True


_SELF_ALIASES: Final = frozenset({"me", "myself", "self"})
_SNOWFLAKE: Final = re.compile(r"^[0-9]{17,20}$")


def resolve_channel_id(raw: str | None, channel_labels: Mapping[str, str]) -> str:
    """Map a snowflake or an allowlisted #name to the channel id. Labels are owner config (trusted).

    When ``raw`` is omitted/empty and exactly one channel is allowlisted, that channel is used
    (same idea as ``myself`` for email when there is a clear default).
    """
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        if len(channel_labels) == 1:
            return next(iter(channel_labels))
        raise DraftError("CHANNEL_NOT_ALLOWLISTED", "channel_id required")
    text = str(raw).strip()
    if _SNOWFLAKE.fullmatch(text):
        return text
    needle = text.casefold().lstrip("#").strip()
    if not needle:
        raise DraftError("CHANNEL_NOT_ALLOWLISTED", "empty channel")
    matches = [
        cid
        for cid, label in channel_labels.items()
        if isinstance(label, str) and label.casefold().lstrip("#").strip() == needle
    ]
    if len(matches) == 1:
        return matches[0]
    if not matches:
        raise DraftError("CHANNEL_NOT_ALLOWLISTED", "unknown channel name")
    raise DraftError("CHANNEL_NOT_ALLOWLISTED", "ambiguous channel name")


def draft_payload(
    args: Mapping[str, Any],
    store: VariableStore,
    channel_labels: Mapping[str, str],
    *,
    self_address: str | None = None,
) -> Draft:
    kind = args["kind"]
    required, optional = _KIND_FIELDS[kind]
    present = set(args) - {"kind", "summary"}  # all declared PROPOSE_ARGS fields: the schema ran first
    if not required <= present or not present <= required | optional:
        problems = [f"{kind} needs {name}" for name in sorted(required - present)]
        problems += [f"{name} is not for {kind}" for name in sorted(present - required - optional)]
        raise DraftError("INVALID_ARGS", "; ".join(problems)[:MAX_REFUSAL_DETAIL])
    used: list[Provenance] = []
    has_refs = False
    payload: dict[str, Any]
    action: ProposedAction
    if kind == "email.send":
        recipients: dict[str, list[Recipient]] = {"to": [], "cc": []}
        for name in ("to", "cc"):
            for entry in args.get(name, []):
                text, from_var = _text_of(entry, store, used)
                has_refs |= from_var
                # Only a $FROM_n (read_index's sender) holds a header value ("Dana <dana@example.org>"); every
                # other $VAR and literal text must be a bare address: nothing else is interpreted (review S2).
                address = mailbox_address(text) if entry.startswith("$FROM_") else text.strip()
                if isinstance(address, str) and address.casefold() in _SELF_ALIASES:
                    if self_address is None or not valid_email(self_address):
                        raise DraftError("INVALID_RECIPIENT", "no self address configured")
                    address = self_address
                if address is None or not valid_email(address):
                    raise DraftError("INVALID_RECIPIENT", "not one email address")
                recipients[name].append(Recipient(address, from_var))
        subject, from_var = _text_of(args.get("subject", ""), store, used)  # optional: "" is a valid subject
        has_refs |= from_var
        subject = " ".join(display_clean(subject).split())[:200]
        body_parts: list[str] = []
        for part in args["body"]:
            text, from_var = _text_of(part, store, used)
            has_refs |= from_var
            body_parts.append(text)
        body = display_clean("".join(body_parts))
        if len(body) > MAX_EMAIL_BODY:
            raise DraftError("PAYLOAD_TOO_LARGE")
        payload = {
            "kind": kind,
            "to": [r.address for r in recipients["to"]],
            "cc": [r.address for r in recipients["cc"]],
            "subject": subject,
            "body": body,
        }
        if "in_reply_to" in args:
            item = store.lookup(args["in_reply_to"])
            if item is None:
                raise DraftError("UNDEFINED_VARIABLE")
            if not isinstance(item.value, UntrustedContent):
                raise DraftError("NOT_AN_ITEM")
            has_refs = True
            used.append(item.provenance)
            payload["in_reply_to"] = item.value.source.resource_id
        action = ProposedAction(kind, tuple(recipients["to"] + recipients["cc"]))
    elif kind == "discord.post":
        channel_id = resolve_channel_id(args.get("channel_id"), channel_labels)
        parts: list[str] = []
        for part in args["content"]:
            text, from_var = _text_of(part, store, used)
            has_refs |= from_var
            parts.append(text)
        payload = {
            "kind": kind,
            "channel_id": channel_id,
            "channel_label": display_clean(channel_labels.get(channel_id, channel_id)),
            "content": display_clean("".join(parts)),
        }
        action = ProposedAction(kind, channel_id=channel_id)
    else:  # research.schedule: literal question only (research never sees private data, §2.13)
        payload = {"kind": kind, "question": display_clean(args["question"]), "every_minutes": args["every_minutes"]}
        action = ProposedAction(kind, every_minutes=args["every_minutes"])
    provenance = EMPTY_PROVENANCE.union(*used)
    return Draft(kind, payload, ArgTaint(has_refs=has_refs, provenance=provenance), action)


def default_summary(draft: Draft, args: Mapping[str, Any]) -> str:
    """The card line when the planner gives none, built only from checked payload fields (never a $VAR's text).

    Recipients are validated addresses and the channel label is owner config; the subject is used only when the
    planner wrote it literally, and a research question is always literal (§2.13).
    """
    payload = draft.payload
    if draft.kind == "email.send":
        to = list(payload["to"]) + list(payload["cc"])
        line = "Email to " + to[0] + (f" and {len(to) - 1} more" if len(to) > 1 else "")
        subject = args.get("subject", "")
        if subject and VAR_NAME_RE.fullmatch(subject) is None and payload["subject"]:
            line += ": " + payload["subject"]
        return clean_summary(line)
    if draft.kind == "discord.post":
        return clean_summary("Discord post to " + payload["channel_label"])
    minutes = payload["every_minutes"]
    return clean_summary(f"Research every {minutes} min: {payload['question']}")


def clean_summary(text: str) -> str:
    """The approval card's one-liner: the planner's own words, single line, no control characters."""
    kept = "".join(" " if ch in "\r\n\t" else ch for ch in text if ch in "\r\n\t" or unicodedata.category(ch)[0] != "C")
    return " ".join(kept.split())[:200] or "Proposed action"


@dataclass
class PendingAction:
    action_id: str
    kind: str
    summary: str
    payload_canonical: str
    payload_sha256: str
    provenance: Provenance
    warnings: tuple[ProposalWarning, ...]
    created_at_ms: int
    expires_at_ms: int
    origin_context: Context
    correlation_id: str
    state: ActionState = ActionState.PENDING
    history: list[tuple[ActionState, int]] = field(default_factory=list)

    def to_event(self) -> dict[str, Any]:
        """events.v1 ``action.pending`` (unredacted form)."""
        event: dict[str, Any] = {
            "action_id": self.action_id,
            "kind": self.kind,
            "summary": self.summary,
            "payload_canonical": self.payload_canonical,
            "payload_sha256": self.payload_sha256,
            "provenance": self.provenance.to_event(),
            "created_at": self.created_at_ms,
            "expires_at": self.expires_at_ms,
            "redacted": False,
        }
        if self.warnings:
            event["warnings"] = [w.value for w in self.warnings]
        return event


class PendingActionStore:
    MAX_PENDING: Final = 50

    def __init__(self) -> None:
        self._actions: dict[str, PendingAction] = {}

    def add(self, action: PendingAction) -> None:
        if action.action_id in self._actions:
            raise ValueError("duplicate action id")
        if len(self.pending()) >= self.MAX_PENDING:
            raise OverflowError("too many pending actions")
        self._actions[action.action_id] = action

    def has_capacity(self) -> bool:
        return len(self.pending()) < self.MAX_PENDING

    def get(self, action_id: str) -> PendingAction | None:
        return self._actions.get(action_id)

    def set_state(self, action: PendingAction, state: ActionState, at_ms: int) -> None:
        action.history.append((action.state, at_ms))
        action.state = state

    def pending(self) -> list[PendingAction]:
        return [a for a in self._actions.values() if a.state is ActionState.PENDING]

    def all(self) -> Sequence[PendingAction]:
        return list(self._actions.values())

    def due_to_expire(self, now_ms: int) -> list[PendingAction]:
        return [a for a in self.pending() if a.expires_at_ms <= now_ms]


class ProposalFailed(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class ActionProposer:
    def __init__(
        self,
        store: PendingActionStore,
        audit: AuditSink,
        events: EventSink,
        clock_ms: Callable[[], int],
        *,
        ttl_ms: int = DEFAULT_TTL_MS,
        new_id: Callable[[], str] = lambda: "act-" + secrets.token_hex(8),
    ) -> None:
        self._store = store
        self._audit = audit
        self._events = events
        self._clock = clock_ms
        self._ttl = ttl_ms
        self._new_id = new_id

    def has_pending(self) -> bool:
        """Whether any action is waiting in the HUD (the claim check in ``atlas.core.claims`` asks)."""
        return bool(self._store.pending())

    async def propose(
        self,
        draft: Draft,
        decision: Decision,
        summary: str,
        *,
        context: Context,
        correlation_id: str,
        ttl_ms: int | None = None,
    ) -> PendingAction:
        """``ttl_ms``: a longer or shorter life for this card than the default. Set by code, never by the planner."""
        if decision.verdict is not Verdict.PROPOSE:
            raise ProposalFailed("NOT_A_PROPOSAL")
        if not self._store.has_capacity():
            # Checked before auditing, so a full queue never leaves an action_proposed record with no action
            # behind it (review F8).
            raise ProposalFailed("PENDING_LIMIT")
        if validate_payload(draft.payload):
            raise ProposalFailed("INVALID_PAYLOAD")
        canonical = canonical_text(draft.payload)
        now = self._clock()
        action = PendingAction(
            action_id=self._new_id(),
            kind=draft.kind,
            summary=clean_summary(summary),
            payload_canonical=canonical,
            payload_sha256=payload_sha256(canonical),
            provenance=decision.provenance,
            warnings=decision.warnings,
            created_at_ms=now,
            expires_at_ms=now + (self._ttl if ttl_ms is None else ttl_ms),
            origin_context=context,
            correlation_id=correlation_id,
        )
        record = action_record(
            "action_proposed",
            context=context,
            action_id=action.action_id,
            action_kind=action.kind,
            payload_sha256=action.payload_sha256,
            tool="propose_action",
            correlation_id=correlation_id,
            tainted=decision.tainted,
            expires_at=action.expires_at_ms,
        )
        reply = await self._audit.append(record)  # AuditError propagates: no audit, no proposal
        if not reply.durable:
            raise ProposalFailed("AUDIT_NOT_DURABLE")
        self._store.add(action)
        await self._events.emit("action.pending", action.to_event())
        return action


class ListEventSink:
    """Collects emitted events (tests, CLI). ``validate`` may check each against events.v1."""

    def __init__(self, validate: Callable[[str, Mapping[str, Any]], None] | None = None) -> None:
        self.events: list[tuple[str, dict[str, Any]]] = []
        self._validate = validate

    async def emit(self, type_: str, payload: Mapping[str, Any]) -> None:
        if self._validate is not None:
            self._validate(type_, payload)
        self.events.append((type_, dict(payload)))

    def of_type(self, type_: str) -> list[dict[str, Any]]:
        return [p for t, p in self.events if t == type_]
