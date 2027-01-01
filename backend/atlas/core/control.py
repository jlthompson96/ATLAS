"""The atlas-core control socket (``/run/atlas/core.sock``, contracts/services.md section 2).

Newline-delimited JSON over a Unix socket. Peer identity comes from the kernel (``SO_PEERCRED`` on
Linux, ``LOCAL_PEERCRED`` on macOS), never from anything the peer sends. Each peer may use only the
operations listed for it in ``PEER_OPS``; atlas-ui is the only peer that gets the HUD operations.

Requests are ``{"id": <int>, "op": "<name>", ...}`` and are answered with
``{"id": <same>, "ok": <bool>, "code"?: "<UPPER_SNAKE>", ...}``. After a ``subscribe`` the server also pushes
``{"event": "<events.v1 type>", "payload": {...}}`` frames: the events.v1 *payloads* atlas-core emits (atlas-ui
adds the envelope, the per-connection ``seq`` and the privacy filter).

Operations for atlas-ui::

    subscribe        -> {"ok": true, "snapshot": {state, host, panels, actions, tasks, alerts, transcript}}
    text.input       {text, device_id, speak?}   speak: atlas-ui will speak the reply (speak-text), so the turn
                                           runs thinking -> speaking -> rest like a voice turn
    action.decide    {device_id, action_id, decision, payload_sha256, step_up_token}
    stepup.register  {device_id, token, expires_at, action_id?}   (the PIN was verified by atlas-ui)
    stepup.consume   {token}                                      (atlas-ui used it for something else, e.g. a
                                                                   portfolio import save: one PIN, one action)
    device.announce  {device_id, role}                            (a paired device connected)
    task.kill        {task_id}
    task.trail.get   {task_id}             a research task's trail (events.v1 1.12.0) -> {entries, truncated}
    memory.export    {format: "markdown"}  non-expired memories as markdown (events.v1 1.14.0). atlas-ui
                                           has already checked the device, privacy mode and the PIN.
    killswitch.all
    voice.start      {device_id}           a device began recording (tap-to-talk, ADR 0003) -> state listening
    voice.input      {device_id, text}     its transcript: runs the turn like text.input, source "voice"
    voice.cancel     {device_id}           recording dropped (cancelled, nothing heard, STT failed)
    voice.spoken     {}                    atlas-ui finished playing the spoken reply -> leave state speaking
    ping

    The Memory tab (events.v1 1.15.0). atlas-ui has checked the device, privacy mode, the rate limit and, for wipe,
    the PIN:

    memory.list      {}                    the Memory tab -> {rows, settings, truncated}
    memory.forget    {row}                 one row, by ``memory:row/<n>`` (UNKNOWN_MEMORY if there is none). ``row``,
                                           not ``id``: ``id`` is this socket's request number.
    memory.pin       {row, pinned}         a trusted row: pin (kept) or unpin (expires per the setting)
    memory.edit      {row, text}           a trusted row's text, replaced by the owner's
    memory.settings  {inject?, auto_extract?, extracted_retention_days?, episodes?, episode_retention_days?}
                                           -> {settings}
    memory.wipe      {}                    every row -> {count}. atlas-ui has checked the device and the PIN.

    Conversation history (proposal 2026-12-29). atlas-ui has checked the device, privacy mode, and for wipe the PIN:

    history.search   {query?}              recent or matching turns -> {turns, truncated}
    history.forget   {row}                 one turn, by ``history:turn/<n>`` (UNKNOWN_HISTORY if there is none)
    history.wipe     {}                    every turn -> {count}

    Skills (proposal 2026-12-29). atlas-ui has checked the device, privacy mode, and for approve/edit/delete the PIN:

    skill.list       {}                    pending, active and disabled skills -> {skills, pending_count, truncated}
    skill.approve    {row}                 a draft becomes active (UNKNOWN_SKILL if there is none)
    skill.edit       {row, ...}            replace fields the owner sent
    skill.reject     {row}                 delete a draft
    skill.disable    {row, disabled}       take an active skill offline, or put a disabled one back
    skill.delete     {row}                 delete any skill
    skill.restore    {row}                 an archived skill becomes active
    skill.duplicate.dismiss {row}          drop one duplicate suggestion

    Learning timeline (proposal 2026-12-29). atlas-ui has checked the device. Privacy mode omits text:

    learning.timeline {kind?}              memories and skills over time -> {events, truncated}

    Learning review (proposal 2026-12-29). atlas-ui has checked the device, privacy mode, and for approve the PIN:

    memory.review.list     {}              pending memory proposals -> {items, pending_count, truncated}
    memory.review.approve  {row, text?}    apply one proposal (UNKNOWN_PENDING if there is none)
    memory.review.reject   {row}           delete one pending proposal

    Jobs (proposal 2026-12-29). atlas-ui has checked the device, privacy mode, and for approve/edit/delete the PIN:

    job.list         {}                    pending, active, paused and done jobs -> {jobs, pending_count, truncated}
    job.approve      {row}                 a pending job becomes active (UNKNOWN_JOB if there is none)
    job.edit         {row, ...}            replace fields the owner sent
    job.pause        {row, paused}         pause or resume
    job.reject       {row}                 delete a pending job
    job.delete       {row}                 delete any job

    System health (proposal 2026-12-30). atlas-ui has checked the device, the rate limit, and for settings the PIN:

    health.get       {}                    the snapshot -> {overall, reduced, ...}
    health.settings  {alerts_enabled}      Discord break/recover alerts on or off

A voice turn runs listening -> thinking -> speaking -> idle. Core never sees audio: atlas-ui records, has
atlas-voice transcribe, and speaks every assistant ``transcript.final`` with ``source: "voice"`` to the device that
asked. ``voice.start`` during ``speaking`` is barge-in. If ``voice.spoken`` never comes, core leaves ``speaking`` on
its own after an estimate of the speech's length.

Operations for atlas-panels::

    panel.publish    {payload}   a ``panel.update`` payload for a panel in ``PEER_PANELS`` (weather)

Operations for atlas-market::

    panel.publish    {payload}   the same, for ``markets`` (personal) and ``portfolio`` (secret: atlas-ui redacts it
                                 per device in privacy mode; the passphrase never comes this way, see market.sock)
    portfolio.figures {figures}  per-holding figures for the ``get_portfolio`` tool, or null when locked. Kept in
                                 atlas-core's memory only, never sent to the HUD (``atlas.core.portfolio_figures``)
    alert.publish    {payload}   events.v1 ``Alert``, code ``PORTFOLIO_LOCKED`` only (services.md 1.16.0): the portfolio
                                 is locked in the 30 minutes before a trading day's close (``market.lock_alert``).

Operations for atlas-google (read grant only; PLAN §2.10, §2.15)::

    panel.publish    {payload}   ``email`` and ``calendar`` (both secret: atlas-ui redacts them per device)
    items.publish    {items}     up to 60 mail or calendar items for the index behind ``read_index``: each becomes
                                 ``UntrustedContent`` (``check_item``), so the model sees metadata as tainted
                                 references and the text only through the quarantined reader. Memory only.

    alert.publish    {payload}   events.v1 ``Alert``, code ``GOOGLE_REAUTH_DUE`` only (``PEER_ALERT_CODES``; services.md 1.8.0):
                                 the weekly reconnect reminder.

Operations for atlas-discord (reader bot only; PLAN §2.11)::

    panel.publish    {payload}   ``discord`` (secret: atlas-ui redacts it per device)
    items.publish    {items}     up to 60 Discord messages for the same index (``kind: "discord"``). Channel
                                 allowlist is enforced by the reader before publish (threat T2).

``decide`` is forwarded to ``ApprovalService``, which enforces the approval rules itself (device policy,
step-up token, hash, expiry, replay), so a confused or compromised atlas-ui cannot widen what a kiosk or
an unverified request can do beyond what step-up tokens it registered.

The model of "what is on screen" (``CoreModel``) is kept here so a (re)subscribing atlas-ui gets a full
snapshot, and so atlas-ui can restart without losing pending actions.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import logging
import os
import re
import socket
import stat
import tempfile
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Final, Literal, Protocol

from atlas.audit.peercred import KernelPeerCredentials, PasswdDirectory, PeerCredentialError, SockLike
from atlas.core.approvals import ApprovalService, DeviceDirectory, ExecutorLink, StepUpRegistry
from atlas.core.conversation import MAX_CONVERSATION_TURNS, is_conversation
from atlas.core.discord_channel import (
    CHECK_HUD,
    PENDING_FILE,
    PRIVACY_NOTICE,
    REFUSED,
    SEEN_FILE,
    PendingDm,
    PendingDms,
    RateGate,
    SeenMessages,
    accept_inbound,
    load_owner_channel,
    planner_framing,
    privileged_request,
    reply_is_sensitive,
    topic_is_sensitive,
)
from atlas.core.health.monitor import HealthMonitor
from atlas.core.health_figures import HealthFiguresRefused
from atlas.core.hoststatus import llm_ready
from atlas.core.inbox_route import (
    SHOWN,
    MailRow,
    list_call,
    list_reply,
    match_follow_up,
    match_inbox,
    summary_call,
    summary_reply,
)
from atlas.core.orchestrator import Orchestrator, Outcome, Phase
from atlas.core.pending import Draft, PendingActionStore, ProposalFailed
from atlas.core.pin import pin_for_turn
from atlas.core.portfolio_answer import alert_notice, portfolio_answer
from atlas.core.portfolio_figures import FiguresRefused
from atlas.core.prompt import PromptPart, TrustedText, gen, job_parse_messages, t
from atlas.core.reader import ReaderTask
from atlas.core.reply_units import LastUnits
from atlas.core.taint import EMPTY_PROVENANCE, Source, SourceKind, TaintedStr, UntrustedContent, VariableStore, VarRef
from atlas.core.tools import ResearchQueue
from atlas.core.weather_route import match_weather_question, weather_call, weather_reply
from atlas.core.writing_route import acknowledgement, match_writing_request
from atlas.jobs.news import NewsPoster
from atlas.jobs.parse import (
    JobDraft,
    asks_for_a_job,
    asks_for_an_impossible_job,
    asks_for_another_repeat,
    asks_for_news_job,
    looks_like_job,
    parse_job,
    parse_model_json,
)
from atlas.jobs.runner import JobRunner
from atlas.jobs.schedule import describe_repeat
from atlas.jobs.store import JobStore, job_payload
from atlas.llm.interface import LLMBackend
from atlas.memory.commands import apply_memory_command, match_memory
from atlas.memory.curator import CHECK_EVERY_S as CURATOR_EVERY_S
from atlas.memory.curator import run_curator
from atlas.memory.episodes import CHECK_EVERY_S, EpisodeBuffer, write_episode
from atlas.memory.export import FILENAME, FORMAT, render_markdown
from atlas.memory.extract import learn_from_utterance
from atlas.memory.history import turn_payload
from atlas.memory.learning import event_payload
from atlas.memory.pending import pending_payload
from atlas.memory.review import ReviewGate, run_review
from atlas.memory.settings import MemorySettings, save_settings
from atlas.memory.skill_draft import TurnTrace, draft_skill, match_remember_how
from atlas.memory.skill_match import match_skill
from atlas.memory.skills import skill_payload
from atlas.memory.store import MAX_EDIT_CHARS, row_payload
from atlas.policy.engine import ArgTaint, PolicyInput, ProposedAction, Verdict, decide
from atlas.policy.payloads import DISCORD_ID_RE, display_clean, mailbox_address
from atlas.policy.types import Context, DecisionChannel, ToolTag
from atlas.power.interface import (
    PowerController,
    SleepAccepted,
    SleepReason,
    WakeAttempt,
    WakeReason,
    WakeRefusal,
    WakeRefused,
)
from atlas.research.citations import Claim
from atlas.research.citations import Source as ResearchSource
from atlas.research.runner import checked_narrative
from atlas.research.schedule_store import MAX_EVERY, MAX_QUESTION, MIN_EVERY
from atlas.research.store import ResearchResult
from atlas.research.summarize import SUMMARIZE_DEADLINE_S, summarize_findings
from atlas.research.trail import TrailError

log = logging.getLogger("atlas.core.control")

# llm_unreachable codes that end when the model server answers again (power/flow.py ``_fail``; LLM_AUTH_FAILED leaves
# CORE_UNREACHABLE). atlas-ui's own CORE_UNREACHABLE (atlas-core away) never reaches this hub.
LINK_RECOVERABLE: Final = frozenset({"LINK_DOWN", "WAKE_FAILED", "SIGNED_OUT", "CORE_UNREACHABLE"})
Json = dict[str, Any]

MAX_LINE: Final = 4 * 1024 * 1024
SUBSCRIBER_QUEUE: Final = 2000
EXPIRY_SWEEP_S: Final = 5.0
MAX_TEXT: Final = 2000
MAIL_FRESH_MS: Final = 10 * 60 * 1000  # atlas-google checks every two minutes
MAX_CHAT_TURNS: Final = MAX_CONVERSATION_TURNS  # the planner takes its last 6; kept in RAM; the planner sees these parts, never the revealed reply text
SPEAKING_MIN_S: Final = 5.0
SPEAKING_MAX_S: Final = 300.0
# Speech reads about 15 characters a second, and Kokoro on the Pi makes the whole utterance before the first sample
# (175 characters: 8.6 s, then 11.6 s of audio; 2026-12-11). This is only the fallback when voice.spoken never comes.
CHARS_PER_S: Final = 6.0
ID_RE_MAX: Final = 64

#: Which Unix users may connect, and the operations each may call (contracts/services.md section 2).
UI_OPS: Final = frozenset(
    {
        "ping",
        "subscribe",
        "text.input",
        "action.decide",
        "stepup.register",
        "stepup.consume",
        "device.announce",
        "task.kill",
        "task.trail.get",
        "memory.export",
        "memory.list",
        "memory.forget",
        "memory.pin",
        "memory.edit",
        "memory.settings",
        "memory.wipe",
        "history.search",
        "history.forget",
        "history.wipe",
        "skill.list",
        "skill.approve",
        "skill.edit",
        "skill.reject",
        "skill.disable",
        "skill.delete",
        "skill.restore",
        "skill.duplicate.dismiss",
        "learning.timeline",
        "memory.review.list",
        "memory.review.approve",
        "memory.review.reject",
        "job.list",
        "job.approve",
        "job.edit",
        "job.pause",
        "job.reject",
        "job.delete",
        "health.get",
        "health.settings",
        "privacy.announce",
        "killswitch.all",
        "voice.start",
        "voice.input",
        "voice.cancel",
        "voice.spoken",
    }
)
RESEARCH_OPS: Final = frozenset(
    {
        "ping",
        "panel.publish",
        "alert.publish",
        "research.subscribe",
        "research.progress",
        "research.complete",
        "research.trail",
        "research.summarize",
        "research.schedule_ack",
        "research.power_state",
        "research.wake",
        "research.wake_complete",
        "research.sleep",
    }
)
PEER_OPS: Final[dict[str, frozenset[str]]] = {
    "atlas-ui": UI_OPS,
    "atlas-voice": frozenset({"ping"}),
    "atlas-google": frozenset({"ping", "panel.publish", "items.publish", "alert.publish"}),
    "atlas-discord": frozenset({"ping", "panel.publish", "items.publish", "discord.inbound"}),
    "atlas-panels": frozenset({"ping", "panel.publish"}),
    "atlas-mcp": frozenset({"ping"}),
    "atlas-health": frozenset({"ping", "health.figures", "alert.publish"}),
    "atlas-market": frozenset({"ping", "panel.publish", "portfolio.figures", "alert.publish"}),
    "atlas-research": RESEARCH_OPS,
    "atlas-fallback": frozenset({"ping"}),
}

#: ``panel.publish``: the panels each peer may feed, and the sensitivity events.v1 fixes for each. Never redacted:
#: atlas-ui applies each panel's redacted form per device (privacy mode).
PEER_PANELS: Final[dict[str, frozenset[str]]] = {
    "atlas-panels": frozenset({"weather"}),
    "atlas-market": frozenset({"markets", "portfolio"}),
    "atlas-google": frozenset({"email", "calendar"}),
    "atlas-discord": frozenset({"discord"}),
    "atlas-research": frozenset({"digest"}),
}
#: ``items.publish``: the item kinds each peer may deliver. Without this, any peer with the op could deliver another
#: service's kind and replace that service's items by resource ID (Discord review S1).
PEER_ITEM_KINDS: Final[dict[str, frozenset[str]]] = {
    "atlas-google": frozenset({"email", "calendar"}),
    "atlas-discord": frozenset({"discord"}),
}
#: ``alert.publish``: the alert codes each peer may raise (services.md 1.8.0 / 1.9.0 / 1.16.0).
PEER_ALERT_CODES: Final[dict[str, frozenset[str]]] = {
    "atlas-google": frozenset({"GOOGLE_REAUTH_DUE"}),
    "atlas-health": frozenset({"HEALTH_REAUTH_DUE"}),
    "atlas-market": frozenset({"PORTFOLIO_LOCKED"}),
    "atlas-research": frozenset({"WAKE_FAILED"}),
}
_ALERT_ID: Final = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}$")
PANEL_SENSITIVITY: Final[dict[str, str]] = {
    "weather": "public",
    "markets": "personal",
    "portfolio": "secret",
    "email": "secret",
    "calendar": "secret",
    "discord": "secret",
    "digest": "personal",
}
PANEL_KEYS: Final = frozenset({"panel_id", "sensitivity", "redacted", "updated_at", "stale_since", "data"})
PANEL_REQUIRED: Final = frozenset({"panel_id", "sensitivity", "redacted", "updated_at", "data"})
MAX_PANEL_BYTES: Final = 128 * 1024  # a worst-case portfolio panel is ~70 KB (tests/test_portfolio_alert_rules.py, N4)

_DROP_ON: Final = frozenset({"denied", "expired", "executed", "failed", "withdrawn"})


# --- peer identity -----------------------------------------------------------------------------------


class PeerAuthenticator(Protocol):
    def identify(self, sock: SockLike) -> str:
        """The service name of the connecting process, or raise ``PeerCredentialError``."""
        ...


class KernelPeers:
    """Production: kernel-reported uid -> Unix user name -> must be one of the ``PEER_OPS`` services."""

    def __init__(self, allowed: frozenset[str] = frozenset(PEER_OPS)) -> None:
        self._creds = KernelPeerCredentials()
        self._users = PasswdDirectory()
        self._allowed = allowed

    def identify(self, sock: SockLike) -> str:
        uid = self._creds.peer_uid(sock)
        name = self._users.user_name(uid)
        if name is None or name not in self._allowed:
            raise PeerCredentialError("peer is not an ATLAS service user")
        return name


class SameUserPeers:
    """DEVELOPMENT FALLBACK (no ``atlas-ui`` Unix user exists on a Mac).

    Accepts a peer only if the kernel says it runs as the same uid as this process, and attributes it to a
    fixed service name. The socket is 0600, so this is no weaker than the dev machine's own user
    separation, but it cannot tell atlas-ui from any other process of the same user. Never used on the Pi.
    """

    def __init__(self, name: str = "atlas-ui") -> None:
        self._creds = KernelPeerCredentials()
        self._name = name

    def identify(self, sock: SockLike) -> str:
        if self._creds.peer_uid(sock) != os.getuid():
            raise PeerCredentialError("peer uid differs from the core's (dev fallback)")
        return self._name


# --- what is on screen -------------------------------------------------------------------------------


@dataclass
class CoreModel:
    """Core's view of the live data a HUD snapshot needs (full, unredacted payloads)."""

    state: Json = field(default_factory=lambda: {"state": "idle"})
    host: Json = field(default_factory=dict)
    panels: dict[str, Json] = field(default_factory=dict)
    actions: dict[str, Json] = field(default_factory=dict)
    tasks: dict[str, Json] = field(default_factory=dict)
    alerts: list[Json] = field(default_factory=list)
    transcript: list[Json] = field(default_factory=list)

    def apply(self, type_: str, p: Json) -> None:
        if type_ == "state.changed":
            self.state = p
        elif type_ == "host.status":
            self.host = p
        elif type_ == "panel.update":
            self.panels[p["panel_id"]] = p
        elif type_ == "action.pending":
            self.actions[p["action_id"]] = p
        elif type_ == "action.resolved" and p["outcome"] in _DROP_ON:
            self.actions.pop(p["action_id"], None)
        elif type_ == "task.progress":
            self.tasks[p["task_id"]] = p
        elif type_ == "alert":
            self.alerts = [*self.alerts, p][-20:]
        elif type_ == "transcript.final":
            self.transcript = [*self.transcript, p][-50:]

    def snapshot(self) -> Json:
        return {
            "state": self.state,
            "host": self.host,
            "panels": list(self.panels.values())[:8],
            "actions": list(self.actions.values())[:50],
            "tasks": list(self.tasks.values())[-50:],
            "alerts": self.alerts,
            "transcript": self.transcript,
        }


Subscriber = Callable[[str, Json], None]


class EventHub:
    """The ``EventSink`` handed to ``build_runtime``: updates the model, then fans out to subscribers."""

    def __init__(self, validate: Callable[[str, Mapping[str, Any]], None] | None = None) -> None:
        self.model = CoreModel()
        self._subscribers: set[Subscriber] = set()
        self._validate = validate

    async def emit(self, type_: str, payload: Mapping[str, Any]) -> None:
        body = json.loads(json.dumps(payload))  # a private copy: subscribers and the model never alias core data
        if self._validate is not None:
            self._validate(type_, body)
        self.model.apply(type_, body)
        for deliver in list(self._subscribers):
            deliver(type_, body)

    def subscribe(self, deliver: Subscriber) -> Json:
        """Register and return the snapshot atomically (no ``await`` between the two)."""
        self._subscribers.add(deliver)
        return self.model.snapshot()

    def unsubscribe(self, deliver: Subscriber) -> None:
        self._subscribers.discard(deliver)


# --- text requests -----------------------------------------------------------------------------------


def _units(req: Json) -> str:
    """``units`` from a ``text.input`` / ``voice.input`` body (events.v1 1.17.0). Anything but ``imperial`` is metric."""
    return "imperial" if req.get("units") == "imperial" else "metric"


def _same_request(text: str) -> str:
    """A saved request and a new one are the same question if they differ only in case, spacing or end punctuation."""
    return " ".join(text.casefold().split()).rstrip("?!.,;: ")


def _unanswered(saved: tuple[str, ...], current: str) -> tuple[str, ...]:
    """Saved requests still worth answering before ``current``: each once, and none that ``current`` repeats.

    Asking again while the desktop wakes is the usual way a request gets saved twice. Answering both made the model
    reply from the first answer in its history, without the tool, so the second reply was invented (2026-12-11).
    """
    seen = {_same_request(current)}
    out: list[str] = []
    for text in saved:
        key = _same_request(text)
        if key not in seen:
            seen.add(key)
            out.append(text)
    return tuple(out)


@dataclass(frozen=True)
class Readiness:
    """``line``: why the model can't answer now (the request was queued), else ``None``.

    ``saved``: earlier requests that were queued while the model was unreachable, to deliver now.
    """

    line: str | None
    saved: tuple[str, ...] = ()


class TextHooks(Protocol):
    """Runs around a typed request when a real LLM link is configured (``atlas.core.link.LinkTextHooks``)."""

    async def local_answer(self, text: str) -> str | None:
        """An answer that needs no model (time, date, desktop wake/sleep/status), else ``None``."""
        ...

    async def ensure_ready(self, text: str) -> Readiness:
        """Wake the host and load the model if needed."""
        ...


_CONTROL_STRIP = {c: None for c in [*range(0, 32), 127] if c not in (9, 10)}


MAX_SHOWN_VALUE: Final = 200
MAX_SHOWN_SUMMARY: Final = 400  # the reader schema's cap for a summary


@dataclass(frozen=True)
class Reply:
    text: str
    provenance: Json | None  # events.v1 Provenance when any part came from untrusted content


def shorten(text: str, limit: int) -> str:
    """At most ``limit`` characters: whole if it fits, else up to the last sentence, else the last word and "…"."""
    if len(text) <= limit:
        return text
    head = text[:limit]
    stop = max(head.rfind(mark) for mark in (". ", "! ", "? "))
    if stop >= limit // 2:
        return head[: stop + 1]
    space = head.rfind(" ")
    return (head[:space] if space >= limit // 2 else head).rstrip(" ,;:") + "…"


def shown_sender(raw: str) -> str:
    """``Dana Reed <dana@example.org>`` is shown as ``Dana Reed``. A name that itself looks like an address could
    pass for one, so then everything is shown."""
    if mailbox_address(raw) is None or "<" not in raw:
        return raw
    name = raw[: raw.rindex("<")].strip().strip('"').strip()
    return name if name and "@" not in name else raw


def reply_text(parts: tuple[PromptPart, ...], store: VariableStore) -> Reply:
    """The user-visible reply (PLAN §2.9 rule 1: tainted variables are *shown to the user* by reference and never
    re-enter the planner prompt).

    * A short untrusted value (a subject, a sender, a reader's summary) is shown in quotes, whitespace collapsed,
      at most 200 characters (a summary: 400, the reader's own limit), cut at a sentence or a word. An email sender
      is shown by display name, without the address. A whole item (an email, an event) is only its label, e.g.
      ``[email item]``.
    * The planner is shown ``$NAME [tainted label, size, from kind id]`` and often copies that whole phrase, or
      wraps it in brackets. The copied description is dropped, and one pair of brackets wrapped around the
      reference is dropped with it.
    * Then the reply carries ``provenance`` (tainted, with its sources), so the HUD renders it as plain text with
      the "untrusted source" flag, never as Markdown (contracts/README.md, "Untrusted text").
    * This revealed text goes to the transcript (the HUD and speech) only. The next turn is shown the parts
      (references, not these quotes), so a follow-up can say "it" without the content re-entering the prompt.
    """
    out: list[str] = []
    sources: set[Source] = set()
    i = 0
    while i < len(parts):
        part = parts[i]
        if isinstance(part, TrustedText):
            out.append(part.text)
            i += 1
            continue
        var = store.get(part)
        sources.update(var.provenance.tainted_sources())
        if not isinstance(var.value, TaintedStr):  # a whole item: its label only
            out.append(f"[{var.label}]")
        else:
            shown = " ".join(var.value._reveal().split())  # display to the user only (pinned: test_core_taint)
            if var.label == "sender":
                shown = shown_sender(shown)
            limit = MAX_SHOWN_SUMMARY if var.label == "reader summary" else MAX_SHOWN_VALUE
            out.append(f"\u201c{shorten(shown, limit)}\u201d")
        i += 1
        if i >= len(parts):
            continue
        nxt = parts[i]
        if not isinstance(nxt, TrustedText):
            continue
        rest = nxt.text
        # describe() is "$NAME" plus this tail. The model copies the tail; it is not part of the answer.
        tail = store.describe(part)[len(part.name) :]
        changed = False
        if rest.startswith(tail):
            rest = rest[len(tail) :]
            changed = True
        if len(out) >= 2 and out[-2].endswith("[") and rest.startswith("]"):
            out[-2] = out[-2][:-1]
            rest = rest[1:]
            changed = True
        if changed:
            if rest:
                out.append(rest)
            i += 1
    provenance = None
    if sources:
        refs = [{"kind": s.kind.value, "ref": s.resource_id} for s in sorted(sources)[:20]]
        provenance = {"tainted": True, "sources": refs}
    return Reply("".join(out).translate(_CONTROL_STRIP), provenance)


FAILURE_TEXT: Final = {
    Phase.FAILED: "I couldn't complete that, sir.",
    Phase.BUDGET_EXHAUSTED: "That took more steps than I'm allowed, sir, so I stopped.",
}


def _chunks(text: str, size: int = 80) -> list[str]:
    return [text[i : i + size] for i in range(0, len(text), size)]


class ControlServer:
    def __init__(
        self,
        *,
        hub: EventHub,
        orchestrator: Orchestrator,
        store: VariableStore,
        pending: PendingActionStore,
        approvals: ApprovalService,
        stepups: StepUpRegistry,
        devices: DeviceDirectory,
        executor: ExecutorLink,
        peers: PeerAuthenticator,
        clock_ms: Callable[[], int],
        text_hooks: TextHooks | None = None,
        research: ResearchQueue | None = None,
        remote_research: bool = False,
        llm: LLMBackend | None = None,
        power: PowerController | None = None,
        power_available: bool = False,
        state_dir: Path | None = None,
        auto_extract: bool = True,
        memory_settings: MemorySettings | None = None,
        memory_settings_dir: Path | None = None,
        jobs: JobStore | None = None,
    ) -> None:
        self._hub = hub
        self._text_hooks = text_hooks
        self._orchestrator = orchestrator
        self._store = store
        self._pending = pending
        self._approvals = approvals
        self._stepups = stepups
        self._devices = devices
        self._executor = executor
        self._peers = peers
        self._clock = clock_ms
        self._research = research
        self._llm = llm
        self._power = power
        self._power_available = power_available
        self._schedules_path = state_dir / "pending-research-schedules.json" if state_dir is not None else None
        self._pending_schedules: dict[str, Json] = self._load_pending_schedules()
        self._research_deliver: Subscriber | None = None
        self._wake_attempts: dict[str, WakeAttempt] = {}
        self._server: asyncio.Server | None = None
        self._busy = False
        self._utterance = 0
        self._announced_alerts: set[str] = set()  # portfolio alert ids already mentioned (RAM only)
        # memory-settings.json (events.v1 1.15.0). Without a directory (Mac dev, RAM-only) changes last as long
        # as the process. ``auto_extract`` is the older single switch, kept for callers that pass only that.
        self._memory_settings = memory_settings or MemorySettings(auto_extract=auto_extract)
        self._memory_settings_dir = memory_settings_dir
        self._episodes = EpisodeBuffer()  # what the user said since the last episode note (RAM only)
        self._episode_task: asyncio.Task[None] | None = None
        self._review = ReviewGate()  # quiet-stretch learning review (RAM only)
        self._review_task: asyncio.Task[None] | None = None
        self._curator_task: asyncio.Task[None] | None = None
        self._curator_day: str | None = None
        self._last_units = LastUnits(memory_settings_dir)  # for turns without a HUD: Discord DMs, jobs
        self._discord_owner = load_owner_channel(memory_settings_dir)
        self._discord_rate = RateGate(clock_ms)
        seen_dir = state_dir if state_dir is not None else memory_settings_dir
        self._discord_seen = SeenMessages(None if seen_dir is None else seen_dir / SEEN_FILE, clock_ms)
        self._discord_pending = PendingDms(None if seen_dir is None else seen_dir / PENDING_FILE)
        self._discord_inflight: set[str] = set()
        self._discord_attempts: dict[str, int] = {}
        self._discord_stopping = False
        self._discord_resume_task: asyncio.Task[None] | None = None
        self._discord_privacy = True  # fail closed until a HUD announces
        self._discord_privacy_by_device: dict[str, bool] = {}
        self._discord_privacy_seen = False
        self.owner_dm_send: Callable[[str], Awaitable[None]] | None = None
        self._sync_owner_allowlist()
        if jobs is not None:
            self._jobs = jobs
        elif state_dir is not None:
            self._jobs = JobStore(state_dir / "jobs.sqlite3", clock_ms)
        else:
            self._jobs = JobStore(":memory:", clock_ms)
        self._job_stop = asyncio.Event()
        self._job_task: asyncio.Task[None] | None = None
        persist_health = memory_settings_dir is not None
        health_dir = memory_settings_dir if persist_health else None
        self._health = HealthMonitor(
            clock_ms=clock_ms,
            host=lambda: self._hub.model.host,
            jobs=self._jobs,
            state_dir=health_dir,
            discord_configured=lambda: self._discord_owner is not None,
            send_dm=self._health_dm,
            persist=persist_health,
        )
        self._health_stop = asyncio.Event()
        self._health_task: asyncio.Task[None] | None = None
        deps = orchestrator.deps
        self._news = (
            None
            if deps.mcp is None
            else NewsPoster(
                deps.mcp,
                deps.proposer,
                allowlists=lambda: orchestrator.deps.allowlists,
                channel_labels=deps.channel_labels,
            )
        )
        self._job_runner = JobRunner(
            self._jobs,
            orchestrator=orchestrator,
            variable_store=store,
            skills=orchestrator.deps.skills,
            emit=hub.emit,
            reply_text=lambda parts: reply_text(parts, store).text,
            power=power,
            busy=lambda: self._busy or self._listening is not None,
            hold=self._hold_job,
            units=lambda: self._last_units.value,
            news=self._news,
        )
        self._orchestrator.inject_memory = self._memory_settings.inject
        self._mail_left: tuple[MailRow, ...] = ()  # unread mail the last reply offered to summarise (RAM only)
        self._chat: list[tuple[str, tuple[PromptPart, ...]]] = []  # recent turns, parts only (not revealed text)
        self._turn_privacy = False  # the turn now running: privacy mode skips history
        self._last_trace: TurnTrace | None = None  # last planner turn, for skill drafts (RAM only)
        self._drafted_trace: TurnTrace | None = None  # the trace a draft was already stored for
        self._draft_lock = asyncio.Lock()
        self._draft_task: asyncio.Task[None] | None = None
        self._listening: str | None = None  # device recording right now (voice.start .. voice.input/cancel)
        self._voice_rest: Json | None = None  # the resting state a voice turn returns to
        self._speaking: asyncio.Task[None] | None = None  # leaves `speaking` if voice.spoken never comes
        self._background: set[asyncio.Task[None]] = set()
        self._writers: set[asyncio.StreamWriter] = set()
        self._sweeper: asyncio.Task[None] | None = None
        if remote_research and self._research is not None and getattr(self._research, "_gateway", None) is None:
            self._research.set_dispatcher(self)

    # --- remote research dispatcher (contracts/services.md 1.9.0) ---

    @property
    def connected(self) -> bool:
        return self._research_deliver is not None

    def dispatch_enqueue(self, task_id: str, question: str, *, unattended: bool) -> bool:
        if self._research_deliver is None:
            return False
        self._research_deliver(
            "research.enqueue",
            {"task_id": task_id, "question": question, "unattended": unattended},
        )
        return True

    def dispatch_kill(self, task_id: str) -> bool:
        if self._research_deliver is None:
            return False
        self._research_deliver("research.kill", {"task_id": task_id})
        return True

    def dispatch_kill_all(self) -> bool:
        if self._research_deliver is None:
            return False
        self._research_deliver("research.kill_all", {})
        return True

    def _load_pending_schedules(self) -> dict[str, Json]:
        if self._schedules_path is None or not self._schedules_path.is_file():
            return {}
        try:
            raw = json.loads(self._schedules_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        if not isinstance(raw, dict):
            return {}
        out: dict[str, Json] = {}
        for k, v in raw.items():
            if isinstance(k, str) and isinstance(v, dict):
                out[k] = dict(v)
        return out

    def _save_pending_schedules(self) -> None:
        if self._schedules_path is None:
            return
        self._schedules_path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(prefix=".pending-schedules.", dir=str(self._schedules_path.parent))
        tmp = Path(tmp_name)
        try:
            os.fchmod(fd, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(self._pending_schedules, fh, separators=(",", ":"))
                fh.write("\n")
                fh.flush()
                os.fsync(fh.fileno())
            tmp.replace(self._schedules_path)
        except OSError:
            with contextlib.suppress(OSError):
                tmp.unlink()

    def queue_schedule_sync(self, payload_canonical: str, action_id: str) -> None:
        """Queue an approved ``research.schedule`` payload for ``atlas-research`` and push it if connected."""
        doc = json.loads(payload_canonical)
        if not isinstance(doc, dict) or doc.get("kind") != "research.schedule":
            raise ValueError("not a research.schedule payload")
        question = display_clean(str(doc.get("question", "")))
        every = doc.get("every_minutes")
        if not question or len(question) > MAX_QUESTION:
            raise ValueError("invalid question")
        if not isinstance(every, int) or isinstance(every, bool) or not MIN_EVERY <= every <= MAX_EVERY:
            raise ValueError("invalid every_minutes")
        schedule_id = f"sched-{action_id}"
        entry: Json = {
            "schedule_id": schedule_id,
            "payload_canonical": payload_canonical,
            "action_id": action_id,
            "now_ms": self._clock(),
        }
        self._pending_schedules[schedule_id] = entry
        if len(self._pending_schedules) > 100:
            oldest = next(iter(self._pending_schedules))
            self._pending_schedules.pop(oldest, None)
        self._save_pending_schedules()
        if self._research_deliver is not None:
            self._research_deliver("research.schedule_sync", dict(entry))

    # --- lifecycle ---

    async def start(self, path: Path | None = None, *, sock: socket.socket | None = None) -> None:
        """Listen on ``path`` (created 0660), or on ``sock``: the socket systemd created from atlas-core.socket,
        which already carries the contract's owner, group and mode."""
        if (path is None) == (sock is None):
            raise ValueError("give exactly one of path and sock")
        if sock is not None:
            # systemd owns that socket file: never unlink it on close (Python 3.13 would try to).
            self._server = await asyncio.start_unix_server(
                self._client, sock=sock, limit=MAX_LINE, cleanup_socket=False
            )
        elif path is not None:
            _remove_stale_socket(path)
            old = os.umask(0o117)  # the socket is created 0660: group access is the contract's access control
            try:
                self._server = await asyncio.start_unix_server(self._client, path=str(path), limit=MAX_LINE)
            finally:
                os.umask(old)
        self._sweeper = asyncio.ensure_future(self._sweep_expired())
        self._episode_task = asyncio.ensure_future(self._episode_loop())
        self._review_task = asyncio.ensure_future(self._review_loop())
        self._curator_task = asyncio.ensure_future(self._curator_loop())
        self._job_stop = asyncio.Event()
        self._job_task = asyncio.ensure_future(self._job_runner.run(self._job_stop))
        self._health_stop = asyncio.Event()
        self._health_task = asyncio.ensure_future(self._health.run(self._health_stop))
        log.info("control socket listening on %s", path if path is not None else "the socket from systemd")

    async def stop(self) -> None:
        if self._sweeper is not None:
            self._sweeper.cancel()
        if self._episode_task is not None:
            self._episode_task.cancel()
            await asyncio.gather(self._episode_task, return_exceptions=True)
        if self._review_task is not None:
            self._review_task.cancel()
            await asyncio.gather(self._review_task, return_exceptions=True)
        if self._curator_task is not None:
            self._curator_task.cancel()
            await asyncio.gather(self._curator_task, return_exceptions=True)
        self._job_stop.set()
        if self._job_task is not None:
            self._job_task.cancel()
            await asyncio.gather(self._job_task, return_exceptions=True)
        self._health_stop.set()
        if self._health_task is not None:
            self._health_task.cancel()
            await asyncio.gather(self._health_task, return_exceptions=True)
        if self._server is not None:
            self._server.close()
            for writer in list(self._writers):  # wait_closed() waits for open connections: drop them first
                writer.close()
            with contextlib.suppress(Exception):
                await self._server.wait_closed()
            self._server = None
        self._stop_speaking_timer()
        self._discord_stopping = True
        if self._discord_resume_task is not None:
            self._discord_resume_task.cancel()
            await asyncio.gather(self._discord_resume_task, return_exceptions=True)
            self._discord_resume_task = None
        discord_tasks = [task for task in self._background if task.get_name().startswith("discord-turn-")]
        if discord_tasks:
            _done, pending = await asyncio.wait(discord_tasks, timeout=2)
            for task in pending:
                task.cancel()
            if pending:
                await asyncio.gather(*pending, return_exceptions=True)
        for task in list(self._background):
            task.cancel()
        await asyncio.gather(*self._background, *([self._sweeper] if self._sweeper else []), return_exceptions=True)

    async def _sweep_expired(self) -> None:
        while True:
            await asyncio.sleep(EXPIRY_SWEEP_S)
            try:
                await self._approvals.expire_due()
            except Exception as exc:  # the sweeper must outlive one bad pass
                log.error("expiry sweep failed: %s", type(exc).__name__)

    async def _episode_loop(self) -> None:
        while True:
            await asyncio.sleep(CHECK_EVERY_S)
            try:
                await self.maybe_write_episode()
            except Exception as exc:  # the loop must outlive one bad pass; never the text
                log.error("memory: episode check failed: %s", type(exc).__name__)

    def _hold_job(self, held: bool) -> None:
        self._busy = held

    def _llm_up(self) -> bool:
        """The desktop's model answered the last status round. Checking this never wakes the desktop."""
        llm = self._hub.model.host.get("llm")
        return isinstance(llm, dict) and llm_ready(llm)

    async def maybe_write_episode(self) -> int | None:
        """Write one episode note if a stretch has ended, notes are on, and the model is already up (no wake)."""
        settings, buffer, now = self._memory_settings, self._episodes, self._clock()
        if not settings.episodes:
            buffer.clear()
            return None
        if buffer.stale(now):
            log.info("memory: dropped an episode stretch the model was never up for (%d line(s))", len(buffer.lines))
            buffer.clear()
            return None
        if not buffer.due(now) or self._busy or self._llm is None or not self._llm_up():
            return None
        return await write_episode(
            self._llm, self._orchestrator.deps.memory, buffer, now_ms=now, ttl_ms=settings.episode_ttl_ms
        )

    async def _review_loop(self) -> None:
        while True:
            await asyncio.sleep(CHECK_EVERY_S)
            try:
                await self.maybe_run_review()
            except Exception as exc:  # the loop must outlive one bad pass; never the text
                log.error("memory: review check failed: %s", type(exc).__name__)

    async def maybe_run_review(self) -> int:
        """Propose memory changes after a quiet stretch, only if the model is already up (no wake)."""
        settings, gate, now = self._memory_settings, self._review, self._clock()
        if not settings.review_enabled:
            return 0
        if gate.stale(now):
            log.info("memory: dropped a review stretch the model was never up for")
            gate.last_turn_ms = None
            return 0
        if not gate.due(now, settings.review_quiet_ms) or self._busy or self._llm is None or not self._llm_up():
            return 0
        if not gate.allow_today(now):
            log.info("memory: review rate-limited for today")
            return 0
        gate.note_attempt(now)
        stored = await run_review(
            self._llm,
            self._orchestrator.deps.memory,
            self._orchestrator.deps.history,
            self._orchestrator.deps.skills,
            ttl_ms=settings.pending_ttl_ms,
        )
        if stored is None:
            gate.note_failure(now)
            return 0
        gate.mark(now)
        return stored

    async def _curator_loop(self) -> None:
        while True:
            await asyncio.sleep(CURATOR_EVERY_S)
            try:
                self.maybe_run_curator()
            except Exception as exc:  # the loop must outlive one bad pass; never the text
                log.error("skills: curator failed: %s", type(exc).__name__)

    def maybe_run_curator(self) -> dict[str, int] | None:
        """Once a UTC day: mark stale skills, archive unused ones, refresh duplicate suggestions. No wake."""
        day = datetime.fromtimestamp(self._clock() / 1000, tz=UTC).strftime("%Y-%m-%d")
        if self._curator_day == day:
            return None
        settings = self._memory_settings
        counts = run_curator(
            self._orchestrator.deps.skills,
            now_ms=self._clock(),
            stale_days=settings.skill_stale_days,
            archive_days=settings.skill_archive_days,
            learning=self._orchestrator.deps.learning,
        )
        self._curator_day = day
        return counts

    def _learn(
        self,
        *,
        kind: str,
        action: str,
        resource_id: str,
        text: str | None = None,
    ) -> None:
        log_store = self._orchestrator.deps.learning
        if log_store is None:
            return
        log_store.record(
            kind=kind,  # type: ignore[arg-type]
            action=action,  # type: ignore[arg-type]
            resource_id=resource_id,
            text=text,
        )

    def _spawn(self, coro: Awaitable[None], *, name: str | None = None) -> None:
        task = asyncio.ensure_future(coro)
        if name is not None:
            task.set_name(name)
        self._background.add(task)
        task.add_done_callback(self._background.discard)

    async def drain(self) -> None:
        """Wait for background requests and executions (tests)."""
        while self._background:
            await asyncio.gather(*list(self._background), return_exceptions=True)

    # --- connections ---

    async def _client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        sock = writer.get_extra_info("socket")
        try:
            peer = self._peers.identify(sock)
        except PeerCredentialError as exc:
            log.warning("refused control connection: %s", exc)
            writer.close()
            return
        allowed = PEER_OPS[peer]
        self._writers.add(writer)
        outbox: asyncio.Queue[bytes | None] = asyncio.Queue(SUBSCRIBER_QUEUE)

        def put(frame: Json) -> None:
            try:
                outbox.put_nowait(json.dumps(frame, separators=(",", ":")).encode() + b"\n")
            except asyncio.QueueFull:
                log.error("control peer %s too slow; dropping it", peer)
                outbox.put_nowait(None)

        def deliver(type_: str, payload: Json) -> None:
            put({"event": type_, "payload": payload})

        async def pump() -> None:
            while (data := await outbox.get()) is not None:
                writer.write(data)
                await writer.drain()
            writer.close()

        pump_task = asyncio.ensure_future(pump())
        subscribed = False
        research_subscribed = False
        in_flight: set[asyncio.Task[None]] = set()
        try:
            while True:
                try:
                    line = await reader.readline()
                except (asyncio.LimitOverrunError, ValueError):
                    break
                if not line:
                    break
                op_name = _peek_op(line)
                if op_name == "research.summarize" and op_name in allowed:

                    async def _run_async(raw_line: bytes = line) -> None:
                        reply, _ = await self._handle(peer, allowed, raw_line, deliver)
                        put(reply)

                    task = asyncio.ensure_future(_run_async())
                    in_flight.add(task)
                    task.add_done_callback(in_flight.discard)
                    continue
                reply, mode = await self._handle(peer, allowed, line, deliver)
                if mode == "hud":
                    subscribed = True
                elif mode == "research":
                    research_subscribed = True
                put(reply)
        except (ConnectionError, asyncio.IncompleteReadError):
            pass
        finally:
            for task in list(in_flight):
                task.cancel()
            if in_flight:
                await asyncio.gather(*in_flight, return_exceptions=True)
            if subscribed:
                self._hub.unsubscribe(deliver)
            if research_subscribed and self._research_deliver is deliver:
                self._research_deliver = None
                if self._research is not None:
                    self._spawn(self._research.on_remote_disconnect())
            self._writers.discard(writer)
            outbox.put_nowait(None)
            await asyncio.gather(pump_task, return_exceptions=True)
            with contextlib.suppress(Exception):
                writer.close()

    async def _handle(self, peer: str, allowed: frozenset[str], line: bytes, deliver: Subscriber) -> tuple[Json, str]:
        try:
            req = json.loads(line)
            if not isinstance(req, dict) or not isinstance(req.get("id"), int) or not isinstance(req.get("op"), str):
                raise ValueError
        except ValueError:
            return {"id": -1, "ok": False, "code": "INVALID_MESSAGE"}, ""
        rid, op = req["id"], req["op"]
        if op not in allowed:
            log.warning("peer %s may not call %r", peer, op)
            return {"id": rid, "ok": False, "code": "FORBIDDEN_PEER"}, ""
        try:
            if op == "subscribe":
                return {"id": rid, "ok": True, "snapshot": self._hub.subscribe(deliver)}, "hud"
            if op == "research.subscribe":
                self._research_deliver = deliver
                return {
                    "id": rid,
                    "ok": True,
                    "pending_schedules": [dict(v) for v in self._pending_schedules.values()],
                }, "research"
            if op == "panel.publish":  # the ops whose rules depend on which peer calls them
                result: Json = await self._op_panel_publish(peer, req)
                return {"id": rid, **result}, ""
            if op == "items.publish":
                result = await self._op_items_publish(peer, req)
                return {"id": rid, **result}, ""
            if op == "alert.publish":
                await self._hub.emit("alert", check_alert(peer, req.get("payload")))
                return {"id": rid, "ok": True}, ""
            handler = getattr(self, "_op_" + op.replace(".", "_"))
            result = await handler(req)
        except _Refuse as refusal:
            return {"id": rid, "ok": False, "code": refusal.code}, ""
        except Exception as exc:
            log.error("control op %s failed: %s", op, type(exc).__name__)
            return {"id": rid, "ok": False, "code": "INTERNAL"}, ""
        return {"id": rid, **result}, ""

    # --- operations ---

    async def _op_ping(self, req: Json) -> Json:
        return {"ok": True, "t": self._clock()}

    def _sync_owner_allowlist(self) -> None:
        owner_id = None if self._discord_owner is None else self._discord_owner.user_id
        deps = self._orchestrator.deps
        if deps.allowlists.discord_owner_id != owner_id:
            object.__setattr__(
                deps,
                "allowlists",
                replace(deps.allowlists, discord_owner_id=owner_id),
            )

    def _reload_discord_owner(self) -> None:
        if self._memory_settings_dir is not None:
            self._discord_owner = load_owner_channel(self._memory_settings_dir)
        self._sync_owner_allowlist()

    def _discord_is_private(self) -> bool:
        if self._discord_privacy and not self._discord_privacy_seen:
            return True
        if self._discord_privacy_seen:
            return any(self._discord_privacy_by_device.values())
        return self._discord_privacy

    async def _op_privacy_announce(self, req: Json) -> Json:
        on = req.get("on")
        if not isinstance(on, bool):
            raise _Refuse("INVALID_MESSAGE")
        device_id = req.get("device_id")
        if device_id is None:
            key = "_"
        elif isinstance(device_id, str) and device_id:
            key = device_id
        else:
            raise _Refuse("INVALID_MESSAGE")
        self._discord_privacy_by_device[key] = on
        self._discord_privacy_seen = True
        self._discord_privacy = any(self._discord_privacy_by_device.values())
        self._schedule_discord_resume()
        return {"ok": True}

    async def _send_owner_dm(self, text: str, *, notice: bool) -> bool:
        if self.owner_dm_send is not None:
            try:
                await self.owner_dm_send(text)
            except Exception as exc:
                log.error("discord: owner DM send failed: %s", type(exc).__name__)
                return False
            return True
        owner = self._discord_owner
        if owner is None:
            return False
        try:
            reply = await self._executor.submit(
                {
                    "op": "owner.dm",
                    "recipient_id": owner.user_id,
                    "content": text[:500],
                    "notice": notice,
                }
            )
        except Exception as exc:
            log.error("discord: owner DM send failed: %s", type(exc).__name__)
            return False
        return isinstance(reply, dict) and reply.get("ok") is True

    async def _propose_owner_dm(self, *, channel_id: str, content: str, owner_id: str) -> bool:
        if DISCORD_ID_RE.fullmatch(channel_id) is None or not content.strip():
            return False
        payload = {
            "kind": "discord.post",
            "channel_id": channel_id,
            "channel_label": "Owner DM",
            "content": content[:2000],
            "recipient_id": owner_id,
        }
        draft = Draft(
            kind="discord.post",
            payload=payload,
            args=ArgTaint(),
            action=ProposedAction("discord.post", channel_id=channel_id, recipient_id=owner_id),
        )
        decision = decide(
            PolicyInput(
                context=Context.INTERACTIVE,
                tool_name="propose_action",
                tool_tag=ToolTag.PROPOSE,
                registered=True,
                args=ArgTaint(provenance=EMPTY_PROVENANCE),
                action=draft.action,
                allowlists=self._orchestrator.deps.allowlists,
                influence=EMPTY_PROVENANCE,
            )
        )
        if decision.verdict is not Verdict.PROPOSE:
            log.info("discord: owner DM proposal refused")
            return False
        try:
            await self._orchestrator.deps.proposer.propose(
                draft,
                decision,
                "Discord reply to your DM",
                context=Context.INTERACTIVE,
                correlation_id=f"discord-dm-{self._clock()}",
            )
        except ProposalFailed:
            return False
        return True

    async def _wait_for_discord_turn(self) -> None:
        while self._busy or self._listening is not None:
            if self._discord_stopping:
                raise asyncio.CancelledError
            await asyncio.sleep(0.05)
        self._busy = True

    def _finish_discord(self, message_id: str) -> None:
        self._discord_pending.remove(message_id)
        self._discord_seen.remember(message_id)
        self._discord_attempts.pop(message_id, None)

    def _schedule_discord_resume(self) -> None:
        """Wait until a burst of privacy announces has landed, then resume pending DMs."""
        if self._discord_resume_task is not None:
            self._discord_resume_task.cancel()
        self._discord_resume_task = asyncio.ensure_future(self._resume_discord_later())

    async def _resume_discord_later(self) -> None:
        await asyncio.sleep(2)
        self._resume_discord_pending()

    def _resume_discord_pending(self) -> None:
        if not self._discord_privacy_seen or self._discord_stopping:
            return
        for row in self._discord_pending.rows():
            if row.message_id in self._discord_inflight:
                continue
            if self._discord_seen.contains(row.message_id):
                self._finish_discord(row.message_id)
                continue
            if self._discord_attempts.get(row.message_id, 0) >= 3:
                self._finish_discord(row.message_id)
                continue
            if row.started:
                # Side effects may already have happened. Do not run the turn again.
                self._finish_discord(row.message_id)
                continue
            self._discord_inflight.add(row.message_id)
            self._spawn(
                self._run_discord_turn(
                    message_id=row.message_id,
                    channel_id=row.channel_id,
                    text=row.text,
                    owner_id=row.author_id,
                ),
                name=f"discord-turn-{row.message_id}",
            )

    async def _op_discord_inbound(self, req: Json) -> Json:
        self._reload_discord_owner()
        owner = self._discord_owner
        if owner is not None:
            owner = type(owner)(owner.user_id, self._memory_settings.discord_reply_mode)  # type: ignore[arg-type]
        accepted = accept_inbound(req, owner=owner)
        if isinstance(accepted, str):
            log.info("discord: inbound refused %s", accepted)
            raise _Refuse(accepted)
        message_id, text = accepted
        if self._discord_seen.contains(message_id):
            log.info("discord: inbound duplicate id=%s", message_id)
            return {"ok": True, "handled": "duplicate"}
        if message_id in self._discord_inflight:
            return {"ok": True, "handled": "accepted"}
        if not self._discord_rate.allow():
            log.info("discord: inbound rate-limited")
            raise _Refuse("RATE_LIMITED")
        channel_id = str(req.get("channel_id"))
        author_id = str(req.get("author_id"))
        if self._discord_is_private():
            self._discord_inflight.add(message_id)
            try:
                await self._send_owner_dm(PRIVACY_NOTICE, notice=True)
                self._discord_seen.remember(message_id)
            finally:
                self._discord_inflight.discard(message_id)
            return {"ok": True, "handled": "privacy"}
        if privileged_request(text):
            self._discord_inflight.add(message_id)
            try:
                await self._send_owner_dm(REFUSED, notice=True)
                self._discord_seen.remember(message_id)
            finally:
                self._discord_inflight.discard(message_id)
            log.info("discord: inbound privileged request refused id=%s", message_id)
            return {"ok": True, "handled": "refused"}
        # Accept before the turn. The Discord service times out at 10 s; the turn can take longer.
        # The text stays in the pending queue only until the turn finishes, so a restart can resume it.
        self._discord_pending.add(PendingDm(message_id, channel_id, author_id, text))
        self._discord_inflight.add(message_id)
        self._spawn(
            self._run_discord_turn(message_id=message_id, channel_id=channel_id, text=text, owner_id=author_id),
            name=f"discord-turn-{message_id}",
        )
        return {"ok": True, "handled": "accepted"}

    async def _run_discord_turn(self, *, message_id: str, channel_id: str, text: str, owner_id: str) -> None:
        finished = False
        retry = False
        held = False
        try:
            await self._wait_for_discord_turn()
            held = True
            if self._discord_is_private():
                self._discord_pending.mark_started(message_id)
                await self._send_owner_dm(PRIVACY_NOTICE, notice=True)
                finished = True
                return
            item = UntrustedContent(
                text.encode("utf-8"),
                source=Source(SourceKind.DISCORD, f"discord:msg/{channel_id}/{message_id}", self._clock()),
                media_type="text/plain",
            )
            ref = self._store.bind_item("DISCORD", item, "discord dm")
            topic = "other"
            if self._llm is not None:
                try:
                    result = await self._orchestrator.deps.reader.read(
                        self._store, ref, ReaderTask.DISCORD_INTENT, deadline=asyncio.get_running_loop().time() + 20
                    )
                    rendered = []
                    for line in result.lines:
                        bits = []
                        for part in line:
                            bits.append(getattr(part, "text", None) or getattr(part, "name", "") or "")
                        rendered.append(" ".join(str(bit) for bit in bits))
                    blob = "\n".join(rendered)
                    if "topic:" in blob:
                        topic = blob.split("topic:", 1)[1].split()[0].strip(",")
                    if "asks_write: True" in blob or "asks_write: true" in blob:
                        self._discord_pending.mark_started(message_id)
                        await self._send_owner_dm(REFUSED, notice=True)
                        finished = True
                        return
                    if "asks_secret: True" in blob or "asks_secret: true" in blob:
                        self._discord_pending.mark_started(message_id)
                        await self._send_owner_dm(REFUSED, notice=True)
                        finished = True
                        return
                except Exception as exc:
                    log.info("discord: reader skipped: %s", type(exc).__name__)
            hooks = self._text_hooks
            if hooks is not None:
                ready = await hooks.ensure_ready(text)
                if ready.line is not None:
                    self._discord_pending.mark_started(message_id)
                    await self._send_owner_dm(CHECK_HUD, notice=True)
                    finished = True
                    return
            framing = planner_framing(topic, ref.name)
            outcome = await self._orchestrator.handle(
                framing, store=self._store, discord=True, units=self._last_units.value
            )
            reply = ""
            tainted = True
            tools: tuple[str, ...] = ()
            if outcome.reply:
                revealed = reply_text(outcome.reply, self._store)
                reply = revealed.text
                tainted = bool(revealed.provenance and revealed.provenance.get("tainted"))
                tools = tuple(outcome.ran_tools)
            if not reply:
                reply = CHECK_HUD
                tainted = False
            if self._discord_is_private():
                self._discord_pending.mark_started(message_id)
                await self._send_owner_dm(PRIVACY_NOTICE, notice=True)
                finished = True
                return
            self._discord_pending.mark_started(message_id)
            await self._hub.emit(
                "transcript.final",
                {"utterance_id": f"d{message_id[-8:]}", "role": "assistant", "text": reply, "source": "text"},
            )
            sensitive = (
                reply_is_sensitive(reply, tainted=tainted, tools=tools)
                or topic_is_sensitive(topic)
                or reply == CHECK_HUD
            )
            mode = self._memory_settings.discord_reply_mode
            if mode == "auto_safe" and not sensitive:
                await self._send_owner_dm(reply[:500], notice=False)
                finished = True
                return
            if not owner_id:
                finished = True
                return
            await self._propose_owner_dm(channel_id=channel_id, content=reply, owner_id=owner_id)
            await self._send_owner_dm(CHECK_HUD, notice=True)
            finished = True
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log.error("discord: inbound turn failed: %s", type(exc).__name__)
            attempts = self._discord_attempts.get(message_id, 0) + 1
            self._discord_attempts[message_id] = attempts
            retry = attempts < 3 and not self._discord_pending.started(message_id) and not self._discord_stopping
            if not retry and not self._discord_stopping and not self._discord_pending.started(message_id):
                await self._send_owner_dm(CHECK_HUD, notice=True)
                finished = True
        finally:
            if held:
                self._busy = False
            self._discord_inflight.discard(message_id)
            if finished or self._discord_pending.started(message_id):
                self._finish_discord(message_id)
            elif retry:
                self._discord_inflight.add(message_id)
                self._spawn(
                    self._run_discord_turn(message_id=message_id, channel_id=channel_id, text=text, owner_id=owner_id),
                    name=f"discord-turn-{message_id}",
                )

    async def _op_panel_publish(self, peer: str, req: Json) -> Json:
        await self._hub.emit("panel.update", check_panel_update(peer, req.get("payload")))
        return {"ok": True}

    async def _op_items_publish(self, peer: str, req: Json) -> Json:
        checked = check_peer_items(peer, req.get("items"))  # all or nothing
        for item in checked:
            self._orchestrator.deps.index.add(item)
        return {"ok": True, "count": len(checked)}

    async def _op_portfolio_figures(self, req: Json) -> Json:
        try:
            self._orchestrator.deps.portfolio.update(req.get("figures"))
        except FiguresRefused:
            raise _Refuse("INVALID_MESSAGE") from None
        return {"ok": True}

    async def _op_health_figures(self, req: Json) -> Json:
        try:
            self._orchestrator.deps.health.update(req.get("figures"))
        except HealthFiguresRefused:
            raise _Refuse("INVALID_MESSAGE") from None
        return {"ok": True}

    async def _op_device_announce(self, req: Json) -> Json:
        device_id = _id(req, "device_id")
        role = req.get("role")
        if role not in ("kiosk", "remote"):
            raise _Refuse("INVALID_MESSAGE")
        known = self._devices.get(device_id)
        if known is None or known.role != role:
            self._devices.add(device_id, role)
        return {"ok": True}

    async def _op_stepup_consume(self, req: Json) -> Json:
        token = req.get("token")
        if not isinstance(token, str) or not 16 <= len(token) <= 128:
            raise _Refuse("INVALID_MESSAGE")
        self._stepups.consume(token)
        return {"ok": True}

    async def _op_stepup_register(self, req: Json) -> Json:
        device_id, token = _id(req, "device_id"), req.get("token")
        expires = req.get("expires_at")
        action_id = req.get("action_id")
        if not isinstance(token, str) or not 16 <= len(token) <= 128 or not isinstance(expires, int):
            raise _Refuse("INVALID_MESSAGE")
        if action_id is not None and not isinstance(action_id, str):
            raise _Refuse("INVALID_MESSAGE")
        try:
            self._stepups.register(device_id, token, expires, action_id=action_id)
        except ValueError:
            raise _Refuse("INVALID_MESSAGE") from None
        except OverflowError:
            raise _Refuse("RATE_LIMITED") from None
        return {"ok": True}

    async def _op_action_decide(self, req: Json) -> Json:
        device_id = _id(req, "device_id")
        action_id, decision = req.get("action_id"), req.get("decision")
        sha, token = req.get("payload_sha256"), req.get("step_up_token")
        if not all(isinstance(v, str) for v in (action_id, sha, token)) or decision not in ("approve", "deny"):
            raise _Refuse("INVALID_MESSAGE")
        result = await self._approvals.decide(
            channel=DecisionChannel.HUD,
            device_id=device_id,
            action_id=str(action_id),
            decision=str(decision),
            payload_sha256=str(sha),
            step_up_token=str(token),
        )
        if not result.ok:
            return {"ok": False, "code": result.code or "INTERNAL"}
        if result.signed is not None:
            signed = result.signed
            self._spawn(self._execute(signed))
        return {"ok": True}

    async def _execute(self, signed: Any) -> None:
        try:
            await self._approvals.execute(signed, self._executor)
        except Exception as exc:
            log.error("execution of an approved action failed: %s", type(exc).__name__)
            await self._hub.emit(
                "action.resolved",
                {
                    "action_id": signed.record.action_id,
                    "outcome": "failed",
                    "code": "EXECUTOR_REJECTED",
                    "at": self._clock(),
                },
            )

    async def _op_task_kill(self, req: Json) -> Json:
        task_id = str(req.get("task_id"))
        task = self._hub.model.tasks.get(task_id)
        if task is None:
            raise _Refuse("UNKNOWN_TASK")
        stopped = False
        if self._research is not None:
            stopped = await self._research.kill(task_id)
        if not stopped and task["status"] in ("queued", "running", "blocked"):
            # Unattended remote task or stub queue: tell atlas-research (if connected) and mark killed for the HUD.
            if self.dispatch_kill(task_id) and self._research is not None:
                await self._research._audit_killed(task_id)
            await self._hub.emit("task.progress", {**task, "status": "killed"})
        return {"ok": True}

    async def _op_memory_export(self, req: Json) -> Json:
        """events.v1 1.14.0. atlas-ui already refused the kiosk, privacy mode, and a missing PIN."""
        if req.get("format") != FORMAT:
            raise _Refuse("INVALID_MESSAGE")
        now, rows = self._orchestrator.deps.memory.export_snapshot()
        doc = render_markdown(rows, now_ms=now)
        log.info("memory: exported %d row(s), truncated=%s", doc.count, doc.truncated)
        return {
            "ok": True,
            "format": FORMAT,
            "markdown": doc.markdown,
            "filename": FILENAME,
            "count": doc.count,
            "truncated": doc.truncated,
        }

    # --- the Memory tab (events.v1 1.15.0). atlas-ui has refused the kiosk and, where the rule says so, privacy
    # mode and a missing PIN. Row text is sensitive: these handlers log ids and counts only.

    @property
    def memory_settings(self) -> MemorySettings:
        return self._memory_settings

    async def _op_memory_list(self, req: Json) -> Json:
        rows, truncated = self._orchestrator.deps.memory.list_rows()
        return {
            "ok": True,
            "rows": [row_payload(row) for row in rows],
            "settings": self._memory_settings.as_json(),
            "truncated": truncated,
        }

    async def _op_memory_forget(self, req: Json) -> Json:
        row_id = _memory_id(req)
        if not self._orchestrator.deps.memory.forget(row_id):
            raise _Refuse("UNKNOWN_MEMORY")
        self._learn(kind="memory", action="forgotten", resource_id=f"memory:row/{row_id}")
        log.info("memory: forgot memory:row/%d from the HUD", row_id)
        return {"ok": True}

    async def _op_memory_pin(self, req: Json) -> Json:
        row_id, pinned = _memory_id(req), req.get("pinned")
        if not isinstance(pinned, bool):
            raise _Refuse("INVALID_MESSAGE")
        change = self._orchestrator.deps.memory.set_pinned(
            row_id, pinned, ttl_ms=self._memory_settings.extracted_ttl_ms
        )
        _memory_change(change)
        return {"ok": True}

    async def _op_memory_edit(self, req: Json) -> Json:
        row_id, text = _memory_id(req), req.get("text")
        if not isinstance(text, str):
            raise _Refuse("INVALID_MESSAGE")
        clean = " ".join(display_clean(text).split())
        if not clean or len(clean) > MAX_EDIT_CHARS or "$" in clean:  # "$" reads as a variable reference
            raise _Refuse("INVALID_MESSAGE")
        change = self._orchestrator.deps.memory.edit_trusted(
            row_id, clean, utterance_id=f"hud-edit-{self._clock()}", ttl_ms=self._memory_settings.extracted_ttl_ms
        )
        _memory_change(change)
        self._learn(kind="memory", action="edited", resource_id=f"memory:row/{row_id}", text=clean)
        log.info("memory: edited memory:row/%d from the HUD (%d chars)", row_id, len(clean))
        return {"ok": True}

    async def _op_memory_settings(self, req: Json) -> Json:
        fields = {k: v for k, v in req.items() if k not in ("id", "op")}
        try:
            settings = self._memory_settings.changed(fields)
        except ValueError:
            raise _Refuse("INVALID_MESSAGE") from None
        if settings != self._memory_settings and self._memory_settings_dir is not None:
            try:
                save_settings(self._memory_settings_dir, settings)
            except OSError as exc:
                log.error("memory settings not saved: %s", type(exc).__name__)
                raise _Refuse("NOT_AVAILABLE") from None
        self._memory_settings = settings
        self._orchestrator.inject_memory = settings.inject
        if not settings.episodes:
            self._episodes.clear()  # turning notes off drops what was waiting for one
        return {"ok": True, "settings": settings.as_json()}

    async def _op_memory_wipe(self, req: Json) -> Json:
        count = self._orchestrator.deps.memory.wipe()
        learning = self._orchestrator.deps.learning
        if learning is not None:
            learning.wipe_kind("memory")
        log.info("memory: wiped %d row(s) from the HUD", count)
        return {"ok": True, "count": count}

    def _history_id(self, req: Json) -> int:
        value = req.get("row")
        if not isinstance(value, str) or not value.startswith("history:turn/"):
            raise _Refuse("INVALID_MESSAGE")
        digits = value.removeprefix("history:turn/")
        if not digits.isascii() or not digits.isdigit() or len(digits) > 12:
            raise _Refuse("INVALID_MESSAGE")
        return int(digits)

    async def _op_history_search(self, req: Json) -> Json:
        query = req.get("query", "")
        if query is None:
            query = ""
        if not isinstance(query, str) or len(query) > 200:
            raise _Refuse("INVALID_MESSAGE")
        turns, truncated = self._orchestrator.deps.history.list_turns(query)
        return {"ok": True, "turns": [turn_payload(turn) for turn in turns], "truncated": truncated}

    async def _op_history_forget(self, req: Json) -> Json:
        turn_id = self._history_id(req)
        if not self._orchestrator.deps.history.forget(turn_id):
            raise _Refuse("UNKNOWN_HISTORY")
        log.info("history: forgot history:turn/%d from the HUD", turn_id)
        return {"ok": True}

    async def _op_history_wipe(self, req: Json) -> Json:
        count = self._orchestrator.deps.history.wipe()
        log.info("history: wiped %d turn(s) from the HUD", count)
        return {"ok": True, "count": count}

    def _skill_id(self, req: Json) -> int:
        value = req.get("row")
        if not isinstance(value, str) or not value.startswith("skill:row/"):
            raise _Refuse("INVALID_MESSAGE")
        digits = value.removeprefix("skill:row/")
        if not digits.isascii() or not digits.isdigit() or len(digits) > 12:
            raise _Refuse("INVALID_MESSAGE")
        return int(digits)

    async def _op_skill_list(self, req: Json) -> Json:
        skills, truncated = self._orchestrator.deps.skills.list_skills()
        return {
            "ok": True,
            "skills": [skill_payload(skill) for skill in skills],
            "pending_count": self._orchestrator.deps.skills.pending_count(),
            "truncated": truncated,
            "duplicates": self._orchestrator.deps.skills.list_duplicates(),
        }

    async def _op_skill_approve(self, req: Json) -> Json:
        skill_id = self._skill_id(req)
        skill = self._orchestrator.deps.skills.get(skill_id)
        if skill is None:
            raise _Refuse("UNKNOWN_SKILL")
        if skill.status != "draft":
            raise _Refuse("INVALID_MESSAGE")
        self._orchestrator.deps.skills.set_status(skill_id, "active")
        self._orchestrator.deps.skills.touch_idle(skill_id)
        self._learn(kind="skill", action="approved", resource_id=skill.resource_id, text=skill.description)
        log.info("skills: approved %s", skill.resource_id)
        return {"ok": True}

    async def _op_skill_edit(self, req: Json) -> Json:
        skill_id = self._skill_id(req)
        if self._orchestrator.deps.skills.get(skill_id) is None:
            raise _Refuse("UNKNOWN_SKILL")
        fields = {
            k: v for k, v in req.items() if k in ("name", "description", "triggers", "keywords", "steps", "parameters")
        }
        if not fields:
            raise _Refuse("INVALID_MESSAGE")
        edited = self._orchestrator.deps.skills.edit(skill_id, fields)
        if edited is None:
            raise _Refuse("INVALID_MESSAGE")
        self._learn(kind="skill", action="edited", resource_id=edited.resource_id, text=edited.description)
        log.info("skills: edited %s", edited.resource_id)
        return {"ok": True}

    async def _op_skill_reject(self, req: Json) -> Json:
        skill_id = self._skill_id(req)
        skill = self._orchestrator.deps.skills.get(skill_id)
        if skill is None:
            raise _Refuse("UNKNOWN_SKILL")
        if skill.status != "draft":
            raise _Refuse("INVALID_MESSAGE")
        self._orchestrator.deps.skills.delete(skill_id)
        self._learn(kind="skill", action="rejected", resource_id=skill.resource_id, text=skill.description)
        log.info("skills: rejected %s", skill.resource_id)
        return {"ok": True}

    async def _op_skill_disable(self, req: Json) -> Json:
        skill_id = self._skill_id(req)
        disabled = req.get("disabled")
        skill = self._orchestrator.deps.skills.get(skill_id)
        if skill is None:
            raise _Refuse("UNKNOWN_SKILL")
        if not isinstance(disabled, bool) or skill.status in ("draft", "archived"):
            raise _Refuse("INVALID_MESSAGE")
        self._orchestrator.deps.skills.set_status(skill_id, "disabled" if disabled else "active")
        log.info("skills: %s %s", "disabled" if disabled else "enabled", skill.resource_id)
        return {"ok": True}

    async def _op_skill_delete(self, req: Json) -> Json:
        skill_id = self._skill_id(req)
        if not self._orchestrator.deps.skills.delete(skill_id):
            raise _Refuse("UNKNOWN_SKILL")
        self._learn(kind="skill", action="forgotten", resource_id=f"skill:row/{skill_id}")
        log.info("skills: deleted skill:row/%d from the HUD", skill_id)
        return {"ok": True}

    async def _op_skill_restore(self, req: Json) -> Json:
        skill_id = self._skill_id(req)
        skill = self._orchestrator.deps.skills.get(skill_id)
        if skill is None:
            raise _Refuse("UNKNOWN_SKILL")
        if skill.status != "archived" or not self._orchestrator.deps.skills.restore(skill_id):
            raise _Refuse("INVALID_MESSAGE")
        self._learn(kind="skill", action="restored", resource_id=skill.resource_id, text=skill.description)
        log.info("skills: restored %s", skill.resource_id)
        return {"ok": True}

    def _dup_id(self, req: Json) -> int:
        value = req.get("row")
        if not isinstance(value, str) or not value.startswith("skill:dup/"):
            raise _Refuse("INVALID_MESSAGE")
        digits = value.removeprefix("skill:dup/")
        if not digits.isascii() or not digits.isdigit() or len(digits) > 12:
            raise _Refuse("INVALID_MESSAGE")
        return int(digits)

    async def _op_skill_duplicate_dismiss(self, req: Json) -> Json:
        dup_id = self._dup_id(req)
        if not self._orchestrator.deps.skills.dismiss_duplicate(dup_id):
            raise _Refuse("UNKNOWN_PENDING")
        log.info("skills: dismissed skill:dup/%d", dup_id)
        return {"ok": True}

    async def _op_learning_timeline(self, req: Json) -> Json:
        kind = req.get("kind")
        if kind is not None and kind not in ("memory", "skill"):
            raise _Refuse("INVALID_MESSAGE")
        store = self._orchestrator.deps.learning
        if store is None:
            return {"ok": True, "events": [], "truncated": False}
        events, truncated = store.list_events(None if kind is None else str(kind))
        hide = req.get("hide_text") is True
        return {
            "ok": True,
            "events": [event_payload(event, hide_text=hide) for event in events],
            "truncated": truncated,
        }

    def _pending_id(self, req: Json) -> int:
        value = req.get("row")
        if not isinstance(value, str) or not value.startswith("memory:pending/"):
            raise _Refuse("INVALID_MESSAGE")
        digits = value.removeprefix("memory:pending/")
        if not digits.isascii() or not digits.isdigit() or len(digits) > 12:
            raise _Refuse("INVALID_MESSAGE")
        return int(digits)

    async def _op_memory_review_list(self, req: Json) -> Json:
        items, truncated = self._orchestrator.deps.memory.list_pending()
        return {
            "ok": True,
            "items": [pending_payload(item) for item in items],
            "pending_count": self._orchestrator.deps.memory.pending_count(),
            "truncated": truncated,
        }

    async def _op_memory_review_approve(self, req: Json) -> Json:
        pending_id = self._pending_id(req)
        text = req.get("text")
        if text is not None and not isinstance(text, str):
            raise _Refuse("INVALID_MESSAGE")
        change = self._orchestrator.deps.memory.approve_pending(
            pending_id,
            text=text,
            utterance_id=f"hud-review-{self._clock()}",
            ttl_ms=self._memory_settings.extracted_ttl_ms,
        )
        if change == "unknown":
            raise _Refuse("UNKNOWN_PENDING")
        if change != "ok":
            raise _Refuse("INVALID_MESSAGE")
        self._learn(kind="memory", action="approved", resource_id=f"memory:pending/{pending_id}")
        log.info("memory: approved memory:pending/%d from the HUD", pending_id)
        return {"ok": True}

    def _job_id(self, req: Json) -> int:
        value = req.get("row")
        if not isinstance(value, str) or not value.startswith("job:row/"):
            raise _Refuse("INVALID_MESSAGE")
        digits = value.removeprefix("job:row/")
        if not digits.isascii() or not digits.isdigit() or len(digits) > 12:
            raise _Refuse("INVALID_MESSAGE")
        return int(digits)

    async def _health_dm(self, text: str) -> bool:
        return await self._send_owner_dm(text, notice=True)

    async def _op_health_get(self, req: Json) -> Json:
        reduced = req.get("reduced") is True
        snap = self._health.snapshot(reduced=reduced)
        return {"ok": True, **snap}

    async def _op_health_settings(self, req: Json) -> Json:
        enabled = req.get("alerts_enabled")
        if not isinstance(enabled, bool):
            raise _Refuse("INVALID_MESSAGE")
        settings = self._health.set_settings(enabled)
        log.info("health: alerts_enabled=%s", settings.alerts_enabled)
        return {"ok": True, "settings": {**settings.payload(), "discord_configured": self._discord_owner is not None}}

    async def _op_job_list(self, req: Json) -> Json:
        jobs, truncated = self._jobs.list_jobs()
        return {
            "ok": True,
            "jobs": [job_payload(job) for job in jobs],
            "pending_count": self._jobs.pending_count(),
            "truncated": truncated,
        }

    async def _op_job_approve(self, req: Json) -> Json:
        job_id = self._job_id(req)
        job = self._jobs.get(job_id)
        if job is None:
            raise _Refuse("UNKNOWN_JOB")
        if job.status != "pending":
            raise _Refuse("INVALID_MESSAGE")
        approved = self._jobs.approve(job_id)
        if approved is None:
            raise _Refuse("RATE_LIMITED")
        log.info("jobs: approved %s", job.resource_id)
        return {"ok": True}

    async def _op_job_edit(self, req: Json) -> Json:
        job_id = self._job_id(req)
        if self._jobs.get(job_id) is None:
            raise _Refuse("UNKNOWN_JOB")
        fields = {k: v for k, v in req.items() if k in ("title", "prompt", "hour", "minute", "skill_id")}
        if not fields:
            raise _Refuse("INVALID_MESSAGE")
        edited = self._jobs.edit(job_id, fields)
        if edited is None:
            raise _Refuse("INVALID_MESSAGE")
        log.info("jobs: edited %s", edited.resource_id)
        return {"ok": True}

    async def _op_job_pause(self, req: Json) -> Json:
        job_id = self._job_id(req)
        paused = req.get("paused")
        job = self._jobs.get(job_id)
        if job is None:
            raise _Refuse("UNKNOWN_JOB")
        if not isinstance(paused, bool) or job.status not in ("active", "paused"):
            raise _Refuse("INVALID_MESSAGE")
        updated = self._jobs.pause(job_id, paused)
        if updated is None:
            raise _Refuse("RATE_LIMITED")
        log.info("jobs: %s %s", "paused" if paused else "resumed", job.resource_id)
        return {"ok": True}

    async def _op_job_reject(self, req: Json) -> Json:
        job_id = self._job_id(req)
        job = self._jobs.get(job_id)
        if job is None:
            raise _Refuse("UNKNOWN_JOB")
        if job.status != "pending":
            raise _Refuse("INVALID_MESSAGE")
        self._jobs.delete(job_id)
        log.info("jobs: rejected %s", job.resource_id)
        return {"ok": True}

    async def _op_job_delete(self, req: Json) -> Json:
        job_id = self._job_id(req)
        if not self._jobs.delete(job_id):
            raise _Refuse("UNKNOWN_JOB")
        log.info("jobs: deleted job:row/%d from the HUD", job_id)
        return {"ok": True}

    async def _maybe_propose_job(self, text: str, *, privacy: bool) -> str | None:
        """Parse a job request. Pending until HUD approval. Privacy mode writes nothing."""
        sir = ", sir" if self._orchestrator.persona == "jarvis" else ""
        if asks_for_another_repeat(text):
            if privacy:
                return f"I don't schedule jobs in privacy mode{sir}."
            return f"I can repeat a reminder every day, every weekday, or every week on a named day like Friday{sir}."
        now = datetime.fromtimestamp(self._clock() / 1000).astimezone()
        draft = parse_job(text, now=now)
        if draft is not None and draft.kind == "news":
            if not privacy and (self._news is None or not self._news.has_channel()):
                return f"I need exactly one Discord channel set up before I can post news{sir}."
        elif asks_for_news_job(text):
            return (
                f"Name one to five stocks by ticker{sir}, and I can post their headlines to Discord. For example: "
                "Every weekday at 9, post news about AAPL and MSFT to Discord. I ask you before each post."
            )
        elif asks_for_an_impossible_job(text):
            return (
                f"I can't schedule that{sir}. On a schedule I can remind you of something, give you a briefing such "
                "as the weather, or put stock headlines in a Discord post for you to approve. I can't post or send "
                "anything without you."
            )
        if draft is None and looks_like_job(text) and not privacy and self._llm is not None and self._llm_up():
            draft = await self._parse_job_with_model(text)
        if draft is None and not asks_for_a_job(text):
            return None
        if privacy:
            return f"I don't schedule jobs in privacy mode{sir}."
        if draft is None:  # asked for a job without saying what and when: the model would say it can't
            return (
                f"Tell me what and when in one sentence{sir}. For example: Remind me Friday to renew the registration. "
                "Or: Every weekday at 8, tell me the weather. You then approve it in Settings, Jobs."
            )
        stored = self._jobs.insert_pending(draft)
        if stored is None:
            return f"I can't keep another job until you remove one{sir}."
        log.info("jobs: proposed %s", stored.resource_id)
        when = datetime.fromtimestamp(stored.next_run_at_ms / 1000).astimezone()
        stamp = when.strftime("%A %H:%M")
        repeat = describe_repeat(stored.recurrence, stored.weekday)
        if stored.kind == "news":
            return (
                f"I can read headlines for {', '.join(stored.tickers)} {repeat} at {when.strftime('%H:%M')}, starting "
                f"{stamp}, and ask you before each Discord post. Approve the job in Settings, Jobs{sir}."
            )
        if repeat is not None:
            return f"I can do that {repeat} at {when.strftime('%H:%M')}, starting {stamp}. Approve it in Settings, Jobs{sir}."
        return f"I can schedule that for {stamp}. Approve it in Settings, Jobs{sir}."

    async def _parse_job_with_model(self, text: str) -> JobDraft | None:
        if self._llm is None:
            return None
        parts: list[str] = []
        size = 0
        try:
            async for delta in self._llm.chat(
                job_parse_messages(text),
                max_tokens=200,
                tools=None,
                response_schema=None,
                deadline=time.monotonic() + 30.0,
            ):
                if delta.tool_calls:
                    return None
                if delta.text:
                    parts.append(delta.text)
                    size += len(delta.text)
                    if size > 2000:
                        break
        except Exception as exc:
            log.info("jobs: fallback parse failed: %s", type(exc).__name__)
            return None
        return parse_model_json(
            "".join(parts),
            source_text=text,
            now=datetime.fromtimestamp(self._clock() / 1000).astimezone(),
        )

    async def _op_memory_review_reject(self, req: Json) -> Json:
        pending_id = self._pending_id(req)
        if not self._orchestrator.deps.memory.reject_pending(pending_id):
            raise _Refuse("UNKNOWN_PENDING")
        self._learn(kind="memory", action="rejected", resource_id=f"memory:pending/{pending_id}")
        log.info("memory: rejected memory:pending/%d from the HUD", pending_id)
        return {"ok": True}

    async def _op_task_trail_get(self, req: Json) -> Json:
        """events.v1 1.12.0: the trail of a research task, for the device atlas-ui checked (remote, not private)."""
        task_id = _id(req, "task_id")
        found = await self._research.trail_for(task_id) if self._research is not None else None
        if found is None:
            raise _Refuse("UNKNOWN_TASK")
        entries, truncated = found
        return {"ok": True, "entries": entries, "truncated": truncated}

    async def _op_killswitch_all(self, req: Json) -> Json:
        if self._research is not None:
            await self._research.kill_all()
        self.dispatch_kill_all()
        for task in list(self._hub.model.tasks.values()):
            if task["status"] in ("queued", "running", "blocked"):
                await self._hub.emit("task.progress", {**task, "status": "killed"})
        await self._hub.emit(
            "alert",
            {
                "alert_id": f"ks-{self._clock()}",
                "level": "warn",
                "code": "KILLSWITCH",
                "message": "All research stopped",
            },
        )
        return {"ok": True}

    # --- remote research operations (atlas-research -> core.sock) ---

    async def _op_research_progress(self, req: Json) -> Json:
        checked = check_research_progress(req.get("payload"))
        if (
            not checked["unattended"]
            and self._research is not None
            and not self._research.has_remote_task(checked["task_id"])
        ):
            raise _Refuse("UNKNOWN_TASK")
        if self._research is not None:
            await self._research.record_remote_progress(checked)
        else:
            await self._hub.emit("task.progress", checked)
        return {"ok": True}

    async def _op_research_complete(self, req: Json) -> Json:
        task_id = _id(req, "task_id")
        status = req.get("status")
        question = req.get("question")
        unattended = req.get("unattended")
        if (
            status not in ("done", "failed", "killed")
            or not isinstance(question, str)
            or not 1 <= len(question) <= MAX_QUESTION
            or not isinstance(unattended, bool)
        ):
            raise _Refuse("INVALID_MESSAGE")
        if not unattended and self._research is not None and not self._research.has_remote_task(task_id):
            raise _Refuse("UNKNOWN_TASK")
        res_obj = _check_research_result(task_id, question, req.get("result")) if status == "done" else None
        if self._research is not None:
            await self._research.record_remote_complete(
                task_id, status=status, question=question, unattended=unattended, result=res_obj
            )
        return {"ok": True}

    async def _op_research_trail(self, req: Json) -> Json:
        """One ``TrailEntry`` for a task atlas-research reported in ``research.progress`` (services.md 1.10.0)."""
        task_id = _id(req, "task_id")
        if self._research is None:
            raise _Refuse("NOT_AVAILABLE")
        try:
            known = self._research.record_remote_trail(task_id, req.get("entry"))
        except TrailError:
            raise _Refuse("INVALID_MESSAGE") from None
        except OSError as exc:
            log.warning("research trail not kept: %s", type(exc).__name__)
            raise _Refuse("NOT_AVAILABLE") from None
        if not known:
            raise _Refuse("UNKNOWN_TASK")
        return {"ok": True}

    async def _op_research_summarize(self, req: Json) -> Json:
        _id(req, "task_id")
        question = req.get("question")
        if not isinstance(question, str) or not 1 <= len(question) <= MAX_QUESTION:
            raise _Refuse("INVALID_MESSAGE")
        claims = _check_claims(req.get("claims"))
        sources = _check_sources(req.get("sources"))
        flags = _check_str_list(req.get("flags", []), max_items=8, max_len=48)
        task_id = str(req["task_id"])
        style = self._research.style_for(task_id) if self._research is not None else None
        narrative = await summarize_findings(
            self._llm,
            question=question,
            claims=claims,
            sources=sources,
            flags=flags,
            deadline=time.monotonic() + SUMMARIZE_DEADLINE_S,
            style=style,
        )
        if narrative is not None and style is not None and self._research is not None:
            # atlas-research sends back at most 4,000 characters in research.complete: keep the full piece here,
            # checked against the same evidence the way the runner checks it.
            written, _ok = checked_narrative(narrative, {c.source_id for c in claims})
            self._research.remember_writing(task_id, written)
        return {"ok": True, "narrative": narrative}

    async def _op_research_schedule_ack(self, req: Json) -> Json:
        sid = _id(req, "schedule_id")
        if sid in self._pending_schedules:
            self._pending_schedules.pop(sid, None)
            self._save_pending_schedules()
        return {"ok": True}

    async def _op_research_power_state(self, req: Json) -> Json:
        if self._power is None:
            return {"ok": True, "state": "up" if self._power_available else "unknown"}
        tick = getattr(self._power, "tick", None)
        if callable(tick):
            tick()
        state = await self._power.state()
        return {"ok": True, "state": state.value}

    async def _op_research_wake(self, req: Json) -> Json:
        if self._power is None:
            reason = WakeRefusal.ALREADY_UP.value if self._power_available else WakeRefusal.BACKOFF.value
            return {"ok": True, "refused": True, "reason": reason}
        result = await self._power.wake(WakeReason.SCHEDULED_RESEARCH)
        if isinstance(result, WakeRefused):
            return {"ok": True, "refused": True, "reason": result.reason.value, "retry_after_s": result.retry_after_s}
        self._wake_attempts[result.wake_id] = result
        if len(self._wake_attempts) > 32:
            oldest = next(iter(self._wake_attempts))
            self._wake_attempts.pop(oldest, None)
        return {
            "ok": True,
            "refused": False,
            "wake_id": result.wake_id,
            "reason": result.reason.value,
            "ttl_s": max(0.0, result.deadline_monotonic - result.started_at_monotonic),
        }

    async def _op_research_wake_complete(self, req: Json) -> Json:
        wake_id = _id(req, "wake_id")
        ok = req.get("ok")
        stage = req.get("stage")
        code = req.get("code")
        if not isinstance(ok, bool) or stage not in ("packet", "link", "api", "model"):
            raise _Refuse("INVALID_MESSAGE")
        if code is not None and (not isinstance(code, str) or len(code) > 48):
            raise _Refuse("INVALID_MESSAGE")
        attempt = self._wake_attempts.pop(wake_id, None)
        finish = getattr(self._power, "complete_wake", None) if self._power is not None else None
        if attempt is not None and callable(finish):
            await finish(attempt, ok=ok, stage=stage, code=code)
        return {"ok": True}

    async def _op_research_sleep(self, req: Json) -> Json:
        if self._power is None:
            return {"ok": True, "accepted": False, "reasons": ["no_hostd"]}
        answer = await self._power.request_sleep(SleepReason.QUEUE_DRAINED)
        if isinstance(answer, SleepAccepted):
            return {"ok": True, "accepted": True, "sleep_state": answer.sleep_state}
        return {"ok": True, "accepted": False, "reasons": list(answer.reasons)}

    async def _op_text_input(self, req: Json) -> Json:
        text = req.get("text")
        _id(req, "device_id")
        if not isinstance(text, str) or not 1 <= len(text) <= MAX_TEXT:
            raise _Refuse("INVALID_MESSAGE")
        text, pin = pin_for_turn(text, req.get("pin"), privacy=req.get("privacy") is True)
        if not 1 <= len(text) <= MAX_TEXT:
            raise _Refuse("INVALID_MESSAGE")
        if not self._busy and self._listening is None and self._hub.model.state["state"] == "speaking":
            await self._stop_speaking()  # typing while ATLAS talks moves on, like barge-in
        if self._busy or self._hub.model.state["state"] not in ("idle", "llm_unreachable"):
            raise _Refuse("BUSY")
        self._last_units.note(req.get("units"))
        self._busy = True
        self._spawn(
            self._run_text(
                text,
                privacy=req.get("privacy") is True,
                units=_units(req),
                speak=req.get("speak") is True,
                pin=pin,
            )
        )
        return {"ok": True}

    async def _run_text(
        self,
        text: str,
        source: str = "text",
        rest: Json | None = None,
        *,
        privacy: bool = False,
        units: str = "metric",
        speak: bool = False,
        pin: str | None = None,
    ) -> None:
        """One request. Typed: from a resting state. Spoken: from ``listening``, which ``rest`` was before.

        ``speak`` (typed only): atlas-ui will speak the reply, so the orb goes thinking -> speaking as for a voice turn.
        """
        self._utterance += 1
        uid = f"u{self._utterance}"
        offered, self._mail_left = self._mail_left, ()  # an offer stands for the next request only
        self._turn_privacy = privacy
        voice = source == "voice"
        talking = voice or speak  # the reply is spoken: hold `speaking` until voice.spoken
        resting: dict[str, Any] | None = dict(rest if rest is not None else self._hub.model.state)
        spoken = 0
        try:
            await self._wait_for_draft()
            emit = self._hub.emit
            await emit("transcript.final", {"utterance_id": uid, "role": "user", "text": text, "source": source})
            if talking:  # -> thinking first: listening -> speaking is not legal, and idle -> speaking isn't either
                await emit("state.changed", {"state": "thinking"})
            memory = self._orchestrator.deps.memory
            command = apply_memory_command(memory, text, persona=self._orchestrator.persona, utterance_id=uid)
            self._episodes.last_turn_ms = self._clock()  # any turn keeps the stretch open
            self._review.note_turn(self._clock())  # privacy turns postpone review; they are not reviewed
            if self._memory_settings.episodes and not privacy and command is None:
                self._episodes.add(text, self._clock())  # the user's own line only; never in privacy mode
            if command is not None:
                spoken += await self._say(f"a{self._utterance}", command, source)
                self._remember(text, (TrustedText(command),))
                self._record_turn(text, command, tainted=False)
                matched = match_memory(text)
                if matched is not None and matched.kind == "remember":
                    self._learn(kind="memory", action="learned", resource_id=uid, text=text[:200])
                elif matched is not None and matched.kind == "forget" and command.startswith("Forgotten"):
                    self._learn(kind="memory", action="forgotten", resource_id=uid, text=text[:200])
                self._last_trace = None
                return
            job_line = await self._maybe_propose_job(text, privacy=privacy)
            if job_line is not None:
                spoken += await self._say(f"a{self._utterance}", job_line, source)
                self._remember(text, (TrustedText(job_line),))
                self._record_turn(text, job_line, tainted=False)
                self._last_trace = None
                return
            if match_remember_how(text):
                line = await self._draft_from_last(privacy=privacy)
                spoken += await self._say(f"a{self._utterance}", line, source)
                self._remember(text, (TrustedText(line),))
                self._record_turn(text, line, tainted=False)
                return
            settings = self._memory_settings
            if settings.auto_extract and not privacy:
                learned = learn_from_utterance(
                    memory,
                    text,
                    utterance_id=uid,
                    enabled=True,
                    privacy=False,
                    ttl_ms=settings.extracted_ttl_ms,
                    mode=settings.auto_extract_mode,
                    pending_ttl_ms=settings.pending_ttl_ms,
                )
                if learned:
                    self._learn(kind="memory", action="learned", resource_id=uid, text=text[:200])
                    log.info("memory: learned %d row(s) from the user", learned)
            hooks = self._text_hooks
            notice = alert_notice(self._hub.model.panels.get("portfolio"), self._announced_alerts)
            if notice is not None:  # §2.16: new portfolio alerts are mentioned first, once
                spoken += await self._say(f"a{self._utterance}n", notice, source)
            local = portfolio_answer(text, self._hub.model.panels.get("portfolio"))  # % only (D23); no model
            if local is None and hooks is not None:
                local = await hooks.local_answer(text)
            if local is not None:
                spoken += await self._say(f"a{self._utterance}", local, source)
                self._remember(text, (TrustedText(local),))
                self._record_turn(text, local, tainted=False)
                self._last_trace = None
                return
            if self._hub.model.state["state"] != "thinking":
                await emit("state.changed", {"state": "thinking"})
            weather = await self._route_weather(text, units, pin)  # no model, so the desktop isn't woken for it
            if weather is not None:
                spoken += await self._say(f"a{self._utterance}", weather, source)
                return
            mail = await self._route_inbox(text, offered, pin)
            if isinstance(mail, Reply):
                spoken += await self._say(f"a{self._utterance}", mail, source)
                return
            ready = await hooks.ensure_ready(text) if hooks is not None else Readiness(None)
            if ready.line is not None:
                self._mail_left = offered  # "yes" again, once the desktop is up
                if self._hub.model.state["state"] == "llm_unreachable":
                    resting = None  # the wake gate's verdict stands
                spoken += await self._say(f"a{self._utterance}", ready.line, source)
                self._remember(text, (TrustedText(ready.line),))
                self._record_turn(text, ready.line, tainted=False)
                self._last_trace = None
                return
            if hooks is not None:
                resting = {"state": "idle"}  # the model answered, so whatever was wrong before is over
            for i, saved in enumerate(_unanswered(ready.saved, text)):  # requests queued while the host was down
                spoken += await self._say(f"a{self._utterance}q{i}", await self._ask(saved, units), source)
            if mail is not None:
                spoken += await self._say(f"a{self._utterance}", await self._summarise_mail(text, *mail), source)
                return
            routed = await self._route_writing(text)
            spoken += await self._say(f"a{self._utterance}", routed or await self._ask(text, units, pin), source)
        except Exception as exc:
            log.error("text request failed: %s", type(exc).__name__)
            spoken = 0
            await self._hub.emit(
                "alert",
                {"alert_id": f"e{self._utterance}", "level": "warn", "code": "LLM_ERROR", "message": "Request failed"},
            )
        finally:
            if talking and spoken and resting is not None and self._hub.model.state["state"] == "thinking":
                await self._start_speaking(resting, spoken)
            elif resting is not None and self._hub.model.state != resting:
                await self._hub.emit("state.changed", resting)
            self._busy = False

    def _remember(self, user: str, parts: tuple[PromptPart, ...]) -> None:
        """Keep this turn for the next one. Parts only: the revealed reply (quoted subjects, summaries) stays out."""
        if user and parts:
            self._chat.append((user, parts))
            del self._chat[:-MAX_CHAT_TURNS]

    def _record_turn(self, user: str, assistant: str, *, tainted: bool) -> None:
        """Durable history of what the owner saw. Privacy-mode turns are not written."""
        self._orchestrator.deps.history.record(
            user,
            assistant,
            tainted=tainted,
            ttl_ms=self._memory_settings.history_ttl_ms,
            privacy=self._turn_privacy,
        )

    async def _route_weather(self, text: str, units: str, pin: str | None) -> str | None:
        """A plain question about the weather at home is answered from ``mcp_weather``'s figures in the asking
        device's units: the model could skip the tool and make them up. Same dispatch, policy and audit as a model
        call. ``None`` leaves the question to the model."""
        deps = self._orchestrator.deps
        if pin is not None or deps.mcp is None or not match_weather_question(text):
            return None
        if match_skill(deps.skills, text) is not None:
            return None  # a skill the owner approved for these words wins
        out = await self._orchestrator.dispatch_routed(
            text, weather_call(f"route-{self._utterance}"), store=self._store, units=units
        )
        line = None if out.figures is None else weather_reply(out.figures, persona=self._orchestrator.persona)
        if line is None:
            line = f"The weather isn't available right now ({out.code or 'NOT_AVAILABLE'})."
        log.info("weather question routed to mcp_weather: %s", out.code or "ok")
        self._remember(text, (TrustedText(line),))
        self._record_turn(text, line, tainted=False)
        self._last_trace = None
        return line

    async def _route_inbox(
        self, text: str, offered: tuple[MailRow, ...], pin: str | None
    ) -> Reply | tuple[tuple[MailRow, ...], int] | None:
        """Unread mail in one step. A ``Reply`` needed no model. A tuple is the mail to summarise, and how many of
        them now, once the model is up. ``None`` leaves the request to the model."""
        if pin is not None or match_skill(self._orchestrator.deps.skills, text) is not None:
            return None
        persona = self._orchestrator.persona
        offered = tuple(r for r in offered if self._store.lookup(r.item.name) is not None)
        if offered and (answer := match_follow_up(text)) is not None:
            if answer == "no":
                return self._mail_reply(text, (t("Very good, sir.") if persona == "jarvis" else t("All right."),))
            return offered, 1 if answer == "newest" else SHOWN
        ask = match_inbox(text)
        if ask is None:
            return None
        out = await self._orchestrator.dispatch_routed(text, list_call(f"route-{self._utterance}"), store=self._store)
        if out.status != "ok":
            return self._mail_reply(text, (gen("I couldn't look at your inbox ({code}).", code=out.code or "FAILED"),))
        state = self._mail_state()
        log.info("inbox question answered from read_index: %d unread, mail %s", len(out.rows), state)
        if not out.rows and state != "ok":
            line = (
                t("I can't see your mail: Google needs reconnecting in the HUD.")
                if state == "expired"
                else t("I haven't been able to check your mail yet. Please try again in a few minutes.")
            )
            return self._mail_reply(text, (line,))
        if ask == "list" or not out.rows:
            self._mail_left = out.rows
            parts = list_reply(out.rows, persona=persona, stale=state != "ok")
            return self._mail_reply(text, parts, out.rows)
        return out.rows, 1 if ask == "newest" else SHOWN

    def _mail_state(self) -> Literal["ok", "expired", "stale"]:
        """Whether atlas-google's last mail check worked: an empty index is not an empty inbox."""
        panel = self._hub.model.panels.get("email")
        if panel is None:
            return "stale"
        data = panel.get("data")
        auth = data.get("auth") if isinstance(data, dict) else None
        if isinstance(auth, dict) and auth.get("status") == "expired":
            return "expired"
        if "stale_since" in panel or self._clock() - int(panel.get("updated_at", 0)) > MAIL_FRESH_MS:
            return "stale"
        return "ok"

    async def _summarise_mail(self, text: str, rows: tuple[MailRow, ...], count: int) -> Reply:
        read: list[tuple[MailRow, VarRef | None]] = []
        for i, row in enumerate(rows[:count]):
            out = await self._orchestrator.dispatch_routed(
                text, summary_call(f"route-{self._utterance}-{i}", row.item), store=self._store
            )
            refs = (p for line in out.lines for p in line if isinstance(p, VarRef))
            read.append((row, next((r for r in refs if r.name.startswith("$SUMMARY_")), None)))
        self._mail_left = rows[count:]
        parts = summary_reply(read, left=len(self._mail_left), persona=self._orchestrator.persona)
        return self._mail_reply(text, parts, rows[:count])

    def _mail_reply(self, text: str, parts: tuple[PromptPart, ...], rows: Sequence[MailRow] = ()) -> Reply:
        """Keeps the turn. The model's copy also names each item, so "reply to the first one" still works later."""
        reply = reply_text(parts, self._store)
        items: list[PromptPart] = []
        for row in rows[:SHOWN]:
            items += [t(" "), row.item]
        self._remember(text, (*parts, t(" Items in order:"), *items) if items else parts)
        self._record_turn(text, reply.text, tainted=reply.provenance is not None)
        self._last_trace = None
        return reply

    async def _route_writing(self, text: str) -> str | None:
        """An essay or report asked for in plain words goes straight to queue_research (B6: the model wrote the call
        out as prose instead of making it). Same dispatch, policy and audit as a model call; fixed reply text."""
        req = match_writing_request(text)
        if req is None:
            return None
        out = await self._orchestrator.dispatch_routed(
            text, req.tool_call(f"route-{self._utterance}"), store=self._store
        )
        if out.code is None:
            line = acknowledgement(req, persona=self._orchestrator.persona)
        elif out.code == "NOT_AVAILABLE":
            line = "Web research is not running here, so nothing was queued."
        else:
            line = f"That write-up could not be started ({out.code})."
        log.info("writing request routed to queue_research: %s", out.code or "queued")
        self._remember(text, (TrustedText(line),))
        self._record_turn(text, line, tainted=False)
        self._last_trace = None
        return line

    async def _ask(self, text: str, units: str = "metric", pin: str | None = None) -> Reply:
        outcome = await self._converse(text, pin)
        if outcome is None:
            outcome = await self._orchestrator.handle(
                text, store=self._store, history=tuple(self._chat), units=units, pin=pin
            )
        if outcome.reply:
            reply = reply_text(outcome.reply, self._store)
            parts = outcome.reply
        else:
            reply = Reply("", None)
            parts = ()
        if not reply.text:
            failed = FAILURE_TEXT.get(outcome.phase, "Done.") + (f" ({outcome.code})" if outcome.code else "")
            reply = Reply(failed, None)
            parts = (TrustedText(failed),)
        self._remember(text, parts)
        tainted = bool(reply.provenance and reply.provenance.get("tainted"))
        self._record_turn(text, reply.text, tainted=tainted)
        ran = tuple(outcome.ran_tools)
        self._last_trace = TurnTrace(
            user_text=text,
            tools=ran,
            tainted=tainted,
            privacy=self._turn_privacy,
            used_reader="ask_reader" in ran,
            succeeded=outcome.phase is Phase.DONE,
        )
        self._drafted_trace = None
        if self._last_trace.eligible and self._llm is not None:
            task = asyncio.ensure_future(self._auto_draft(self._last_trace))
            self._draft_task = task
            self._background.add(task)
            task.add_done_callback(self._background.discard)
        return reply

    async def _converse(self, text: str, pin: str | None) -> Outcome | None:
        """Plain conversation gets its own prompt and no tools; ``None`` leaves the request to the planner."""
        last = self._chat[-1] if self._chat else None
        trace = self._last_trace
        after_data = last is not None and (
            any(isinstance(part, VarRef) for part in last[1])
            or (trace is not None and trace.user_text == last[0] and bool(trace.tools))
        )
        if pin is not None or not is_conversation(text, after_data=after_data):
            return None
        if match_skill(self._orchestrator.deps.skills, text) is not None:
            return None  # a skill the owner approved for these words wins
        outcome = await self._orchestrator.converse(text, store=self._store, history=tuple(self._chat))
        log.info("conversation turn: %s", "handed to the planner" if outcome is None else outcome.phase.value)
        return outcome

    async def _wait_for_draft(self) -> None:
        task = self._draft_task
        if task is None:
            return
        # asyncio.wait does not raise the draft's CancelledError into this request.
        await asyncio.wait({task})
        if task.cancelled():
            log.info("skills: draft task cancelled")
        else:
            failed = task.exception()
            if failed is not None:
                log.error("skills: draft task failed: %s", type(failed).__name__)
        if self._draft_task is task:
            self._draft_task = None

    async def _auto_draft(self, trace: TurnTrace) -> None:
        if self._llm is None or trace.privacy:
            return
        try:
            async with self._draft_lock:
                if self._drafted_trace is trace:
                    return
                skill = await draft_skill(self._llm, self._orchestrator.deps.skills, trace)
                if skill is not None:
                    self._drafted_trace = trace
                    self._learn(kind="skill", action="drafted", resource_id=skill.resource_id, text=skill.description)
        except Exception as exc:
            log.error("skills: auto-draft failed: %s", type(exc).__name__)

    async def _draft_from_last(self, *, privacy: bool) -> str:
        sir = ", sir" if self._orchestrator.persona == "jarvis" else ""
        if privacy:
            return f"I don't draft skills in privacy mode{sir}."
        await self._wait_for_draft()
        trace = self._last_trace
        if trace is None or not trace.eligible:
            return f"I don't have a recent procedure I can save{sir}."
        if self._drafted_trace is trace:
            return f"That procedure is already waiting in Settings, Skills{sir}."
        if self._llm is None:
            return f"The desktop isn't ready, so I can't draft a skill yet{sir}."
        async with self._draft_lock:
            if self._drafted_trace is trace:
                return f"That procedure is already waiting in Settings, Skills{sir}."
            skill = await draft_skill(self._llm, self._orchestrator.deps.skills, trace)
            if skill is None:
                return f"I couldn't draft a skill from that{sir}."
            self._drafted_trace = trace
            self._learn(kind="skill", action="drafted", resource_id=skill.resource_id, text=skill.description)
        return f"I drafted a skill for you to review in Settings, Skills{sir}."

    async def _say(self, aid: str, reply: str | Reply, source: str = "text") -> int:
        """One assistant message: streamed deltas, then the final transcript entry. Returns its length."""
        text, provenance = (reply.text, reply.provenance) if isinstance(reply, Reply) else (reply, None)
        text = text[:4000]
        for chunk in _chunks(text, 80):
            await self._hub.emit("assistant.delta", {"utterance_id": aid, "text": chunk})
        final: Json = {"utterance_id": aid, "role": "assistant", "text": text, "source": source}
        if provenance is not None:
            final["provenance"] = provenance
        await self._hub.emit("transcript.final", final)
        return len(text)

    # --- voice turns (atlas-ui records and plays; core only runs the turn and the orb) ---

    async def link_recovered(self) -> bool:
        """The model is reachable again: leave ``llm_unreachable`` for ``idle`` without waiting for a request.

        Only codes the desktop link causes, and only while nothing is running or listening: a request in flight
        settles the orb itself. Returns whether the orb changed.
        """
        state = self._hub.model.state
        if (
            self._busy
            or self._listening is not None
            or state.get("state") != "llm_unreachable"
            or state.get("code") not in LINK_RECOVERABLE
        ):
            return False
        await self._hub.emit("state.changed", {"state": "idle"})
        log.info("model reachable again: orb back to idle (was %s)", state.get("code"))
        return True

    def _resting_now(self) -> bool:
        return not self._busy and self._hub.model.state["state"] in ("idle", "llm_unreachable")

    async def _op_voice_start(self, req: Json) -> Json:
        device_id = _id(req, "device_id")
        if self._listening is not None or self._busy:
            raise _Refuse("BUSY")
        if self._hub.model.state["state"] == "speaking" and self._voice_rest is not None:
            rest = self._voice_rest  # barge-in: the new turn returns where the spoken one would have
            self._stop_speaking_timer()
        elif self._resting_now():
            rest = dict(self._hub.model.state)
        else:
            raise _Refuse("BUSY")
        self._listening, self._voice_rest = device_id, rest
        await self._hub.emit("state.changed", {"state": "listening"})
        return {"ok": True}

    async def _op_voice_cancel(self, req: Json) -> Json:
        device_id = _id(req, "device_id")
        if self._listening != device_id:
            raise _Refuse("NOT_LISTENING")
        self._listening = None
        rest, self._voice_rest = self._voice_rest or {"state": "idle"}, None
        if self._hub.model.state != rest:
            await self._hub.emit("state.changed", rest)
        return {"ok": True}

    async def _op_voice_input(self, req: Json) -> Json:
        device_id = _id(req, "device_id")
        text = req.get("text")
        if not isinstance(text, str) or not 1 <= len(text) <= MAX_TEXT:
            raise _Refuse("INVALID_MESSAGE")
        text, pin = pin_for_turn(text, req.get("pin"), privacy=req.get("privacy") is True)
        if not 1 <= len(text) <= MAX_TEXT:
            raise _Refuse("INVALID_MESSAGE")
        if self._listening != device_id:
            raise _Refuse("NOT_LISTENING")
        if self._busy:
            raise _Refuse("BUSY")
        self._listening = None
        self._last_units.note(req.get("units"))
        self._busy = True
        self._spawn(
            self._run_text(
                text,
                "voice",
                self._voice_rest or {"state": "idle"},
                privacy=req.get("privacy") is True,
                units=_units(req),
                pin=pin,
            )
        )
        return {"ok": True}

    async def _op_voice_spoken(self, req: Json) -> Json:
        await self._stop_speaking()
        return {"ok": True}

    async def _start_speaking(self, rest: Json, chars: int) -> None:
        self._voice_rest = rest
        await self._hub.emit("state.changed", {"state": "speaking"})
        limit = min(SPEAKING_MAX_S, SPEAKING_MIN_S + chars / CHARS_PER_S)
        self._stop_speaking_timer()
        self._speaking = asyncio.ensure_future(self._speaking_timeout(limit))

    async def _speaking_timeout(self, seconds: float) -> None:
        await asyncio.sleep(seconds)
        self._speaking = None  # this task is ending: don't let _stop_speaking cancel it
        await self._stop_speaking()

    def _stop_speaking_timer(self) -> None:
        if self._speaking is not None:
            self._speaking.cancel()
            self._speaking = None

    async def _stop_speaking(self) -> None:
        self._stop_speaking_timer()
        if self._hub.model.state["state"] != "speaking" or self._listening is not None:
            return
        rest, self._voice_rest = self._voice_rest or {"state": "idle"}, None
        await self._hub.emit("state.changed", rest)


def _remove_stale_socket(path: Path) -> None:
    if path.exists() or path.is_symlink():
        if not stat.S_ISSOCK(path.lstat().st_mode):
            raise RuntimeError(f"{path} exists and is not a socket")
        path.unlink()


class _Refuse(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class PanelRefused(_Refuse):
    """``check_panel_update`` refused a payload; ``code`` is the control-socket code."""


def check_panel_update(peer: str, payload: Any) -> Json:
    """The ``panel.update`` payload a peer may publish, or raise ``PanelRefused``.

    Structural only: the panel must be one this peer feeds, at its fixed sensitivity and unredacted, with exactly the
    events.v1 ``PanelUpdate`` keys and bounded size. atlas-ui validates every frame against events.v1 before a
    browser sees it, so a well-formed-but-wrong ``data`` is dropped there, never shown.
    """
    if not isinstance(payload, dict) or not PANEL_REQUIRED <= payload.keys() <= PANEL_KEYS:
        raise PanelRefused("INVALID_MESSAGE")
    if payload["panel_id"] not in PEER_PANELS.get(peer, frozenset()):
        log.warning("peer %s may not publish panel %r", peer, payload["panel_id"])
        raise PanelRefused("FORBIDDEN_PEER")
    if payload["sensitivity"] != PANEL_SENSITIVITY[payload["panel_id"]] or payload["redacted"] is not False:
        raise PanelRefused("INVALID_MESSAGE")
    for key in ("updated_at", "stale_since"):
        value = payload.get(key, 0)
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise PanelRefused("INVALID_MESSAGE")
    if not isinstance(payload["data"], dict) or len(json.dumps(payload)) > MAX_PANEL_BYTES:
        raise PanelRefused("INVALID_MESSAGE")
    return payload


MAX_ITEMS_PER_CALL: Final = 60
MAX_ITEM_BODY: Final = 64 * 1024
MAX_ITEM_TEXT: Final = 500
_GMAIL_ID: Final = re.compile(r"^[0-9a-f]{6,32}$")
_EVENT_ID: Final = re.compile(r"^[A-Za-z0-9_@.-]{1,1024}$")
_DISCORD_ID: Final = re.compile(r"^[0-9]{5,20}/[0-9]{5,20}$")  # channel_id/message_id snowflakes
_KIND_SOURCE: Final = {
    "email": SourceKind.EMAIL,
    "calendar": SourceKind.CALENDAR,
    "discord": SourceKind.DISCORD,
}


def item_resource_id(kind: str, provider_id: str) -> str:
    """``gmail:msg/<hex id>``, ``discord:msg/<channel>/<message>``, or ``gcal:event/h<hash>``.

    Calendar event IDs are **always** hashed: whoever creates an event may choose its ID, and an invite keeps it,
    so it could carry words into the planner's view (review F4; google-read review B2). Gmail and Discord IDs are
    provider-assigned opaque digits/hex.
    """
    if kind == "email":
        return f"gmail:msg/{provider_id}"
    if kind == "discord":
        return f"discord:msg/{provider_id}"
    return f"gcal:event/h{hashlib.sha256(provider_id.encode()).hexdigest()[:40]}"


def _id_ok(kind: str, pid: str) -> bool:
    if kind == "email":
        return _GMAIL_ID.fullmatch(pid) is not None
    if kind == "discord":
        return _DISCORD_ID.fullmatch(pid) is not None
    return _EVENT_ID.fullmatch(pid) is not None


def check_item(payload: Any) -> UntrustedContent:
    """An item atlas-google or atlas-discord delivers, as ``UntrustedContent``, or raise ``_Refuse("INVALID_MESSAGE")``.

    ``{kind: "email"|"calendar"|"discord", id, observed_at, unread, sender?, subject?, media_type, body}``:
    ``id`` is the provider's opaque ID (Gmail hex; Discord ``channel/message`` snowflakes; Calendar event id);
    ``observed_at`` is the receive/start time; ``body`` is text, at most 64 KiB.
    """
    keys = {"kind", "id", "observed_at", "unread", "sender", "subject", "media_type", "body"}
    if (
        not isinstance(payload, dict)
        or not {"kind", "id", "observed_at", "unread", "media_type", "body"} <= payload.keys() <= keys
    ):
        raise _Refuse("INVALID_MESSAGE")
    kind, pid, at, unread = payload["kind"], payload["id"], payload["observed_at"], payload["unread"]
    media, body = payload["media_type"], payload["body"]
    ok = (
        kind in _KIND_SOURCE
        and isinstance(pid, str)
        and _id_ok(kind, pid)
        and isinstance(at, int)
        and not isinstance(at, bool)
        and 0 <= at < 10**14
        and isinstance(unread, bool)
        and media in ("text/plain", "text/html")
        and isinstance(body, str)
        and len(body.encode("utf-8", errors="replace")) <= MAX_ITEM_BODY
    )
    for key in ("sender", "subject"):
        value = payload.get(key)
        ok = ok and (value is None or (isinstance(value, str) and len(value) <= MAX_ITEM_TEXT))
    if not ok:
        raise _Refuse("INVALID_MESSAGE")
    source = Source(_KIND_SOURCE[kind], item_resource_id(kind, pid), at)
    return UntrustedContent(
        body.encode("utf-8", errors="replace"),
        source=source,
        media_type=media,
        sender=payload.get("sender"),
        subject=payload.get("subject"),
        unread=unread,
    )


def check_alert(peer: str, payload: Any) -> Json:
    """An events.v1 ``Alert`` a peer may raise (``PEER_ALERT_CODES``), or raise ``_Refuse``."""
    if not isinstance(payload, dict) or set(payload) != {"alert_id", "level", "code", "message"}:
        raise _Refuse("INVALID_MESSAGE")
    if payload["code"] not in PEER_ALERT_CODES.get(peer, frozenset()):
        log.warning("peer %s may not raise this alert", peer)
        raise _Refuse("FORBIDDEN_PEER")
    alert_id, level, message = payload["alert_id"], payload["level"], payload["message"]
    if (
        not isinstance(alert_id, str)
        or not _ALERT_ID.fullmatch(alert_id)
        or level not in ("info", "warn", "critical")
        or not isinstance(message, str)
        or not 1 <= len(message) <= 200
    ):
        raise _Refuse("INVALID_MESSAGE")
    return dict(payload)


def check_peer_items(peer: str, items: Any) -> list[UntrustedContent]:
    """One ``items.publish`` batch from ``peer``: at most ``MAX_ITEMS_PER_CALL`` items, each of a kind the peer feeds
    (``PEER_ITEM_KINDS``, else ``FORBIDDEN_PEER``) and passing ``check_item``. All or nothing."""
    if not isinstance(items, list) or len(items) > MAX_ITEMS_PER_CALL:
        raise _Refuse("INVALID_MESSAGE")
    kinds = PEER_ITEM_KINDS.get(peer, frozenset())
    for it in items:
        if isinstance(it, dict) and it.get("kind") not in kinds:
            log.warning("peer %s may not publish this item kind", peer)
            raise _Refuse("FORBIDDEN_PEER")
    return [check_item(it) for it in items]


def _id(req: Json, key: str) -> str:
    value = req.get(key)
    if not isinstance(value, str) or not 1 <= len(value) <= ID_RE_MAX:
        raise _Refuse("INVALID_MESSAGE")
    return value


def _memory_id(req: Json) -> int:
    """The row number of the ``memory:row/<n>`` in ``row`` (events.v1 1.15.0 ``id``; ``id`` here is the request's)."""
    value = req.get("row")
    if not isinstance(value, str) or not value.startswith("memory:row/"):
        raise _Refuse("INVALID_MESSAGE")
    digits = value.removeprefix("memory:row/")
    if not digits.isascii() or not digits.isdigit() or len(digits) > 12:
        raise _Refuse("INVALID_MESSAGE")
    return int(digits)


def _memory_change(change: str) -> None:
    if change == "unknown":
        raise _Refuse("UNKNOWN_MEMORY")
    if change in ("tainted", "episode"):  # untrusted rows and episode notes can be forgotten, not pinned or edited
        raise _Refuse("INVALID_MESSAGE")


def _peek_op(line: bytes) -> str | None:
    try:
        req = json.loads(line)
    except ValueError:
        return None
    if isinstance(req, dict):
        op = req.get("op")
        if isinstance(op, str):
            return op
    return None


def _nonneg_int(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool) and v >= 0


_TASK_PROGRESS_KEYS: Final = frozenset(
    {"task_id", "kind", "status", "title", "redacted", "step", "budget", "used", "unattended", "flags", "result_ref"}
)
_TASK_PROGRESS_REQUIRED: Final = frozenset(
    {"task_id", "kind", "status", "title", "redacted", "step", "budget", "used", "unattended"}
)
_BUDGET_KEYS: Final = frozenset({"steps", "time_s", "tokens", "bytes"})


def check_research_progress(payload: Any) -> Json:
    """Validate a ``task.progress`` payload pushed from ``atlas-research``."""
    if not isinstance(payload, dict) or not _TASK_PROGRESS_REQUIRED <= payload.keys() <= _TASK_PROGRESS_KEYS:
        raise _Refuse("INVALID_MESSAGE")
    tid = payload["task_id"]
    if (
        not isinstance(tid, str)
        or not _ALERT_ID.fullmatch(tid)
        or payload["kind"] != "research"
        or payload["status"] not in ("queued", "running", "done", "failed", "killed")
        or payload["redacted"] is not False
        or not isinstance(payload["title"], str)
        or not 1 <= len(payload["title"]) <= 120
        or not _nonneg_int(payload["step"])
        or not isinstance(payload["unattended"], bool)
    ):
        raise _Refuse("INVALID_MESSAGE")
    for key in ("budget", "used"):
        bucket = payload[key]
        if (
            not isinstance(bucket, dict)
            or set(bucket) != _BUDGET_KEYS
            or not all(_nonneg_int(v) for v in bucket.values())
        ):
            raise _Refuse("INVALID_MESSAGE")
    if "flags" in payload:
        _check_str_list(payload["flags"], max_items=4, max_len=48)
    if "result_ref" in payload:
        ref = payload["result_ref"]
        if not isinstance(ref, str) or not 1 <= len(ref) <= 64:
            raise _Refuse("INVALID_MESSAGE")
    return dict(payload)


def _check_str_list(raw: Any, *, max_items: int, max_len: int) -> list[str]:
    if not isinstance(raw, list) or len(raw) > max_items:
        raise _Refuse("INVALID_MESSAGE")
    out: list[str] = []
    for item in raw:
        if not isinstance(item, str) or not 1 <= len(item) <= max_len:
            raise _Refuse("INVALID_MESSAGE")
        out.append(item)
    return out


def _check_claims(raw: Any) -> list[Claim]:
    if not isinstance(raw, list) or len(raw) > 32:
        raise _Refuse("INVALID_MESSAGE")
    out: list[Claim] = []
    for item in raw:
        if not isinstance(item, dict) or set(item) != {"text", "source_id", "quote"}:
            raise _Refuse("INVALID_MESSAGE")
        text, sid, quote = item["text"], item["source_id"], item["quote"]
        if (
            not isinstance(text, str)
            or not 1 <= len(text) <= 2000
            or not isinstance(sid, str)
            or not 1 <= len(sid) <= 32
            or not isinstance(quote, str)
            or not 1 <= len(quote) <= 2000
        ):
            raise _Refuse("INVALID_MESSAGE")
        out.append(Claim(text=text, source_id=sid, quote=quote))
    return out


def _check_sources(raw: Any) -> list[ResearchSource]:
    if not isinstance(raw, list) or len(raw) > 8:
        raise _Refuse("INVALID_MESSAGE")
    out: list[ResearchSource] = []
    for item in raw:
        if not isinstance(item, dict) or set(item) != {"source_id", "url", "fetched_at_ms", "content_sha256", "text"}:
            raise _Refuse("INVALID_MESSAGE")
        sid, url, at_ms = item["source_id"], item["url"], item["fetched_at_ms"]
        sha, text = item["content_sha256"], item["text"]
        if (
            not isinstance(sid, str)
            or not 1 <= len(sid) <= 32
            or not isinstance(url, str)
            or not 1 <= len(url) <= 2048
            or not _nonneg_int(at_ms)
            or not isinstance(sha, str)
            or not 1 <= len(sha) <= 128
            or not isinstance(text, str)
            or len(text) > 64 * 1024
        ):
            raise _Refuse("INVALID_MESSAGE")
        out.append(ResearchSource(source_id=sid, url=url, fetched_at_ms=at_ms, content_sha256=sha, text=text))
    return out


def _check_research_result(task_id: str, question: str, raw: Any) -> ResearchResult | None:
    if raw is None:
        return None
    if not isinstance(raw, dict) or not {"result_id", "summary", "sources", "flags"} <= raw.keys():
        raise _Refuse("INVALID_MESSAGE")
    rid, summary = raw["result_id"], raw["summary"]
    if not isinstance(rid, str) or not 1 <= len(rid) <= 64 or not isinstance(summary, str) or len(summary) > 4000:
        raise _Refuse("INVALID_MESSAGE")
    flags = tuple(_check_str_list(raw["flags"], max_items=8, max_len=48))
    raw_sources = raw["sources"]
    if not isinstance(raw_sources, list) or len(raw_sources) > 20:
        raise _Refuse("INVALID_MESSAGE")
    sources: list[dict[str, Any]] = []
    for s in raw_sources:
        if not isinstance(s, dict):
            raise _Refuse("INVALID_MESSAGE")
        sid, url = s.get("source_id"), s.get("url")
        if not isinstance(sid, str) or not 1 <= len(sid) <= 32 or not isinstance(url, str) or not 1 <= len(url) <= 2048:
            raise _Refuse("INVALID_MESSAGE")
        sources.append(
            {
                "source_id": sid,
                "url": url,
                "fetched_at_ms": s.get("fetched_at_ms", 0) if _nonneg_int(s.get("fetched_at_ms", 0)) else 0,
                "content_sha256": str(s.get("content_sha256", ""))[:128],
            }
        )
    return ResearchResult(
        result_id=rid,
        task_id=task_id,
        question=question,
        summary=summary,
        sources=tuple(sources),
        flags=flags,
    )
