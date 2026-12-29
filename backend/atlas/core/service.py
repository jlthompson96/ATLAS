"""atlas-core as it runs on the Pi (``python -m atlas.core``; unit ``deploy/systemd/atlas-core.service``).

What it wires, compared with the development runner (``atlas.ui_server.dev``):

* the control socket is the one systemd created from ``atlas-core.socket`` (fd 3, owner ``atlas-core``, group
  ``atlas-core-clients``, mode 0660), and peers are identified by the kernel (``KernelPeers``: ``SO_PEERCRED`` uid ->
  ATLAS service user), never the same-user fallback;
* audit records go to atlas-audit (``/run/atlas/audit.sock``), which fails closed; the Egress / audit
  panel is published from atlas-audit's read-only ``status`` op (services.md 1.11.0);
* approvals are signed with the ``approval-signing-key`` credential and handed to atlas-executor over
  ``/run/atlas/executor.sock``. Until atlas-executor is deployed an approved action fails with
  ``EXECUTOR_UNAVAILABLE``: nothing is sent;
* no demo mail, no demo contacts, no recipient allowlist.

Two model modes:

* ``--backend none`` (default): **no desktop linked yet**. Time, date and help are answered on the Pi by the local
  grammar; every other request gets a fixed line and the orb shows ``llm_unreachable`` / ``LINK_DOWN``. The
  planner's backend is ``UnlinkedBackend``, which refuses every call, as a backstop.
* ``--backend lmstudio``: the real link (LM Studio over WireGuard, optionally atlas-hostd and Wake-on-LAN), built
  by ``atlas.core.link.build_link`` as in the CLI. ``--model`` is required so that starting never depends on the
  desktop being awake.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import logging
import os
import signal
import socket
import sys
import time
from collections.abc import AsyncIterator, Callable, Mapping, Sequence
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from typing import Any, Final

from atlas.audit.client import DEFAULT_SOCKET as AUDIT_SOCKET
from atlas.audit.client import AuditClient
from atlas.audit.status import AuditStatus, status_from_reply
from atlas.core.approvals import ApprovalService, DeviceDirectory, StepUpRegistry
from atlas.core.audit_panel import AuditPanelPoller
from atlas.core.auditing import AuditSink
from atlas.core.control import ControlServer, EventHub, KernelPeers, PeerAuthenticator, Readiness, TextHooks
from atlas.core.discord_channel import load_owner_channel
from atlas.core.executor_link import SocketExecutorLink
from atlas.core.fallback import LocalResponder, parse_intent
from atlas.core.hoststatus import HostMetrics, HostStatusPublisher, PiMetrics
from atlas.core.link import Link, LinkTextHooks, add_link_arguments, build_link, recovery_hook
from atlas.core.mcp_link import SocketMcpLink
from atlas.core.persona import DEFAULT_PERSONA
from atlas.core.runtime import CoreRuntime, build_runtime
from atlas.executor.approval_record import ApprovalKeyError, ApprovalSigner, load_signing_key
from atlas.llm.interface import (
    BackendUnreachable,
    Capabilities,
    Delta,
    Health,
    LLMBackend,
    Message,
    ModelInfo,
    NotReady,
    ReadinessStage,
    Ready,
    ToolSpec,
)
from atlas.memory.retention import run_retention
from atlas.memory.settings import DB_NAME, MemorySettings, load_settings
from atlas.policy.engine import Allowlists
from atlas.policy.payloads import normalize_address
from atlas.power.interface import PowerController

log = logging.getLogger("atlas.core")

STATE_DIR: Final = Path("/var/lib/atlas/core")  # the unit's StateDirectory=atlas/core
EXECUTOR_SOCKET: Final = Path("/run/atlas/executor.sock")
MCP_SOCKET: Final = Path("/run/atlas/mcp.sock")
DEFAULT_ALLOWLISTS: Final = Path("/etc/atlas/allowlists.json")
SIGNING_KEY_CRED: Final = "approval-signing-key"
SD_LISTEN_FDS_START: Final = 3

UNLINKED_STATE: Final[dict[str, Any]] = {"state": "llm_unreachable", "code": "LINK_DOWN", "detail": "No desktop linked"}
UNLINKED_LINE: Final = (
    "No desktop is linked yet, sir, so I can only give you the time and the date here. "
    "Everything else needs the desktop."
)


class ServiceError(Exception):
    """A configuration problem: the service exits with status 2 and this message (never a secret)."""


def now_ms() -> int:
    return time.time_ns() // 1_000_000


# --- the socket from systemd ----------------------------------------------------------------------


def systemd_socket(environ: Mapping[str, str] | None = None, pid: int | None = None) -> socket.socket | None:
    """The one listening socket passed by socket activation (``sd_listen_fds``), or ``None`` without one.

    The LISTEN_* variables are removed so a child process can't mistake the socket for its own.
    """
    env = os.environ if environ is None else environ
    if env.get("LISTEN_PID") != str(os.getpid() if pid is None else pid):
        return None
    count = env.get("LISTEN_FDS", "")
    if count != "1":
        raise ServiceError(f"expected exactly one socket from systemd (LISTEN_FDS={count or 'unset'})")
    if environ is None:
        for key in ("LISTEN_PID", "LISTEN_FDS", "LISTEN_FDNAMES"):
            os.environ.pop(key, None)
    sock = socket.socket(fileno=SD_LISTEN_FDS_START)
    if sock.family != socket.AF_UNIX or sock.type != socket.SOCK_STREAM:
        sock.detach()
        raise ServiceError("the socket from systemd is not a Unix stream socket")
    sock.setblocking(False)
    return sock


# --- no desktop linked ----------------------------------------------------------------------------


class UnlinkedBackend(LLMBackend):
    """The planner's backend while no desktop is linked: every call fails. ``UnlinkedHooks`` stops requests before
    they reach the planner; this is the backstop if one ever got through."""

    def id(self) -> str:
        return "unlinked"

    def capabilities(self) -> Capabilities:
        return Capabilities(tools=False, json_schema=False, streaming=False, max_ctx=0)

    async def health(self, deadline: float) -> Health:
        return Health(reachable=False, authenticated=False, model_loaded=None)

    async def ensure_ready(self, model: str, deadline: float) -> Ready | NotReady:
        return NotReady(ReadinessStage.PACKET, "no desktop linked")

    def chat(
        self,
        messages: Sequence[Message],
        *,
        max_tokens: int,
        tools: Sequence[ToolSpec] | None = None,
        response_schema: Mapping[str, Any] | None = None,
        deadline: float | None = None,
    ) -> AsyncIterator[Delta]:
        raise BackendUnreachable("no desktop linked")

    async def list_models(self, deadline: float) -> Sequence[ModelInfo]:
        return ()


class UnlinkedHooks:
    """``TextHooks`` without a desktop: the local grammar answers what it can; nothing else reaches the planner."""

    def __init__(self, hub: EventHub, now: Callable[[], datetime] = datetime.now) -> None:
        self._hub = hub
        self._responder = LocalResponder(now)

    async def local_answer(self, text: str) -> str | None:
        intent = parse_intent(text)
        return None if intent is None else await self._responder.respond(intent)

    async def ensure_ready(self, text: str) -> Readiness:
        await self._hub.emit("state.changed", dict(UNLINKED_STATE))
        return Readiness(UNLINKED_LINE)


# --- wiring ---------------------------------------------------------------------------------------


def load_allowlists(path: Path) -> tuple[Allowlists, dict[str, str]]:
    """Load optional root-owned policy allowlists (``recipients``, ``self_address``, ``discord_channels``)."""
    if not path.is_file():
        return Allowlists(), {}
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ServiceError(f"{path} unreadable: {exc}") from None
    if not isinstance(doc, dict):
        raise ServiceError(f"{path} must be a JSON object")
    raw_recips = doc.get("recipients", [])
    if not isinstance(raw_recips, list) or not all(isinstance(r, str) for r in raw_recips):
        raise ServiceError(f"{path} recipients must be a list of strings")
    recipients = frozenset(normalize_address(r) for r in raw_recips if r.strip())
    self_addr = doc.get("self_address")
    if self_addr is not None and (not isinstance(self_addr, str) or not self_addr.strip()):
        raise ServiceError(f"{path} self_address must be a non-empty string or null")
    norm_self = normalize_address(self_addr) if self_addr is not None else None
    raw_channels = doc.get("discord_channels", {})
    if not isinstance(raw_channels, dict) or not all(
        isinstance(k, str) and isinstance(v, str) for k, v in raw_channels.items()
    ):
        raise ServiceError(f"{path} discord_channels must map channel_id to label")
    return (
        Allowlists(
            recipients=recipients,
            discord_channels=frozenset(raw_channels),
            self_address=norm_self,
        ),
        dict(raw_channels),
    )


def load_signer(credentials: Path) -> ApprovalSigner:
    try:
        return ApprovalSigner(load_signing_key(credentials / SIGNING_KEY_CRED))
    except ApprovalKeyError as exc:
        raise ServiceError(str(exc)) from None


def core_runtime(
    backend: LLMBackend,
    hub: EventHub,
    audit: AuditSink,
    state_dir: Path,
    clock_ms: Callable[[], int] = now_ms,
    persona: str = DEFAULT_PERSONA,
    allowlists: Allowlists | None = None,
    channel_labels: Mapping[str, str] | None = None,
    mcp_socket: Path | None = MCP_SOCKET,
) -> CoreRuntime:
    state_dir.mkdir(parents=True, exist_ok=True)
    mcp = SocketMcpLink(mcp_socket) if mcp_socket is not None else None
    return build_runtime(
        backend,
        audit=audit,
        events=hub,
        clock_ms=clock_ms,
        memory_path=state_dir / DB_NAME,
        allowlists=allowlists if allowlists is not None else Allowlists(),
        channel_labels=channel_labels,
        persona=persona,
        trail_dir=state_dir,  # research-trail.jsonl* (services.md 1.10.0)
        mcp=mcp,
    )


def build_control(
    *,
    backend: LLMBackend,
    hooks: TextHooks,
    hub: EventHub,
    audit: AuditSink,
    signer: ApprovalSigner,
    peers: PeerAuthenticator,
    executor_socket: Path,
    state_dir: Path,
    clock_ms: Callable[[], int] = now_ms,
    runtime: CoreRuntime | None = None,
    power: PowerController | None = None,
    power_available: bool = False,
    memory_settings: MemorySettings | None = None,
) -> ControlServer:
    if runtime is None:
        runtime = core_runtime(backend, hub, audit, state_dir, clock_ms)
    devices, stepups = DeviceDirectory(), StepUpRegistry(clock_ms)
    approvals = ApprovalService(runtime.pending, devices, stepups, signer, audit, hub, clock_ms)
    control = ControlServer(
        hub=hub,
        orchestrator=runtime.orchestrator,
        store=runtime.store,
        pending=runtime.pending,
        approvals=approvals,
        stepups=stepups,
        devices=devices,
        executor=SocketExecutorLink(executor_socket),
        peers=peers,
        clock_ms=clock_ms,
        text_hooks=hooks,
        research=runtime.research,
        remote_research=True,
        llm=backend,
        power=power,
        power_available=power_available,
        state_dir=state_dir,
        memory_settings=memory_settings if memory_settings is not None else load_settings(state_dir),
        memory_settings_dir=state_dir,
        jobs=runtime.jobs,
    )
    approvals.set_schedule_applier(control.queue_schedule_sync)
    return control


def credentials_dir() -> Path:
    directory = os.environ.get("CREDENTIALS_DIRECTORY")
    if not directory:
        raise ServiceError("no $CREDENTIALS_DIRECTORY: run under systemd (LoadCredentialEncrypted=)")
    return Path(directory)


def start_host_status(
    hub: EventHub,
    link: Link | None,
    stop: asyncio.Event,
    pi: HostMetrics | None = None,
    control: ControlServer | None = None,
) -> asyncio.Task[None] | None:
    """Publish ``host.status`` while the Pi's counters can be read; on any other machine, nothing (no samples)."""
    pi = pi if pi is not None else PiMetrics()
    if not pi.available():
        log.info("host.status off: this machine's /proc and /sys counters can't be read")
        return None
    publisher = HostStatusPublisher(
        hub.emit,
        pi,
        backend=link.backend if link is not None else None,
        controller=link.controller if link is not None else None,
        hostd=link.hostd if link is not None else None,
        on_llm_ready=recovery_hook(link, control) if link is not None else None,
    )
    return asyncio.ensure_future(publisher.run(stop))


async def run(args: argparse.Namespace) -> int:
    sock = systemd_socket()
    if sock is None and args.socket is None:
        raise ServiceError("no socket from systemd and no --socket given")
    signer = load_signer(Path(args.credentials_dir) if args.credentials_dir else credentials_dir())
    audit = AuditClient(Path(args.audit_socket))
    hub = EventHub()
    hooks: TextHooks
    backend: LLMBackend
    link: Link | None = None
    if args.backend == "lmstudio":
        if not args.model:
            raise ServiceError("--backend lmstudio needs --model, so starting never waits for the desktop")
        link = await build_link(args, audit, sys.stderr, events=hub)
        backend, hooks = link.backend, LinkTextHooks(link)
        log.info("model link: %s, model %s", link.backend.id(), link.model)
    else:
        backend, hooks = UnlinkedBackend(), UnlinkedHooks(hub)
        log.info("no desktop linked: local answers only")
    allowlists, channel_labels = load_allowlists(Path(args.allowlists))
    state_dir = Path(args.state_dir)
    owner = load_owner_channel(state_dir)
    if owner is not None:
        allowlists = replace(allowlists, discord_owner_id=owner.user_id)
    runtime = core_runtime(
        backend,
        hub,
        audit,
        state_dir,
        persona=args.persona,
        allowlists=allowlists,
        channel_labels=channel_labels,
    )
    control = build_control(
        runtime=runtime,
        backend=backend,
        hooks=hooks,
        hub=hub,
        audit=audit,
        signer=signer,
        peers=KernelPeers(),
        executor_socket=Path(args.executor_socket),
        state_dir=state_dir,
        power=link.controller if link is not None else None,
        power_available=(args.backend == "lmstudio"),
    )
    if args.backend != "lmstudio":
        await hub.emit("state.changed", dict(UNLINKED_STATE))
    if sock is not None:
        await control.start(sock=sock)
    else:
        await control.start(Path(args.socket))
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop.set)
    status = start_host_status(hub, link, stop, control=control)
    retention = asyncio.ensure_future(
        run_retention(runtime.memory, stop, history=runtime.history, learning=runtime.learning)
    )  # PT-12

    async def check_audit() -> AuditStatus:
        return status_from_reply(await audit.status(), now_ms())

    async def publish_audit(payload: dict[str, Any]) -> None:
        await hub.emit("panel.update", payload)

    async def alert_audit(payload: dict[str, Any]) -> None:
        await hub.emit("alert", payload)

    # Egress / audit panel from audit.sock status (services.md 1.11.0); PT-13 on the Pi.
    audit_panel = asyncio.ensure_future(
        AuditPanelPoller(check_audit, publish_audit, clock_ms=now_ms, alert=alert_audit).run()
    )
    await stop.wait()
    await retention
    if status is not None:
        await status
    audit_panel.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await audit_panel
    await control.stop()
    await audit.close()
    return 0


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="python -m atlas.core", description="atlas-core on the Pi")
    # Production choices only: no scripted demo model on the Pi.
    add_link_arguments(
        p, ("none", "lmstudio"), "none: no desktop linked yet (default); lmstudio: the real link (needs --model)"
    )
    p.add_argument("--socket", default=None, help="listen here instead of the socket from systemd (testing)")
    p.add_argument("--credentials-dir", default=None, help="default: $CREDENTIALS_DIRECTORY")
    p.add_argument("--audit-socket", default=str(AUDIT_SOCKET))
    p.add_argument("--executor-socket", default=str(EXECUTOR_SOCKET))
    p.add_argument("--allowlists", default=str(DEFAULT_ALLOWLISTS))
    p.add_argument("--state-dir", default=str(STATE_DIR))
    return p


def main(argv: Sequence[str] | None = None) -> int:
    args = parser().parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(name)s %(levelname)s %(message)s")
    try:
        return asyncio.run(run(args))
    except ServiceError as exc:
        print(f"atlas-core: {exc}", file=sys.stderr)
        return 2
