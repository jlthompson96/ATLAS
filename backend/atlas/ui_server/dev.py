"""Run atlas-core + atlas-ui + the built HUD on this machine, for development.

    python -m atlas.ui_server.dev [--port 8443] [--dir .atlas-dev]
    python -m atlas.ui_server.dev --backend lmstudio --base-url http://<desktop>:1234 --token-file <f> --no-hostd

The default model is scripted (``dev_responder``). ``--backend lmstudio`` takes the same options as
``python -m atlas.core.cli`` (docs/runbooks/llm-link-dev.md): the HUD then talks to the real model, with the
local grammar answering time/date/desktop questions first and the wake flow's progress shown on the orb.

One process, but the two halves talk over a real Unix socket (the control socket) exactly as they will on the
Pi. Everything it creates (throwaway TLS CA, device key, PIN hash for ``0000``, paired-device registry) lives
under ``--dir`` (default ``backend/.atlas-dev``, gitignored). With the scripted model, the panels and host status
are the mock scenarios' baseline samples (weather labelled "Demo data"). With a real model there is no sample host
status (it would say the desktop is asleep while it answers), and sample panels only with ``--demo-panels``. Instead,
on a Mac, ``host.status`` is real: this Mac's own CPU, RAM, temperature and disk writes in the ``pi`` fields
(``atlas.core.macmetrics``, owner's decision 2026-11-28) and the model server's health in ``llm`` (``link`` stays
"down": there is no WireGuard tunnel on the Mac). The orb, transcript, pending actions and approvals are real
atlas-core, and so is the Egress / audit panel: every minute it re-checks the hash chains of the JSONL audit files
under ``--dir``/audit and counts the last day's records and research egress decisions (``jsonl_status``). Its proxy
chip says DOWN because the Mac has no egress proxy.

Real weather (Open-Meteo, atlas-panels' code): ``--weather LAT,LON [--weather-label "Town"]``. The location is saved
in ``--dir`` (``weather.json``, gitignored: the repository is public) and reused on the next start; ``--weather off``
forgets it. The poller runs in this process and publishes through ``check_panel_update("atlas-panels", ...)``, the
check behind the control socket's ``panel.publish`` (the same-user socket can't tell atlas-panels from atlas-ui).

Voice (tap-to-talk, ADR 0003): ``--voice`` starts atlas-voice (Moonshine STT, Piper or Kokoro TTS) as a separate process from
``backend/.venv-voice`` on a private ``voice.sock`` next to ``core.sock``; models come from ``--dir``/models
(``python -m atlas.voice fetch``). Setup: docs/runbooks/voice-dev.md.

Not for deployment: approved writes go through the real in-process ``Executor`` with
``LocalDraftSender``s (E3: JSON under ``--dir``/drafts; nothing leaves the machine), and the
control-socket peer check is the same-user fallback (``SameUserPeers``).
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import io
import ipaddress
import json
import logging
import os
import platform
import re
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

from atlas.audit.status import AuditStatus
from atlas.core.approvals import ApprovalService, DeviceDirectory, ExecutorLink, StepUpRegistry
from atlas.core.audit_panel import AuditPanelPoller
from atlas.core.auditing import JsonlAuditSink, RecordingAuditSink, jsonl_status
from atlas.core.control import (
    ControlServer,
    EventHub,
    PeerAuthenticator,
    SameUserPeers,
    TextHooks,
    check_alert,
    check_panel_update,
    check_peer_items,
)
from atlas.core.discord_channel import load_owner_channel
from atlas.core.fake_llm import ScriptedBackend, Turn, call_turn, demo_responder, text_turn
from atlas.core.hoststatus import HostStatusPublisher
from atlas.core.link import Link, LinkTextHooks, add_link_arguments, build_link, recovery_hook
from atlas.core.macmetrics import MacMetrics
from atlas.core.persona import DEFAULT_PERSONA
from atlas.core.runtime import CoreRuntime, build_runtime
from atlas.core.taint import Source, SourceKind, UntrustedContent
from atlas.executor.approval_record import ApprovalSigner
from atlas.executor.senders import DiscordPoster, FakeSender, GmailSender, LocalDraftSender
from atlas.executor.service import Executor
from atlas.executor.verify import ApprovalVerifier, NonceStore
from atlas.integrations.google.reauth import GoogleServer, ReauthFlows
from atlas.integrations.market import requestset
from atlas.integrations.market.lock_alert import LockedCloseWarner
from atlas.integrations.market.poller import MarketPoller
from atlas.integrations.market.portfolio.__main__ import vault_path
from atlas.integrations.market.portfolio.service import MarketServer, PortfolioService
from atlas.integrations.market.portfolio.vault import Vault
from atlas.integrations.market.twelvedata import Watchlist, fetch_quotes, read_key_file
from atlas.integrations.panels.poller import WeatherPoller
from atlas.integrations.panels.weather import Location
from atlas.llm.interface import LLMBackend, Message, Role, ToolSpec
from atlas.memory.retention import run_retention
from atlas.memory.settings import mac_dev_memory_path
from atlas.policy.engine import Allowlists
from atlas.policy.payloads import normalize_address
from atlas.power.controller import HostPowerController
from atlas.ui_server.app import build_server
from atlas.ui_server.config import UiConfig
from atlas.ui_server.devtls import make_dev_tls
from atlas.ui_server.mock import scenario as sc
from atlas.ui_server.pin import hash_pin
from atlas.uipeer import SameUserPeer
from atlas.voice.link import VoiceClient
from atlas.voice.models import DEFAULT_TTS_VOICE, TTS_VOICES


def portfolio_vault_exists(directory: Path) -> bool:
    return vault_path(directory).is_file()


log = logging.getLogger("atlas.dev")
REPO = Path(__file__).resolve().parents[3]
DEV_PIN = "0000"
DEMO_CONTACT = "dana@example.org"
DEFAULT_SEARX_URL = "http://127.0.0.1:8888"  # contracts/services.md: SearXNG on loopback
RESEARCH_OFF = (
    "Web research is off on this dev server, so nothing was queued. Restart it with "
    "--searx-url http://127.0.0.1:8888 (docs/runbooks/research-dev.md)."
)


def now_ms() -> int:
    return time.time_ns() // 1_000_000


def dev_responder(
    messages: Sequence[Message], tools: Sequence[ToolSpec] | None, schema: Mapping[str, Any] | None
) -> Turn:
    """The CLI's demo model plus two requests that exercise approvals and the research queue."""
    if (
        schema is None
        and messages
        and messages[0].role is Role.SYSTEM
        and "summarize verified web research" in messages[0].content
    ):
        return demo_responder(messages, tools, schema)
    if schema is None:
        last = messages[-1]
        if last.role is Role.TOOL and "pending the user's approval" in last.content:
            return text_turn("I've drafted that email and put it in front of you. Approve it in the pending panel.")
        if last.role is Role.USER:
            text = last.content.lower()
            if ("send" in text or "draft" in text) and ("email" in text or "mail" in text):
                return call_turn(
                    (
                        "propose_action",
                        {
                            "kind": "email.send",
                            "summary": "Email Dana: Saturday works",
                            "to": [DEMO_CONTACT],
                            "subject": "Saturday",
                            "body": ["Saturday at 2pm works for me. See you at the park!"],
                        },
                    )
                )
            if text.startswith("research "):
                return call_turn(("queue_research", {"question": last.content[9:200].strip() or "something"}))
    return demo_responder(messages, tools, schema)


class InProcessExecutorLink:
    """Mac stand-in for ``executor.sock``: JSON round-trip into a real ``Executor`` (Phase 6 first slice)."""

    def __init__(self, executor: Executor) -> None:
        self._executor = executor

    async def submit(self, envelope: dict[str, Any]) -> dict[str, Any]:
        # Deep copy so the verifier cannot be affected by later mutation of the caller's dict.
        result = await self._executor.execute(json.loads(json.dumps(envelope)))
        action_id = (envelope.get("approval") or {}).get("action_id", "?")
        if result.ok:
            log.info("dev executor: executed action %s", action_id)
        else:
            log.warning("dev executor: refused action %s (%s)", action_id, result.code)
        return result.to_json()


@dataclass
class CoreStack:
    hub: EventHub
    runtime: CoreRuntime
    approvals: ApprovalService
    stepups: StepUpRegistry
    devices: DeviceDirectory
    audit: RecordingAuditSink
    control: ControlServer
    exec_audit: RecordingAuditSink
    fake_email: FakeSender | GmailSender
    fake_discord: FakeSender | DiscordPoster


def _google_mailbox_address() -> str | None:
    """The Google account's address for the send allowlist. Never logged or printed."""
    from atlas.integrations.google import api, oauth
    from atlas.integrations.google.keychain import (
        CLIENT_ITEM,
        GRANT_ITEM,
        KeychainStore,
        StoreError,
    )

    try:
        store = KeychainStore()
        client_doc = store.get(CLIENT_ITEM)
        if client_doc is None:
            return None
        client = oauth.Client.from_json(client_doc)
    except (OSError, StoreError, oauth.OAuthError, ValueError, TypeError):
        return None
    # The read grant only: the send grant (gmail.send) can't read the profile, and core-side code never
    # touches it; only GmailSender does (review N7).
    try:
        raw = store.get(GRANT_ITEM)
        if raw is None:
            return None
        grant = oauth.Grant.from_json(raw)
        token, _ = oauth.refresh(client, grant, now_ms())
        return api.mailbox_address(token)
    except (OSError, StoreError, oauth.OAuthError, api.ApiError, ValueError, TypeError):
        return None


def build_mac_executor(
    public_key: Ed25519PublicKey,
    *,
    clock_ms: Callable[[], int],
    nonce_path: Path | str = ":memory:",
    drafts_dir: Path | None = None,
    email_sender: FakeSender | GmailSender | None = None,
    discord_sender: FakeSender | DiscordPoster | None = None,
    exec_audit: RecordingAuditSink | None = None,
    owner_config: Path | None = None,
) -> tuple[
    InProcessExecutorLink,
    RecordingAuditSink,
    FakeSender | GmailSender,
    FakeSender | DiscordPoster,
]:
    """Real verifier + Mac senders (E3 local drafts by default; Gmail / DiscordPoster when injected)."""
    audit = exec_audit or RecordingAuditSink("atlas-executor")
    if email_sender is not None:
        email: FakeSender | GmailSender = email_sender
    elif drafts_dir is not None:  # E3 default
        email = LocalDraftSender("email.send", drafts_dir, clock_ms=clock_ms)
    else:
        email = FakeSender("email.send")
    if discord_sender is not None:
        discord: FakeSender | DiscordPoster = discord_sender
    elif drafts_dir is not None:
        discord = LocalDraftSender("discord.post", drafts_dir, clock_ms=clock_ms)
    else:
        discord = FakeSender("discord.post")
    verifier = ApprovalVerifier(public_key, NonceStore(nonce_path), clock_ms)
    executor = Executor(verifier, audit, {"email.send": email, "discord.post": discord}, owner_config=owner_config)
    return InProcessExecutorLink(executor), audit, email, discord


def dev_memory() -> tuple[str, bool]:
    """SQLite ``:memory:`` and learning on. No database file and no settings file.

    Any machine that runs this dev server, including one linked to the Windows desktop's
    LM Studio, uses this same path.
    """
    return mac_dev_memory_path(), True


def build_core(
    *,
    peers: PeerAuthenticator,
    executor: ExecutorLink | None = None,
    clock_ms: Callable[[], int] = now_ms,
    backend: LLMBackend | None = None,
    hub: EventHub | None = None,
    audit: RecordingAuditSink | None = None,
    text_hooks: TextHooks | None = None,
    demo_mail: bool = True,
    research_gateway: Any | None = None,
    research_unavailable: str | None = None,
    nonce_path: Path | str = ":memory:",
    drafts_dir: Path | None = None,
    email_sender: FakeSender | GmailSender | None = None,
    discord_sender: FakeSender | DiscordPoster | None = None,
    self_address: str | None = None,
    discord_channels: frozenset[str] | None = None,
    channel_labels: dict[str, str] | None = None,
    apply_schedule: Callable[[str, str], None] | None = None,
    persona: str = DEFAULT_PERSONA,
    audit_dir: Path | None = None,
    trail_dir: Path | None = None,
    memory_path: Path | str | None = None,
    auto_extract: bool = True,
    memory_settings_dir: Path | None = None,
) -> CoreStack:
    """atlas-core with the given (default: scripted) model, demo mail (unless real mail is on), a throwaway
    approval key, and (unless ``executor`` is injected) the real in-process executor with Mac senders."""
    hub = hub or EventHub()
    if audit is None:
        # With audit_dir (the dev server), core and executor records are fsynced to disk (review N2).
        audit = (
            JsonlAuditSink("atlas-core", audit_dir, clock_ms=clock_ms)
            if audit_dir
            else RecordingAuditSink("atlas-core")
        )
    recipients = {DEMO_CONTACT}
    if self_address:
        recipients.add(normalize_address(self_address))
    channels = discord_channels or frozenset()
    settings_dir = memory_settings_dir
    if settings_dir is None and memory_path is not None and str(memory_path) != ":memory:":
        settings_dir = Path(memory_path).parent
    owner = load_owner_channel(settings_dir)
    runtime = build_runtime(
        backend or ScriptedBackend(responder=dev_responder),
        audit=audit,
        events=hub,
        clock_ms=clock_ms,
        allowlists=Allowlists(
            recipients=frozenset(recipients),
            self_address=normalize_address(self_address) if self_address else None,
            discord_channels=channels,
            discord_owner_id=None if owner is None else owner.user_id,
        ),
        contacts={DEMO_CONTACT: "Dana"},
        channel_labels=channel_labels or {},
        research_gateway=research_gateway,
        research_unavailable=research_unavailable,
        persona=persona,
        trail_dir=trail_dir,
        memory_path=memory_path if memory_path is not None else ":memory:",
    )
    t0 = clock_ms()
    if demo_mail:
        runtime.index.add(
            UntrustedContent(
                b"Hi! Saturday works for me. How about 2pm at the park?",
                source=Source(SourceKind.EMAIL, "gmail:msg/demo1", t0 - 60_000),
                sender=f"Dana <{DEMO_CONTACT}>",
                subject="Re: Saturday plans?",
            )
        )
    devices, stepups = DeviceDirectory(), StepUpRegistry(clock_ms)
    key = Ed25519PrivateKey.generate()
    approvals = ApprovalService(
        runtime.pending,
        devices,
        stepups,
        ApprovalSigner(key),
        audit,
        hub,
        clock_ms,
        apply_schedule=apply_schedule,
    )
    link: ExecutorLink
    exec_audit: RecordingAuditSink
    fake_email: FakeSender | GmailSender
    fake_discord: FakeSender | DiscordPoster
    if executor is None:
        link, exec_audit, fake_email, fake_discord = build_mac_executor(
            key.public_key(),
            exec_audit=JsonlAuditSink("atlas-executor", audit_dir, clock_ms=clock_ms) if audit_dir else None,
            clock_ms=clock_ms,
            nonce_path=nonce_path,
            drafts_dir=drafts_dir,
            email_sender=email_sender,
            discord_sender=discord_sender,
            owner_config=settings_dir,
        )
    else:
        # Tests inject InstantExecutor (or a custom link); CoreStack still exposes empty FakeSenders.
        link = executor
        exec_audit = RecordingAuditSink("atlas-executor")
        fake_email, fake_discord = FakeSender("email.send"), FakeSender("discord.post")
    control = ControlServer(
        hub=hub,
        orchestrator=runtime.orchestrator,
        store=runtime.store,
        pending=runtime.pending,
        approvals=approvals,
        stepups=stepups,
        devices=devices,
        executor=link,
        peers=peers,
        clock_ms=clock_ms,
        text_hooks=text_hooks,
        research=runtime.research,
        auto_extract=auto_extract,
        llm=runtime.orchestrator.backend,  # episode notes, only once the model is already up (never a wake)
        jobs=runtime.jobs,
        memory_settings_dir=memory_settings_dir
        if memory_settings_dir is not None
        else (None if memory_path is None or str(memory_path) == ":memory:" else Path(memory_path).parent),
    )
    return CoreStack(hub, runtime, approvals, stepups, devices, audit, control, exec_audit, fake_email, fake_discord)


async def _idle_sleep_loop(controller: HostPowerController) -> None:
    while True:
        await asyncio.sleep(30)
        answer = await controller.maybe_sleep()
        if answer is not None:
            log.info("idle sleep: %s", type(answer).__name__)


_DNS_LABEL = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?")


def bonjour_name() -> str | None:
    """The name this machine answers to as ``<name>.local``, or None if it has no usable one.

    On macOS that is the Local Hostname (System Settings > General > Sharing), which is often not the hostname:
    ``gethostname()`` can be anything DHCP or ``scutil --set HostName`` gave it, and that doesn't resolve as .local.
    """
    name = ""
    if sys.platform == "darwin":
        with contextlib.suppress(OSError, subprocess.SubprocessError):
            name = subprocess.run(
                ["/usr/sbin/scutil", "--get", "LocalHostName"], capture_output=True, text=True, timeout=5, check=True
            ).stdout.strip()
    if not name:
        name = socket.gethostname().split(".")[0]
    return name.lower() if _DNS_LABEL.fullmatch(name) else None


# RFC 1918 only. (``is_private`` also accepts documentation, benchmarking and other special ranges.)
_HOME_NETWORKS = tuple(ipaddress.ip_network(n) for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))


def lan_identity() -> tuple[str, ...] | None:
    """(this Mac's LAN IPv4 address, then its ``<name>.local`` if it has one), or None without an RFC 1918 address.

    The UDP "connect" sends nothing; it only asks the OS which local address would route outward.
    """
    with contextlib.suppress(OSError), socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.connect(("192.0.2.1", 9))  # TEST-NET-1: never contacted
        ip = s.getsockname()[0]
        if any(ipaddress.ip_address(ip) in net for net in _HOME_NETWORKS):
            name = bonjour_name()
            return (ip, f"{name}.local") if name else (ip,)
    return None


def ensure_dev_files(directory: Path, lan: Sequence[str] | None = None) -> tuple[Path, Path, bytes, str]:
    """``lan``: also serve the HUD on the home network (``--lan``), with its own certificate in ``tls-lan/``."""
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    if lan is None:
        _, cert, tls_key = make_dev_tls(directory / "tls")
    else:
        _, cert, tls_key = make_dev_tls(directory / "tls-lan", names=lan)
    key_file, pin_file = directory / "device-token-key", directory / "stepup-pin-hash"
    if not key_file.exists():
        fd = os.open(key_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(os.urandom(32))
    if not pin_file.exists():
        pin_file.write_text(hash_pin(DEV_PIN), encoding="utf-8")
        pin_file.chmod(0o600)
    return cert, tls_key, key_file.read_bytes(), pin_file.read_text(encoding="utf-8").strip()


DEMO_LABEL = "Demo data"


def demo_frames(*, real_model: bool, demo_panels: bool | None) -> list[tuple[str, dict[str, Any]]]:
    """The sample ``host.status`` and ``panel.update`` frames to show, from the mock baseline.

    Samples are never passed off as real (found 2026-11-25: with LM Studio answering, the sample said the desktop
    was asleep). With a real model the sample host status is never sent, and the sample panels only on request
    (``demo_panels``; by default only with the scripted model). The sample weather is labelled. The sample
    Egress / audit panel is never sent: the dev server always publishes the real one (``AuditPanelPoller``).
    """
    show_panels = (not real_model) if demo_panels is None else demo_panels
    frames: list[tuple[str, dict[str, Any]]] = []
    for step in sc.load(sc.BASELINE).setup:
        if step.type == "host.status" and not real_model:
            frames.append((step.type, sc.resolve(step.payload, now_ms(), 1.0)))
        elif step.type == "panel.update" and show_panels:
            payload = sc.resolve(step.payload, now_ms(), 1.0)
            if payload["panel_id"] == "egress_audit":
                continue
            if payload["panel_id"] == "weather":
                payload = {**payload, "data": {**payload["data"], "location_label": DEMO_LABEL}}
            frames.append((step.type, payload))
    return frames


WEATHER_FILE = "weather.json"


def weather_location(directory: Path, at: str | None, label: str | None) -> Location | None:
    """``--weather`` (saved for next time), else the saved location, else none. ``off`` forgets it."""
    path = directory / WEATHER_FILE
    if at == "off":
        path.unlink(missing_ok=True)
        return None
    if at is not None:
        location = Location.parse(at, label or "")
        directory.mkdir(parents=True, exist_ok=True)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump({"lat": location.lat, "lon": location.lon, "label": location.label}, f)
        return location
    try:
        saved = json.loads(path.read_text(encoding="utf-8"))
        return Location(float(saved["lat"]), float(saved["lon"]), str(saved.get("label", "")))
    except FileNotFoundError:
        return None
    except (ValueError, KeyError, TypeError):
        print(f"Ignoring an unreadable {path}; pass --weather LAT,LON again.")
        return None


HOST_PROFILE_FILE = "host-profile.json"
MARKET_CACHE_FILE = "market-cache.json"


MARKET_FILE = requestset.MARKET_FILE
DEFAULT_MARKET_KEY = Path.home() / ".atlas-dev" / "twelvedata-key"


def market_watchlist(directory: Path, watch: str | None) -> Watchlist:
    """The index proxies plus ``--market-watch`` (saved for next time), else plus the saved symbols, with this
    install's ``extra`` (decoys and holdings, drawn on first use: ``requestset``, D22)."""
    shown, extra = requestset.load(directory)
    if watch is not None:
        symbols = [s for s in watch.split(",") if s.strip()]
        watchlist = Watchlist.with_indices(symbols, extra)  # validates before anything is saved
        requestset.set_symbols(directory, [e.symbol for e in watchlist.display])
        return watchlist
    return Watchlist.with_indices(shown, extra)


def market_key(path: Path) -> tuple[str | None, str]:
    """(key, note for the console). The note never contains the key."""
    if not path.exists():
        return None, (
            f"Markets: off (no Twelve Data key at {path}). Create one: umask 077 && mkdir -p {path.parent} && "
            f"cat > {path}  (paste the key, Enter, Ctrl-D)"
        )
    if path.stat().st_mode & 0o077:
        return None, f"Markets: off ({path} is readable by others: chmod 600 {path})"
    try:
        return read_key_file(path), ""
    except ValueError as exc:
        return None, f"Markets: off ({exc})"


def with_host_profile(static_dir: Path, dest: Path) -> Path:
    """A copy of the built HUD plus ``host-profile.json`` saying the System panel shows this Mac's figures.

    atlas-ui serves only regular files inside its static directory (no symlinks out of it), so the dev server
    serves a copy from its temporary directory. On the Pi the file never exists and the HUD says "Pi".
    """
    if not (static_dir / "index.html").is_file():
        return static_dir  # nothing to serve either way; the "not built" message was already printed
    shutil.copytree(static_dir, dest)
    (dest / HOST_PROFILE_FILE).write_text('{"machine": "mac"}\n', encoding="utf-8")
    return dest


def mac_host_status(
    hub: EventHub,
    link: Link,
    stop: asyncio.Event,
    voice_sock: Path | None = None,
    control: ControlServer | None = None,
) -> asyncio.Task[None] | None:
    """``host.status`` with this Mac's own figures in the ``pi`` fields (owner's decision 2026-11-28), or None."""
    # platform.system(), not sys.platform: mypy treats sys.platform as a constant and would
    # mark the Mac metrics path unreachable when this file is checked on Linux.
    if platform.system() != "Darwin":
        return None
    try:
        metrics = MacMetrics()
    except OSError:
        return None
    if not metrics.available():
        return None
    publisher = HostStatusPublisher(
        hub.emit,
        metrics,
        backend=link.backend,
        controller=link.controller,
        hostd=link.hostd,
        voice_ok=VoiceClient(voice_sock).ping if voice_sock is not None else None,
        on_llm_ready=recovery_hook(link, control),
    )
    return asyncio.ensure_future(publisher.run(stop))


async def start_voice(args: argparse.Namespace, directory: Path, sock: Path) -> asyncio.subprocess.Process | None:
    """atlas-voice in its own interpreter (onnxruntime needs the voice venv), serving ``sock``. None if not set up."""
    python = Path(args.voice_python)
    models = Path(args.voice_models) if args.voice_models else directory / "models"
    if not await asyncio.to_thread(python.is_file):
        print(f"Voice: off ({python} missing; see docs/runbooks/voice-dev.md).")
        return None
    voice = getattr(args, "tts_voice", DEFAULT_TTS_VOICE)
    proc = await asyncio.create_subprocess_exec(
        str(python),
        "-m",
        "atlas.voice",
        "serve",
        "--models",
        str(models),
        "--socket",
        str(sock),
        "--tts-voice",
        str(voice),
        "--dev-peers",
        cwd=str(REPO / "backend"),
    )
    client = VoiceClient(sock)
    deadline = time.monotonic() + 90
    while time.monotonic() < deadline and proc.returncode is None:
        if await client.ping():
            return proc
        await asyncio.sleep(0.5)
    if proc.returncode is None:
        proc.kill()
    print(
        "Voice: off (atlas-voice did not start; "
        f"`python -m atlas.voice fetch --models {models}` for models, including --tts-voice {voice})."
    )
    return None


def searx_problem(base_url: str, *, timeout_s: float = 3.0) -> str | None:
    """Why the loopback SearXNG at ``base_url`` can't serve research, or None when it answers JSON."""
    import urllib.error
    import urllib.request

    from atlas.egress.gateway import normalize_searx_base_url

    try:
        base = normalize_searx_base_url(base_url)
    except ValueError as exc:
        return str(exc)
    # base is normalize_searx_base_url()'d: http on a loopback address only.
    req = urllib.request.Request(base + "/search?q=atlas&format=json", headers={"Accept": "application/json"})  # noqa: S310
    try:
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:  # noqa: S310
            raw = bytes(resp.read(64 * 1024))
    except urllib.error.HTTPError as exc:
        if exc.code == 403:
            return f"SearXNG at {base} refused JSON (enable search.formats json and set server.limiter false)"
        return f"SearXNG at {base} answered HTTP {exc.code}"
    except (urllib.error.URLError, TimeoutError, OSError):
        return f"SearXNG is not answering at {base}"
    if not raw.lstrip().startswith(b"{"):
        return f"SearXNG at {base} did not return JSON (add json under search.formats)"
    return None


async def run(args: argparse.Namespace) -> int:
    directory = Path(args.dir)
    if args.lan and args.port == 0:
        print("--lan needs a fixed --port: the phone's origin (https://<host>.local:PORT) is allowed before binding.")
        return 2
    lan = lan_identity() if args.lan else None
    if args.lan and lan is None:
        print("--lan: this Mac has no private LAN address right now; serving on localhost only.")
    cert, tls_key, device_key, pin_hash = ensure_dev_files(directory, lan)
    static_dir = Path(args.static_dir)
    if not (static_dir / "index.html").is_file():
        print(f"The HUD is not built: run `npm ci --ignore-scripts && npm run build` in {static_dir.parent}")
    # AF_UNIX paths are limited to ~100 bytes and the repo path is usually longer: the socket goes in /tmp.
    sock_dir = Path(tempfile.mkdtemp(prefix="atlas-dev-", dir="/tmp"))
    sock = sock_dir / "core.sock"

    audit_dir = directory / "audit"  # fsynced JSONL, one file per actor and start (review N2)
    hub, audit = EventHub(), JsonlAuditSink("atlas-core", audit_dir, clock_ms=now_ms)
    from atlas.journal import InteractionJournal

    # Activity journal lives under atlas-ui (``server.journal``); appends happen in UiServer._apply
    # so Mac and Pi share one path. Keep the Mac file at ``.atlas-dev/journal`` for the CLI.
    journal = InteractionJournal(directory / "journal")
    discord_notify_note = ""
    if args.discord_notify:
        from atlas.integrations.discord.keychain import POSTER_ITEM
        from atlas.integrations.discord.keychain import KeychainStore as DiscordKeychain
        from atlas.integrations.discord.notify import PendingApprovalNotifier, parse_poster

        poster_store = DiscordKeychain()
        if parse_poster(poster_store.get(POSTER_ITEM)) is None:
            raise SystemExit(
                "--discord-notify needs the poster Keychain item: "
                "`python -m atlas.integrations.discord setup-poster` (phase6-dev.md)."
            )
        hub.subscribe(PendingApprovalNotifier(poster_store).subscriber())
        discord_notify_note = (
            "Discord notify: pending-approval notices via poster bot (`python -m atlas.integrations.discord status`)."
        )
    purged = journal.purge_expired()
    journal_note = f"Journal: {journal.path}" + (f" (purged {purged} old line(s))" if purged else "")
    journal_note += f"\nAudit: {audit_dir}/ (fsynced JSONL; approval, write_ahead and write_result records)"
    research_gateway = None
    research_note = ""
    if args.searx_url and not args.research:
        args.research = True
        print("Note: --searx-url implies --research.")
    if args.research_fake:
        args.research = True
    elif args.research and not args.searx_url:
        # Plain --research means real search on the usual loopback SearXNG, never a silent fake corpus (2026-12-04).
        args.searx_url = DEFAULT_SEARX_URL
        problem = searx_problem(DEFAULT_SEARX_URL)
        if problem is not None:
            raise SystemExit(
                f"--research: {problem}.\n"
                "Start it with `docker compose -f deploy/searxng/docker-compose.yml up -d` "
                "(docs/runbooks/research-dev.md), pass --searx-url for another instance, "
                "or --research-fake for the four-topic demo corpus."
            )
    if args.research:
        from atlas.egress.addresses import local_ipv6_prefixes
        from atlas.egress.gateway import (
            LocalResearchGateway,
            fake_search,
            live_http_fetch_for,
            normalize_searx_base_url,
            searx_search,
        )

        egress_audit = JsonlAuditSink("atlas-egress", audit_dir, clock_ms=now_ms)
        if args.searx_url and not args.research_fake:
            try:
                searx_base = normalize_searx_base_url(args.searx_url)
            except ValueError as exc:
                raise SystemExit(f"--searx-url: {exc}") from exc
            search = searx_search(searx_base)
            # Real hits need a real GET; fake_fetch only knows the demo corpus.
            # The home LAN's global IPv6 prefix looks public: refuse it like any private address.
            prefixes = local_ipv6_prefixes()
            research_fetch = live_http_fetch_for(prefixes)
            research_gateway = LocalResearchGateway(egress_audit, search=search, fetch=research_fetch)
            research_note = f"Research: on (SearXNG {searx_base} + live fetch; kill switch live)."
        else:
            research_gateway = LocalResearchGateway(egress_audit, search=fake_search)
            research_note = (
                "Research: on (FAKE corpus: only solar panels, hiking boots, TTS voices and Saturn; "
                "everything else finds nothing. Use --research for real search)."
            )
    if args.research_overnight and not args.research:
        raise SystemExit("--research-overnight needs --research (or --searx-url).")
    schedule_store = None
    apply_schedule = None
    overnight_note = ""
    if args.research_overnight:
        from atlas.research.overnight import install_schedule_from_approval
        from atlas.research.schedule_store import ScheduleStore

        schedule_store = ScheduleStore(directory / "research-schedules.sqlite3")
        bound_store = schedule_store

        def apply_schedule(payload_canonical: str, action_id: str) -> None:
            install_schedule_from_approval(bound_store, payload_canonical, action_id=action_id, now_ms=now_ms())

        overnight_note = (
            "Overnight research: 01:00-06:00 local; approved research.schedule runs unattended "
            "(wake/sleep when hostd is configured; local digest only)."
        )
    link: Link | None = None
    if args.backend == "lmstudio":
        link = await build_link(args, audit, sys.stdout, events=hub)
        print(f"Using LM Studio at {args.base_url}, model {link.model}.")
    email_sender: FakeSender | GmailSender | None = None
    discord_sender: FakeSender | DiscordPoster | None = None
    google_send_note = ""
    discord_post_note = ""
    discord_channels: frozenset[str] = frozenset()
    channel_labels: dict[str, str] = {}
    self_address: str | None = None
    if args.google_send or args.google:
        self_address = await asyncio.to_thread(_google_mailbox_address)
    if args.google_send:
        from atlas.integrations.google.keychain import CLIENT_ITEM, SEND_GRANT_ITEM, KeychainStore

        store = KeychainStore()
        if store.get(CLIENT_ITEM) is None or store.get(SEND_GRANT_ITEM) is None:
            raise SystemExit(
                "--google-send needs the Keychain send grant: "
                "`python -m atlas.integrations.google authorize-send` (phase6-dev.md)."
            )
        email_sender = GmailSender(store, clock_ms=now_ms)
        google_send_note = "Writes: GmailSender (real gmail.send grant; Approve + PIN still required)."
        if self_address:
            google_send_note += " Your Google mailbox is allowlisted (say “email myself …”)."
        else:
            google_send_note += " Could not resolve your mailbox for the allowlist; use a bare address."
    if args.discord_post:
        from atlas.integrations.discord.keychain import POSTER_ITEM
        from atlas.integrations.discord.keychain import KeychainStore as DiscordKeychain
        from atlas.integrations.discord.notify import parse_poster

        poster_store = DiscordKeychain()
        poster_cfg = parse_poster(poster_store.get(POSTER_ITEM))
        if poster_cfg is None:
            raise SystemExit(
                "--discord-post needs the poster Keychain item: "
                "`python -m atlas.integrations.discord setup-poster` (phase6-dev.md)."
            )
        _token, post_cid, post_label = poster_cfg
        discord_sender = DiscordPoster(poster_store)
        discord_channels = frozenset({post_cid})
        channel_labels = {post_cid: post_label}
        discord_post_note = f"Writes: DiscordPoster to {post_label} only (poster bot; Approve + PIN still required)."
    memory_path, auto_extract = dev_memory()
    core = build_core(
        peers=SameUserPeers(),
        backend=link.backend if link is not None else None,
        hub=hub,
        audit=audit,
        text_hooks=LinkTextHooks(link) if link is not None else None,
        demo_mail=not args.google,  # your real mail replaces the sample "Dana" email
        research_gateway=research_gateway,
        research_unavailable=None if research_gateway is not None else RESEARCH_OFF,
        nonce_path=directory / "executor-nonces.sqlite3",
        drafts_dir=directory / "drafts",
        email_sender=email_sender,
        discord_sender=discord_sender,
        self_address=self_address,
        discord_channels=discord_channels,
        channel_labels=channel_labels,
        apply_schedule=apply_schedule,
        persona=args.persona,
        audit_dir=audit_dir,
        trail_dir=directory / "research-trail",  # events.v1 1.12.0, kept 30 days like on the Pi
        memory_path=memory_path,
        auto_extract=auto_extract,
    )
    control = core.control
    sleeper = (
        asyncio.ensure_future(_idle_sleep_loop(link.controller))
        if link is not None and link.controller is not None and args.idle_sleep
        else None
    )
    await control.start(sock)
    voice_sock = sock_dir / "voice.sock"
    voice = await start_voice(args, directory, voice_sock) if args.voice else None
    location = weather_location(directory, args.weather, args.weather_label)
    key, market_note = (
        (None, "Markets: off (--no-markets).") if args.no_markets else market_key(Path(args.market_key_file))
    )
    frames = demo_frames(real_model=link is not None, demo_panels=args.demo_panels)
    for type_, payload in frames:
        if location is not None and type_ == "panel.update" and payload.get("panel_id") == "weather":
            continue  # real weather replaces the sample
        if key is not None and type_ == "panel.update" and payload.get("panel_id") == "markets":
            continue  # so do real markets
        if args.google and type_ == "panel.update" and payload.get("panel_id") in ("email", "calendar"):
            continue  # and real mail and calendar
        if args.discord and type_ == "panel.update" and payload.get("panel_id") == "discord":
            continue  # and real Discord
        await hub.emit(type_, payload)

    async def publish_weather(payload: dict[str, Any]) -> None:
        await hub.emit("panel.update", check_panel_update("atlas-panels", payload))

    weather = asyncio.ensure_future(WeatherPoller(location, publish_weather).run()) if location is not None else None

    # --- the Egress / audit panel: atlas-core's own, from the dev JSONL chains (PT-13 on the Mac) ---
    async def check_audit() -> AuditStatus:
        return await asyncio.to_thread(jsonl_status, audit_dir, now_ms())

    async def publish_audit(payload: dict[str, Any]) -> None:
        await hub.emit("panel.update", payload)

    async def alert_audit(payload: dict[str, Any]) -> None:
        await hub.emit("alert", payload)

    audit_panel = asyncio.ensure_future(
        AuditPanelPoller(check_audit, publish_audit, clock_ms=now_ms, alert=alert_audit).run()
    )

    # --- atlas-google's reader (read grant only; docs/runbooks/google-dev.md), through the same checks as core.sock ---
    google, google_note, google_server = None, "", None
    if args.google:
        from atlas.integrations.google.keychain import KeychainStore
        from atlas.integrations.google.reader import GoogleReader

        async def publish_google_panel(payload: dict[str, Any]) -> None:
            await hub.emit("panel.update", check_panel_update("atlas-google", payload))

        async def publish_google_items(items: list[dict[str, Any]]) -> None:
            checked = check_peer_items("atlas-google", items)  # all or nothing, as items.publish
            for item in checked:
                core.runtime.index.add(item)

        async def publish_google_alert(alert: dict[str, Any]) -> None:
            await hub.emit("alert", check_alert("atlas-google", alert))  # as alert.publish on core.sock

        google_store = KeychainStore()
        reader = GoogleReader(
            google_store, publish_google_panel, publish_google_items, publish_alert=publish_google_alert
        )
        google = asyncio.ensure_future(reader.run())
        # Reconnect from the HUD (events.v1 1.8.0): google.sock, atlas-ui only. listen=True: a browser on this Mac
        # finishes on its own through the loopback redirect (never on the Pi; services.md 1.8.0).
        google_server = GoogleServer(ReauthFlows(google_store, on_granted=reader.granted, listen=True), SameUserPeer())
        await google_server.start(sock_dir / "google.sock")
        google_note = (
            "Google: read-only Gmail every 2 min, Calendar every 5 min (Keychain grant; "
            "`python -m atlas.integrations.google status`)."
        )

    # --- atlas-discord's reader (reader bot only; docs/runbooks/discord-dev.md) ---
    discord, discord_note = None, ""
    if args.discord:
        from atlas.integrations.discord.keychain import KeychainStore as DiscordKeychain
        from atlas.integrations.discord.reader import DiscordReader

        async def publish_discord_panel(payload: dict[str, Any]) -> None:
            await hub.emit("panel.update", check_panel_update("atlas-discord", payload))

        async def publish_discord_items(items: list[dict[str, Any]]) -> None:
            checked = check_peer_items("atlas-discord", items)  # as items.publish
            for item in checked:
                core.runtime.index.add(item)

        discord_reader = DiscordReader(DiscordKeychain(), publish_discord_panel, publish_discord_items)
        discord = asyncio.ensure_future(discord_reader.run())
        discord_note = (
            "Discord: read-only allowlisted channels every 30 s (Keychain token; "
            "`python -m atlas.integrations.discord status`)."
        )

    async def publish_market(payload: dict[str, Any]) -> None:
        await hub.emit("panel.update", check_panel_update("atlas-market", payload))

    # --- atlas-market's portfolio half: the vault, market.sock (atlas-ui only), valuation on every round ---
    pollers: list[MarketPoller] = []

    def on_holdings(symbols: tuple[str, ...]) -> None:
        for p in pollers:  # holdings join the request set as hidden symbols from the next round on (D22)
            missing = set(symbols) - set(p.watchlist.requested)
            if missing:  # normally none: the import already put them in market.json (D22: no change at unlock)
                log.warning("%d holding(s) were not in the request set; adding them now", len(missing))
                requestset.add_extra(directory, tuple(sorted(missing)))
                p.set_watchlist(p.watchlist.with_extra(tuple(sorted(missing))))

    async def publish_figures(figures: dict[str, Any] | None) -> None:  # = core.sock portfolio.figures
        core.runtime.deps.portfolio.update(figures)

    market_vault = Vault(vault_path(directory))
    portfolio = PortfolioService(
        market_vault,
        publish_market,
        on_holdings=on_holdings,
        publish_figures=publish_figures,
        request_dir=directory,  # market.json: a HUD import adds new holdings (D22)
    )
    await portfolio.start()

    async def publish_lock_alert(alert: dict[str, Any]) -> None:
        await hub.emit("alert", check_alert("atlas-market", alert))  # as alert.publish on core.sock

    lock_alert_task = asyncio.ensure_future(
        LockedCloseWarner(lambda: portfolio.unlocked, lambda: market_vault.exists, publish_lock_alert).run()
    )
    market_server = MarketServer(portfolio, SameUserPeer())
    await market_server.start(sock_dir / "market.sock")
    portfolio_note = (
        "Portfolio: locked; unlock it in the HUD's Portfolio panel."
        if portfolio_vault_exists(directory)
        else f"Portfolio: none yet (python -m atlas.integrations.market.portfolio init --dir {directory}, then import)."
    )

    watchlist = market_watchlist(directory, args.market_watch) if key is not None else None
    markets = None
    if key is not None and watchlist is not None:
        api_key = key

        async def fetch(symbols: tuple[str, ...]) -> bytes:
            return await fetch_quotes(symbols, api_key)

        poller = MarketPoller(
            watchlist,
            fetch,
            publish_market,
            on_quotes=portfolio.on_quotes,
            cache=directory / MARKET_CACHE_FILE,  # a restart reuses the last round instead of spending credits
        )
        pollers.append(poller)
        market_server.set_refresh(poller.refresh_now)
        markets = asyncio.ensure_future(poller.run())
        shown = ", ".join(e.symbol for e in watchlist.display)
        extra = len(watchlist.requested) - len(watchlist.display)
        market_note = (
            f"Markets: Twelve Data for {shown} (+{extra} decoys and holdings, never shown), every 30 min while open."
        )
    stop = asyncio.Event()
    retention = asyncio.ensure_future(
        run_retention(core.runtime.memory, stop, history=core.runtime.history, learning=core.runtime.learning)
    )  # PT-12, as atlas-core
    overnight_task = None
    if schedule_store is not None:
        from atlas.research.overnight import OvernightResearchWorker

        schedules = schedule_store

        async def emit_digest_panel(payload: Mapping[str, Any]) -> None:
            # Digest is core-owned on the Mac overnight path (no atlas-research peer process yet).
            await hub.emit("panel.update", payload)

        async def emit_wake_alert(payload: Mapping[str, Any]) -> None:
            await hub.emit("alert", payload)

        overnight = OvernightResearchWorker(
            schedules,
            core.runtime.research,
            power=link.controller if link is not None else None,
            emit_alert=emit_wake_alert,
            emit_digest_panel=emit_digest_panel,
            jitter_s=0.0,
        )

        def install_approved(payload: str, action_id: str) -> None:
            # Same store the worker reads. install_approved returns the row; the hook returns None.
            overnight.install_approved(payload, action_id=action_id)

        core.approvals.set_schedule_applier(install_approved)
        overnight_task = asyncio.ensure_future(overnight.run(stop))
    digest_task = None
    digest_note = ""
    if args.portfolio_digest:
        if not args.discord_post:
            raise SystemExit("--portfolio-digest needs --discord-post (poster bot + allowlisted channel).")
        from atlas.integrations.market.portfolio.digest_schedule import run_portfolio_digest_loop

        digest_task = asyncio.ensure_future(
            run_portfolio_digest_loop(
                figures=core.runtime.deps.portfolio,
                proposer=core.runtime.proposer,
                allowlists=core.runtime.deps.allowlists,
                channel_labels=channel_labels,
                stop=stop,
            )
        )
        digest_note = (
            "Portfolio digest: weekdays 18:00 America/New_York → pending discord.post "
            "(Approve + PIN; fixed template, no LLM)."
        )
    host_status = (
        mac_host_status(hub, link, stop, voice_sock if voice is not None else None, control=control)
        if link is not None
        else None
    )
    if host_status is not None:
        static_dir = with_host_profile(static_dir, sock_dir / "hud")

    # --- atlas-ui ---
    cfg = UiConfig(
        port=args.port,
        tls_cert=cert,
        tls_key=tls_key,
        device_key=device_key,
        pin_hash=pin_hash,
        state_dir=directory / "state",
        static_dir=static_dir,
        core_socket=sock,
        voice_socket=voice_sock if voice is not None else None,
        market_socket=sock_dir / "market.sock",
        google_socket=sock_dir / "google.sock" if google_server is not None else None,
        hosts=("127.0.0.1", lan[0]) if lan else ("127.0.0.1",),
        extra_origins=tuple(f"https://{name}:{args.port}" for name in lan) if lan else (),
    )
    server = build_server(cfg)
    server.journal = journal
    await server.start()
    await asyncio.wait_for(server.core_connected.wait(), 10)
    if voice is not None and server.voice is not None:
        # Match the TTS voice atlas-voice was started with (Settings can change it later).
        try:
            server.voice.tts_voice = str(getattr(args, "tts_voice", DEFAULT_TTS_VOICE))
        except Exception:
            log.warning("could not apply the startup TTS voice")
    url = f"https://localhost:{server.bound_port}"
    ca_pem = cert.parent / "ca.pem"  # tls/ or, with --lan, tls-lan/ (which localhost then uses too)
    print(f"\nATLAS dev server: {url}")
    if lan is not None:
        urls = " or ".join(f"https://{name}:{server.bound_port}" for name in reversed(lan))
        print(f"On your home network (phone): {urls}  (trust {ca_pem} on the phone first: docs/runbooks/voice-dev.md)")
    print(f"Pairing code (remote device, 10 min, single use): {server.pairing.create('remote')}")
    if args.kiosk_code:
        print(f"Pairing code (kiosk, view-only): {server.pairing.create('kiosk')}")
    print(
        f"Step-up PIN: {DEV_PIN}.  The browser will warn about the dev certificate unless this Mac trusts it:\n"
        f"  security add-trusted-cert -r trustRoot -k ~/Library/Keychains/login.keychain-db {ca_pem}\n"
        "  (then restart the browser; or click Advanced > Proceed). A new certificate needs trusting again."
    )
    if link is None:
        print("Panels and system status: sample data (scripted model).")
    elif any(type_ == "panel.update" for type_, _ in frames):
        print("Panels: sample data (--demo-panels).")
    else:
        print(
            "Panels: none yet except weather and Egress / audit; they need real sources. --demo-panels shows samples."
        )
    if link is not None:
        print(
            "System status: this Mac's own CPU, RAM, temperature and disk writes (in the panel's Pi fields)."
            if host_status is not None
            else "System status: none (this Mac's counters can't be read)."
        )
    if location is not None:
        lat, lon = location.rounded
        print(f"Weather: Open-Meteo for {location.label or 'your location'} ({lat:.1f}, {lon:.1f}), every 30 min.")
    print(market_note)
    print(portfolio_note)
    if google_note:
        print(google_note)
    if discord_note:
        print(discord_note)
    if discord_notify_note:
        print(discord_notify_note)
    if research_note:
        print(research_note)
    if overnight_note:
        print(overnight_note)
    print(journal_note)
    print(
        f"Memory: {memory_path} for this process"
        + ("" if auto_extract else " (learning off)")
        + ". Nothing is written under .atlas-dev."
    )
    print(
        "  Egress / audit panel: re-checks those chains every minute (an edited record shows CHAIN BROKEN). "
        "EGRESS PROXY shows DOWN: the Mac has no egress proxy."
    )
    print("  Re-read later: .venv/bin/python -m atlas.journal show")
    if google_send_note:
        print(google_send_note)
    if discord_post_note:
        print(discord_post_note)
    if digest_note:
        print(digest_note)
    if not google_send_note and not discord_post_note:
        print(
            f"Writes: real Executor + local drafts under {directory / 'drafts'} "
            "(verify / nonce / write_ahead; nothing leaves this Mac; phase6-dev.md)."
        )
    elif not google_send_note or not discord_post_note:
        print(f"Other writes: local drafts under {directory / 'drafts'} (nothing else leaves this Mac; phase6-dev.md).")
    if args.persona != "plain":
        print(
            f"Note: with the {args.persona!r} voice the model rarely turns 'email …' or 'post …' into an approval "
            "card (tests/redteam/results/RT-2026-12-04.md). For the Phase 6 trial, run with --persona plain."
        )
    if voice is not None:
        voice_id = getattr(args, "tts_voice", DEFAULT_TTS_VOICE)
        print(f"Voice: on (TTS {voice_id}). Press the mic button (or hold Space) and speak; ATLAS answers out loud.")
    print(
        "Try: 'what time is it', 'check my email', 'send an email to Dana', 'research solar panels'. Ctrl-C to stop.\n"
    )

    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop.set)
    await stop.wait()
    for task in (
        sleeper,
        weather,
        audit_panel,
        host_status,
        markets,
        lock_alert_task,
        google,
        discord,
        retention,
        digest_task,
        overnight_task,
    ):
        if task is not None:
            task.cancel()
    await server.stop()
    await market_server.stop()
    if google_server is not None:
        await google_server.stop()
    await control.stop()
    if voice is not None and voice.returncode is None:
        voice.terminate()
        await voice.wait()
    shutil.rmtree(sock_dir, ignore_errors=True)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--port", type=int, default=8443)
    parser.add_argument("--dir", default=str(REPO / "backend" / ".atlas-dev"))
    parser.add_argument("--static-dir", default=str(REPO / "frontend" / "hud" / "dist"))
    parser.add_argument("--kiosk-code", action="store_true", help="also print a pairing code for a kiosk device")
    parser.add_argument(
        "--demo-panels",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="show the mock's sample panels (default: only with the scripted model; never sample host status "
        "with a real model)",
    )
    parser.add_argument(
        "--weather",
        metavar="LAT,LON",
        help="real weather from Open-Meteo for this location (rounded to 0.1°; saved in --dir); 'off' forgets it",
    )
    parser.add_argument("--weather-label", help="place name shown on the weather panel (at most 40 characters)")
    parser.add_argument(
        "--market-watch",
        metavar="SYMS",
        help="tickers to show after the index ETFs, comma-separated (saved in --dir); decoys are added automatically",
    )
    parser.add_argument(
        "--market-key-file",
        default=str(DEFAULT_MARKET_KEY),
        help="file holding the Twelve Data API key (mode 600, outside the repository)",
    )
    parser.add_argument("--no-markets", action="store_true", help="don't fetch market data this run")
    parser.add_argument(
        "--voice", action="store_true", help="tap-to-talk: run atlas-voice (docs/runbooks/voice-dev.md)"
    )
    parser.add_argument(
        "--tts-voice",
        default=DEFAULT_TTS_VOICE,
        choices=tuple(TTS_VOICES),
        help=(
            "TTS voice when --voice is on. Piper: lessac/alan. Kokoro butler blends: "
            "jarvis-deep (heaviest), jarvis-prime, jarvis-classic. Stock Kokoro British: "
            "bm_lewis/bm_george/bm_fable. Open models only — not a Marvel/Bettany clone."
        ),
    )
    parser.add_argument(
        "--google", action="store_true", help="read-only Gmail + Calendar from the Keychain grant (google-dev.md)"
    )
    parser.add_argument(
        "--google-send",
        action="store_true",
        help="E4: send approved email.send via Gmail (separate Keychain send grant; phase6-dev.md)",
    )
    parser.add_argument(
        "--discord",
        action="store_true",
        help="read-only Discord from the Keychain reader bot (discord-dev.md)",
    )
    parser.add_argument(
        "--discord-notify",
        action="store_true",
        help="post a short Discord notice when an action needs HUD approval (poster bot; phase6-dev.md)",
    )
    parser.add_argument(
        "--discord-post",
        action="store_true",
        help="send approved discord.post via poster bot to the setup-poster channel (phase6-dev.md)",
    )
    parser.add_argument(
        "--portfolio-digest",
        action="store_true",
        help=(
            "weekdays at 18:00 America/New_York, auto-propose a fixed-structure portfolio Discord post "
            "(needs --discord-post; still Approve + PIN; phase6-dev.md)"
        ),
    )
    parser.add_argument(
        "--research",
        action="store_true",
        help=(
            "run interactive research with real search: SearXNG on http://127.0.0.1:8888 unless --searx-url "
            "says otherwise; refuses to start if it is not answering (research-dev.md)"
        ),
    )
    parser.add_argument(
        "--research-fake",
        action="store_true",
        help="research against the four-topic demo corpus instead (no network; tests and demos)",
    )
    parser.add_argument(
        "--research-overnight",
        action="store_true",
        help=(
            "Phase 5: run approved research.schedule jobs in the 01:00-06:00 local window "
            "(needs --research; wake/sleep when hostd is configured; research-dev.md)"
        ),
    )
    parser.add_argument(
        "--searx-url",
        default=None,
        help=(
            "private SearXNG base URL on loopback (e.g. http://127.0.0.1:8888); "
            "implies --research, enables live page fetch"
        ),
    )
    parser.add_argument(
        "--lan", action="store_true", help="also serve on this Mac's home-network address, for a phone (voice-dev.md)"
    )
    parser.add_argument("--voice-python", default=str(REPO / "backend" / ".venv-voice" / "bin" / "python"))
    parser.add_argument("--voice-models", default=None, help="default: DIR/models")
    add_link_arguments(parser)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if isinstance(sys.stdout, io.TextIOWrapper):
        sys.stdout.reconfigure(line_buffering=True)  # the URL and pairing code show up even when piped
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    return asyncio.run(run(args))


if __name__ == "__main__":
    raise SystemExit(main())
