"""The atlas-ui server: static HUD over HTTPS, ``/ws/events`` over WSS, device pairing.

Security model (PLAN.md sections 4.5, 5.1, threat T7):

* TLS only (certificate from the ATLAS local CA, key from a systemd credential).
* Every HTTP response carries the security headers in ``security.py`` (CSP ``default-src 'self'`` and more).
* The ``Host`` header must name this server and, for the WebSocket and pairing, the ``Origin`` must be one of
  the configured origins (cross-site WebSocket hijacking, DNS rebinding).
* Everything except the pairing page needs a valid device-token cookie; the WebSocket upgrade is refused
  without one (401) before any frame is exchanged.
* ``/api/pair`` redeems a one-time code (header ``X-Atlas-Pairing-Code``; it is a GET because the websockets
  HTTP parser only reads GET requests, and a custom header cannot be sent cross-origin without a CORS
  preflight that this server never answers). Failures are rate limited per client address and globally.
* ``/api/journal`` returns recent interaction-journal rows as JSON for the Settings Activity tab
  (under the unit's state dir on the Pi, or ``.atlas-dev/journal`` on the Mac).
* ``/api/tts-voice`` lists / switches TTS voices for the Settings dropdown (``?set=jarvis-prime``).
* ``/api/speak-replies`` toggles speaking typed chat replies (``?set=on|off``).
  Same device-token cookie; remote (can_approve) only; not part of events.v1.
* ``/api/pin`` stores the mail or calendar resource the next spoken turn is about
  (``?set=gmail:msg/…`` or ``gcal:event/h…``; empty ``set`` clears). Same cookie; refused in privacy mode;
  not part of events.v1 (proposal 2026-12-23-hud-pin).

atlas-ui holds no secrets about the world: it relays to atlas-core over the control socket.
"""

from __future__ import annotations

import asyncio
import contextlib
import email.utils
import json
import logging
import mimetypes
import secrets
import ssl
from collections.abc import Callable
from dataclasses import dataclass, field
from http import HTTPStatus
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final
from urllib.parse import parse_qs, urlsplit

if TYPE_CHECKING:
    from atlas.journal import InteractionJournal

from websockets.asyncio.server import Server, ServerConnection, serve
from websockets.datastructures import Headers
from websockets.exceptions import ConnectionClosed
from websockets.http11 import Request, Response

from atlas.core.control_client import ControlClient, ControlError
from atlas.integrations.google.link import GoogleClient
from atlas.integrations.market.portfolio.link import MarketClient
from atlas.ui_server.config import UiConfig
from atlas.ui_server.devices import (
    MAX_DEVICES,
    Device,
    DeviceRegistry,
    PairingStore,
    set_cookie_header,
)
from atlas.ui_server.model import CORE_OFFLINE_STATE, Model
from atlas.ui_server.pin import PinVerifier
from atlas.ui_server.protocol import Contract, now_ms
from atlas.ui_server.security import (
    SECURITY_HEADERS,
    FailureLimiter,
    default_origins,
    host_allowed,
    origin_allowed,
    same_origin_request,
)
from atlas.ui_server.session import Session
from atlas.ui_server.voice import VoiceDesk
from atlas.voice.link import VoiceClient

log = logging.getLogger("atlas.ui")
# websockets logs every frame (PINs, step-up tokens, passphrases) at DEBUG. Pin this logger above DEBUG so no
# root-level logging configuration can switch that on.
WS_LOGGER = logging.getLogger("atlas.ui.websockets")
WS_LOGGER.setLevel(logging.WARNING)
Json = dict[str, Any]

WS_PATH: Final = "/ws/events"
PAIR_PATH: Final = "/api/pair"
VOICE_PROBE_EVERY_S: Final = 5.0  # atlas-ui owns voice.sock; core's host.status.voice stays unavailable on the Pi
JOURNAL_PATH: Final = "/api/journal"
SPEAK_REPLIES_PATH: Final = "/api/speak-replies"
TTS_VOICE_PATH: Final = "/api/tts-voice"
PIN_PATH: Final = "/api/pin"
PAIR_HEADER: Final = "x-atlas-pairing-code"
WEB_DIR: Final = Path(__file__).resolve().parent / "web"
PUBLIC_FILES: Final = {"/pair": "pair.html", "/pair.js": "pair.js", "/pair.css": "pair.css"}
MAX_WS_BYTES: Final = 256 * 1024
TICK_S: Final = 5.0
PAIR_CREATES: Final = 3  # per device per 10 minutes (events.v1 1.10.0 PairingCreate)
PAIR_CREATE_WINDOW_S: Final = 600.0
SESSION_QUEUE: Final = 1000
SERVER_VERSION: Final = "atlas-ui-0.1"
JOURNAL_MAX_LIMIT: Final = 200

mimetypes.add_type("text/javascript", ".js")
mimetypes.add_type("font/woff2", ".woff2")
mimetypes.add_type("image/svg+xml", ".svg")


def _response(
    status: HTTPStatus,
    body: bytes = b"",
    content_type: str = "text/plain; charset=utf-8",
    extra: dict[str, str] | None = None,
) -> Response:
    headers = Headers()
    headers["Content-Type"] = content_type
    headers["Content-Length"] = str(len(body))
    headers["Connection"] = "close"
    headers["Date"] = email.utils.formatdate(usegmt=True)
    headers["Cache-Control"] = "no-store"
    for key, value in SECURITY_HEADERS.items():
        headers[key] = value
    for key, value in (extra or {}).items():
        if key in headers:
            del headers[key]
        headers[key] = value
    return Response(status.value, status.phrase, headers, body)


def _text(status: HTTPStatus, message: str) -> Response:
    return _response(status, (message + "\n").encode())


@dataclass
class _SessionSlot:
    session: Session
    queue: asyncio.Queue[tuple[str, Json, int] | None]
    ws: ServerConnection


@dataclass
class UiServer:
    cfg: UiConfig
    registry: DeviceRegistry
    pairing: PairingStore
    pin: PinVerifier
    contract: Contract = field(default_factory=Contract.load)
    pair_limiter: FailureLimiter = field(default_factory=lambda: FailureLimiter(5, 300, 300))
    pair_global: FailureLimiter = field(default_factory=lambda: FailureLimiter(20, 300, 300))
    model: Model = field(default_factory=Model)
    version: int = 0
    server_version: str = SERVER_VERSION
    boot_id: str = field(default_factory=lambda: "boot-" + secrets.token_hex(6))

    def __post_init__(self) -> None:
        self._slots: dict[int, _SessionSlot] = {}
        self._pair_creates: dict[str, list[float]] = {}  # device id -> monotonic times of its pairing.create
        self.hud_pins: dict[str, str] = {}  # device id -> pinned mail/calendar resource id
        self._core: ControlClient | None = None
        self._core_task: asyncio.Task[None] | None = None
        self._voice_probe_task: asyncio.Task[None] | None = None
        self._core_online = False
        self._voice_reachable = False  # True only after a successful ping of voice.sock
        self._closers: set[asyncio.Future[None]] = set()
        self._ever_online = False
        self._privacy_known: set[str] = set()  # device ids announced to core, including failed clears
        self.core_connected = asyncio.Event()
        self._servers: list[Server] = []
        self._layouts_file = self.cfg.state_dir / "layouts.json"
        self._load_layouts()
        self.voice: VoiceDesk | None = None
        # Interaction journal for Settings → Activity. Override or set to None in tests / Mac
        # (Mac keeps ``.atlas-dev/journal`` via the dev runner). Pi: ``StateDirectory``/journal.
        from atlas.journal import InteractionJournal as _InteractionJournal

        self.journal: InteractionJournal | None = _InteractionJournal(self.cfg.state_dir / "journal")
        self.journal.purge_expired()
        if self.cfg.voice_socket is not None:
            self.voice = VoiceDesk(
                VoiceClient(self.cfg.voice_socket),
                core_call=self.core_call,
                deliver=self._deliver_to_device,
                broadcast=self._broadcast_direct,
            )
            self.voice.privacy_on = self.device_privacy_on
            self.voice.pin_for = self.hud_pin_for

    # --- lifecycle ---------------------------------------------------------------------------------

    def ssl_context(self) -> ssl.SSLContext:
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        ctx.load_cert_chain(self.cfg.tls_cert, self.cfg.tls_key)
        return ctx

    async def start(self, *, port: int | None = None, ssl_context: ssl.SSLContext | None = None) -> Server:
        """Start listening (``port=0`` picks a free one, for tests) and connect to atlas-core in the background."""
        tls = ssl_context or self.ssl_context()
        for host in self.cfg.hosts:
            self._servers.append(
                await serve(
                    self._ws_handler,
                    host,
                    self.cfg.port if port is None else port,
                    ssl=tls,
                    process_request=self._process_request,
                    server_header=None,
                    logger=WS_LOGGER,
                    max_size=MAX_WS_BYTES,
                    ping_interval=20,
                    ping_timeout=20,
                )
            )
        self._core_task = asyncio.ensure_future(self._core_loop())
        if self.cfg.voice_socket is not None:
            self._voice_probe_task = asyncio.ensure_future(self._voice_probe_loop())
        return self._servers[0]

    @property
    def origins(self) -> frozenset[str]:
        """Allowed Origins/Hosts, computed from the port actually bound (matters when ``port=0``)."""
        return default_origins(self.bound_port if self._servers else self.cfg.port, self.cfg.extra_origins)

    @property
    def bound_port(self) -> int:
        assert self._servers  # noqa: S101 - after start()
        return int(next(iter(self._servers[0].sockets)).getsockname()[1])

    async def stop(self) -> None:
        if self.voice is not None:
            await self.voice.close()
        for task in (self._voice_probe_task, self._core_task):
            if task is not None:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
        if self._core is not None:
            await self._core.close()
        for server in self._servers:
            server.close()
            await server.wait_closed()

    # --- HTTP --------------------------------------------------------------------------------------

    def _process_request(self, connection: ServerConnection, request: Request) -> Response | None:
        origins = self.origins
        headers = request.headers
        if not host_allowed(headers.get("Host"), origins):
            return _text(HTTPStatus.MISDIRECTED_REQUEST, "Unknown host")
        path = urlsplit(request.path).path
        if path == WS_PATH:
            return self._check_ws(connection, request)
        if path == PAIR_PATH:
            return self._pair(connection, request)
        if path in PUBLIC_FILES:
            return self._file(WEB_DIR / PUBLIC_FILES[path], immutable=False)
        device = self.registry.authenticate_cookie(headers.get("Cookie"))
        if device is None:
            if "text/html" in (headers.get("Accept") or "") or path == "/":
                return _response(HTTPStatus.FOUND, extra={"Location": "/pair"})
            return _text(HTTPStatus.UNAUTHORIZED, "Not paired")
        if path == JOURNAL_PATH:
            return self._journal(request, device)
        if path == TTS_VOICE_PATH:
            return self._tts_voice(request, device)
        if path == SPEAK_REPLIES_PATH:
            return self._speak_replies(request, device)
        if path == PIN_PATH:
            return self._hud_pin(request, device)
        return self._static(path)

    def _journal(self, request: Request, device: Device) -> Response:
        """JSON feed of the interaction journal (paired remote device; not in events.v1)."""
        from atlas.journal.store import JOURNALED

        if not device.can_approve:
            return _text(HTTPStatus.FORBIDDEN, "Remote device required")
        if any(
            slot.session.device.device_id == device.device_id and slot.session.privacy.get("on")
            for slot in self._slots.values()
        ):
            # The HUD hides the Activity tab in privacy mode; the server refuses too (review F1).
            return _text(HTTPStatus.FORBIDDEN, "Privacy mode is on")
        if self.journal is None:
            return _text(HTTPStatus.NOT_FOUND, "Journal not available")
        qs = parse_qs(urlsplit(request.path).query)
        try:
            limit = int((qs.get("limit") or ["100"])[0])
        except ValueError:
            return _text(HTTPStatus.BAD_REQUEST, "Bad limit")
        limit = max(1, min(JOURNAL_MAX_LIMIT, limit))
        raw_types = qs.get("type") or []
        types: frozenset[str] | None = None
        if raw_types:
            bad = [t for t in raw_types if t not in JOURNALED]
            if bad:
                return _text(HTTPStatus.BAD_REQUEST, f"Unknown type: {bad[0]}")
            types = frozenset(raw_types)
        # PR-N8: file read off the event-loop thread (api_rows scans journal files).
        from concurrent.futures import ThreadPoolExecutor

        journal = self.journal
        with ThreadPoolExecutor(max_workers=1) as pool:
            entries = pool.submit(journal.api_rows, limit=limit, types=types).result(timeout=10)
        body = json.dumps(
            {"ok": True, "entries": entries},
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode("utf-8")
        return _response(HTTPStatus.OK, body, "application/json; charset=utf-8")

    def _tts_voice(self, request: Request, device: Device) -> Response:
        """List / switch TTS voices for the Settings dropdown (not in events.v1)."""
        from atlas.voice.models import ModelError

        if not device.can_approve:
            return _text(HTTPStatus.FORBIDDEN, "Remote device required")
        if self.voice is None:
            return _text(HTTPStatus.NOT_FOUND, "Voice not available")
        qs = parse_qs(urlsplit(request.path).query)
        raw_set = qs.get("set")
        set_to = raw_set[0] if raw_set else None
        if set_to is not None:
            try:
                self.voice.set_tts_voice(set_to)
            except ModelError as exc:
                return _text(HTTPStatus.BAD_REQUEST, str(exc))
            except RuntimeError:
                return _text(HTTPStatus.SERVICE_UNAVAILABLE, "Voice not ready")
        body = json.dumps(
            {"ok": True, "current": self.voice.tts_voice, "voices": self.voice.voice_catalog()},
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode("utf-8")
        return _response(HTTPStatus.OK, body, "application/json; charset=utf-8")

    def _speak_replies(self, request: Request, device: Device) -> Response:
        """Toggle speaking typed chat replies (Settings; not in events.v1)."""
        if not device.can_approve:
            return _text(HTTPStatus.FORBIDDEN, "Remote device required")
        if self.voice is None:
            return _text(HTTPStatus.NOT_FOUND, "Voice not available")
        qs = parse_qs(urlsplit(request.path).query)
        raw_set = qs.get("set")
        set_to = (raw_set[0] if raw_set else "").strip().lower()
        if set_to:
            if set_to not in ("on", "off", "true", "false", "1", "0"):
                return _text(HTTPStatus.BAD_REQUEST, "set must be on or off")
            self.voice.speak_text_replies = set_to in ("on", "true", "1")
        body = json.dumps(
            {"ok": True, "speak_text_replies": self.voice.speak_text_replies},
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode("utf-8")
        return _response(HTTPStatus.OK, body, "application/json; charset=utf-8")

    def hud_pin_for(self, device_id: str) -> str | None:
        if self.device_privacy_on(device_id):
            return None
        return self.hud_pins.get(device_id)

    def clear_hud_pin(self, device_id: str) -> None:
        self.hud_pins.pop(device_id, None)

    def _hud_pin(self, request: Request, device: Device) -> Response:
        """Remember the mail/calendar resource the next spoken turn is about (not in events.v1)."""
        from atlas.core.pin import valid_pin

        if self.device_privacy_on(device.device_id):
            self.clear_hud_pin(device.device_id)
            return _text(HTTPStatus.FORBIDDEN, "Privacy mode is on")
        # keep_blank_values: GET /api/pin?set= is the clear. Default parse_qs drops that blank.
        qs = parse_qs(urlsplit(request.path).query, keep_blank_values=True)
        raw_set = qs.get("set")
        if raw_set is not None:
            set_to = raw_set[0].strip()
            if set_to == "":
                self.clear_hud_pin(device.device_id)
            else:
                pin = valid_pin(set_to)
                if pin is None:
                    return _text(HTTPStatus.BAD_REQUEST, "Unknown pin")
                self.hud_pins[device.device_id] = pin
        body = json.dumps(
            {"ok": True, "pin": self.hud_pins.get(device.device_id)},
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode("utf-8")
        return _response(HTTPStatus.OK, body, "application/json; charset=utf-8")

    def _check_ws(self, connection: ServerConnection, request: Request) -> Response | None:
        headers = request.headers
        if (headers.get("Upgrade") or "").lower() != "websocket":
            return _text(HTTPStatus.UPGRADE_REQUIRED, "Use a WebSocket")
        if not origin_allowed(headers.get("Origin"), self.origins):
            log.warning("refused WebSocket from %s: bad Origin", connection.remote_address)
            return _text(HTTPStatus.FORBIDDEN, "Origin not allowed")
        if self.registry.authenticate_cookie(headers.get("Cookie")) is None:
            return _text(HTTPStatus.UNAUTHORIZED, "Not paired")
        if len(self._slots) >= self.cfg.max_connections:
            return _text(HTTPStatus.SERVICE_UNAVAILABLE, "Too many connections")
        return None

    def _pair(self, connection: ServerConnection, request: Request) -> Response:
        headers = request.headers
        # The pairing page's fetch is a same-origin GET, which browsers send without an Origin (found with the Pi
        # kiosk in the ARM64 VM: every browser pairing was refused): see same_origin_request.
        if not same_origin_request(headers.get("Origin"), headers.get("Sec-Fetch-Site"), self.origins):
            return _text(HTTPStatus.FORBIDDEN, "Origin not allowed")
        code = headers.get(PAIR_HEADER)
        if code is None:
            return _text(HTTPStatus.BAD_REQUEST, "Missing pairing code")
        peer = connection.remote_address
        key = str(peer[0]) if peer else "?"
        if self.pair_limiter.locked(key) or self.pair_global.locked("*"):
            return _text(HTTPStatus.TOO_MANY_REQUESTS, "Too many attempts")
        used = self.pairing.redeem_entry(code)
        if used is not None and used.by is not None and not self.registry.is_live(used.by):
            # Made in the HUD by a device revoked since (a race with the CLI's revoke, or the seconds before its
            # connection closed): a revoked device's codes never let anyone in (review F1). Same answer as a bad code.
            log.warning("refused a pairing code made by revoked %s", used.by)
            return _text(HTTPStatus.UNAUTHORIZED, "Wrong or expired code")
        if used is None:
            self.pair_limiter.failure(key)
            self.pair_global.failure("*")
            log.warning("pairing failed from %s", key)
            return _text(HTTPStatus.UNAUTHORIZED, "Wrong or expired code")
        try:
            device, token = self.registry.add(used.role, used.name)
        except OverflowError:
            return _text(HTTPStatus.CONFLICT, "Too many paired devices")
        self.pair_limiter.success(key)
        log.info("paired %s as %s (code %s)", device.device_id, used.role, used.code_id or "from the CLI")
        if used.by is not None and used.code_id is not None:
            self._spawn(self._tell_redeemed(used.by, used.code_id, device))
        body = json.dumps({"ok": True, "role": used.role}).encode()
        return _response(HTTPStatus.OK, body, "application/json", {"Set-Cookie": set_cookie_header(token)})

    def _static(self, path: str) -> Response:
        root = self.cfg.static_dir
        rel = path.lstrip("/") or "index.html"
        target = (root / rel).resolve()
        if not target.is_relative_to(root.resolve()) or any(part.startswith(".") for part in Path(rel).parts):
            return _text(HTTPStatus.NOT_FOUND, "Not found")
        if target.is_dir():
            target = target / "index.html"
        if not target.is_file():
            if "." in Path(rel).name:  # a missing asset is a 404, not the app shell
                return _text(HTTPStatus.NOT_FOUND, "Not found")
            target = root.resolve() / "index.html"
            if not target.is_file():
                return _text(HTTPStatus.SERVICE_UNAVAILABLE, "The HUD is not built (npm run build in frontend/hud)")
        return self._file(target, immutable="/assets/" in path)

    @staticmethod
    def _file(path: Path, *, immutable: bool) -> Response:
        try:
            body = path.read_bytes()
        except OSError:
            return _text(HTTPStatus.NOT_FOUND, "Not found")
        ctype = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        if ctype.startswith("text/") or ctype in ("application/json", "image/svg+xml"):
            ctype += "; charset=utf-8"
        cache = "private, max-age=31536000, immutable" if immutable else "no-cache"
        return _response(HTTPStatus.OK, body, ctype, {"Cache-Control": cache})

    # --- layouts (the one thing atlas-ui itself persists) -----------------------------------------

    def _load_layouts(self) -> None:
        try:
            saved = json.loads(self._layouts_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if isinstance(saved, dict):
            self.model.layouts.update({k: v for k, v in saved.items() if k in self.model.layouts})

    def save_layouts(self) -> None:
        try:
            self._layouts_file.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            tmp = self._layouts_file.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.model.layouts), encoding="utf-8")
            tmp.chmod(0o600)
            tmp.replace(self._layouts_file)
        except OSError as exc:
            log.warning("could not save layouts: %s", exc.strerror)

    # --- WebSocket ---------------------------------------------------------------------------------

    async def _ws_handler(self, ws: ServerConnection) -> None:
        device = self.registry.authenticate_cookie(ws.request.headers.get("Cookie") if ws.request else None)
        if device is None:
            await ws.close(1008, "not paired")
            return
        session = Session(ws.send, device=device, backend=self, pin=self.pin, contract=self.contract)
        slot = _SessionSlot(session, asyncio.Queue(SESSION_QUEUE), ws)
        key = id(slot)
        self._slots[key] = slot
        log.info("%s (%s) connected", device.device_id, device.role)
        pump = asyncio.ensure_future(self._pump(slot))
        ticker = asyncio.ensure_future(self._tick(slot))
        try:
            await session.snapshot()
            await self.core_call("device.announce", device_id=device.device_id, role=device.role)
            await self.announce_privacy(device.device_id)
            async for raw in ws:
                await session.handle_raw(raw)
        except ConnectionClosed:
            pass
        except Exception as exc:  # one bad connection must not take the server down
            log.error("session %s failed: %s", device.device_id, type(exc).__name__)
            with contextlib.suppress(Exception):
                await ws.close(1011)
        finally:
            self._slots.pop(key, None)
            with contextlib.suppress(Exception):
                await session.closed()
            pump.cancel()
            ticker.cancel()
            await asyncio.gather(pump, ticker, return_exceptions=True)
            await self.announce_privacy(device.device_id)
            log.info("%s disconnected (%d frames sent)", device.device_id, session.frames_sent)

    async def _pump(self, slot: _SessionSlot) -> None:
        while (item := await slot.queue.get()) is not None:
            type_, payload, version = item
            await slot.session.push(type_, payload, version)

    async def _tick(self, slot: _SessionSlot) -> None:
        while True:
            await asyncio.sleep(TICK_S)
            if not self.registry.is_live(slot.session.device.device_id):
                log.info("%s was revoked; closing", slot.session.device.device_id)
                await slot.ws.close(1008, "revoked")
                return
            await slot.session.check_inactivity()

    def _fanout(self, type_: str, payload: Json) -> None:
        for key, slot in list(self._slots.items()):
            try:
                slot.queue.put_nowait((type_, payload, self.version))
            except asyncio.QueueFull:
                log.error("%s is too slow; dropping it", slot.session.device.device_id)
                self._slots.pop(key, None)
                self._closers.add(task := asyncio.ensure_future(slot.ws.close(1013, "slow consumer")))
                task.add_done_callback(self._closers.discard)

    # --- atlas-core link ---------------------------------------------------------------------------

    async def announce_privacy(self, device_id: str) -> None:
        """Tell core whether any live session of this device is in privacy mode."""
        live = any(slot.session.device.device_id == device_id for slot in self._slots.values())
        on = self.device_privacy_on(device_id) if live else False
        reply = await self.core_call("privacy.announce", on=on, device_id=device_id)
        if reply is None or not reply.get("ok"):
            log.warning("privacy announce failed for %s", device_id)
            self._privacy_known.add(device_id)
            return
        if live:
            self._privacy_known.add(device_id)
        else:
            self._privacy_known.discard(device_id)

    async def resync_privacy(self) -> None:
        """Announce every live device, and clear devices that left while core was away."""
        live = {slot.session.device.device_id for slot in self._slots.values()}
        for device_id in sorted(live):
            await self.announce_privacy(device_id)
        for device_id in sorted(self._privacy_known - live):
            await self.announce_privacy(device_id)

    async def core_call(self, op: str, **fields: Any) -> Json | None:
        core = self._core
        if core is None or not self._core_online:
            return None
        try:
            return await core.call(op, **fields)
        except ControlError:
            return None

    def _with_voice_status(self, host: Json) -> Json:
        """Fill ``voice`` from atlas-ui's own ping: core can't open voice.sock (services.md)."""
        if self.cfg.voice_socket is None:
            return host
        out = dict(host)
        voice = dict(out.get("voice") or {})
        voice["status"] = "ok" if self._voice_reachable else "unavailable"
        voice.setdefault("wake_word", "off")
        out["voice"] = voice
        return out

    def _publish_host(self, host: Json) -> None:
        patched = self._with_voice_status(host)
        self.model.apply("host.status", patched)
        self.version += 1
        self._fanout("host.status", patched)

    def _apply(self, type_: str, payload: Json) -> None:
        if type_ == "host.status":
            self._publish_host(payload)
        else:
            self.model.apply(type_, payload)
            self.version += 1
            self._fanout(type_, payload)
        if self.voice is not None:
            self.voice.on_core_event(type_, payload)
        if self.journal is not None:
            from atlas.journal.store import JOURNALED

            if type_ in JOURNALED:
                try:
                    self.journal.append(type_, payload)
                except OSError as exc:
                    log.warning("journal append failed: %s", type(exc).__name__)

    async def _voice_probe_loop(self) -> None:
        """Ping voice.sock on a short interval so the HUD badge tracks the real service."""
        assert self.cfg.voice_socket is not None  # noqa: S101 - only started when configured
        client = VoiceClient(self.cfg.voice_socket)
        while True:
            ok = await client.ping()
            if ok != self._voice_reachable:
                self._voice_reachable = ok
                log.info("atlas-voice is %s", "up" if ok else "down")
                self._publish_host(self.model.host)
            try:
                await asyncio.sleep(VOICE_PROBE_EVERY_S)
            except asyncio.CancelledError:
                return

    # --- voice: frames that go around the shared model (they are per turn, not state) ---------------

    def device_is_live(self, device_id: str) -> bool:
        return self.registry.is_live(device_id)

    def device_can_talk(self, device_id: str) -> bool:
        return self.registry.can_talk(device_id)

    def device_privacy_on(self, device_id: str) -> bool:
        """True when any live session of this device is in privacy mode."""
        return any(
            slot.session.device.device_id == device_id and slot.session.privacy.get("on") is True
            for slot in self._slots.values()
        )

    async def portfolio_unlock(self, passphrase: str) -> str | None:
        if self.cfg.market_socket is None:
            return "NOT_AVAILABLE"
        return await MarketClient(self.cfg.market_socket).unlock(passphrase)

    async def portfolio_import_preview(self, csv_text: str) -> tuple[str | None, str | None, Json | None]:
        if self.cfg.market_socket is None:
            return "NOT_AVAILABLE", "There's no portfolio service", None
        return await MarketClient(self.cfg.market_socket).import_preview(csv_text)

    async def portfolio_import_decide(self, import_id: str, decision: str) -> tuple[str | None, str | None]:
        if self.cfg.market_socket is None:
            return "NOT_AVAILABLE", "There's no portfolio service"
        return await MarketClient(self.cfg.market_socket).import_decide(import_id, decision)

    async def portfolio_alert_rule(self, change: Json) -> tuple[str | None, str | None]:
        if self.cfg.market_socket is None:
            return "NOT_AVAILABLE", "There's no portfolio service"
        return await MarketClient(self.cfg.market_socket).alert_rule(change)

    async def markets_refresh(self) -> tuple[str | None, str | None]:
        if self.cfg.market_socket is None:
            return "NOT_AVAILABLE", "There's no market service"
        return await MarketClient(self.cfg.market_socket).markets_refresh()

    async def google_reauth(self, op: str, **fields: Any) -> tuple[str | None, str | None, Json]:
        if self.cfg.google_socket is None:
            return "NOT_AVAILABLE", "Google isn't connected to this ATLAS", {}
        return await GoogleClient(self.cfg.google_socket).call(op, **fields)

    async def health_reauth(self, op: str, **fields: Any) -> tuple[str | None, str | None, Json]:
        if self.cfg.health_socket is None:
            return "NOT_AVAILABLE", "Health isn't connected to this ATLAS", {}
        from atlas.integrations.health.link import HealthClient

        return await HealthClient(self.cfg.health_socket).call(op, **fields)

    # --- devices from the HUD (events.v1 1.10.0) ----------------------------------------------------

    def pairing_create(self, role: str, name: str, by: str) -> tuple[str | None, str | None, Json | None]:
        if not self.registry.is_live(by):
            return "FORBIDDEN_DEVICE", "This device was revoked", None
        now = asyncio.get_running_loop().time()
        recent = [t for t in self._pair_creates.get(by, []) if now - t < PAIR_CREATE_WINDOW_S]
        if len(recent) >= PAIR_CREATES:
            return "RATE_LIMITED", "Too many pairing codes; try again in a few minutes", None
        paired = sum(1 for _, revoked in self.registry.list() if not revoked)
        if paired + self.pairing.waiting() >= MAX_DEVICES:  # every waiting code may become a device (review F3)
            return "DEVICE_LIMIT", f"{MAX_DEVICES} devices are paired; revoke one first", None
        try:
            ticket = self.pairing.issue("kiosk" if role == "kiosk" else "remote", by=by, name=name)
        except OverflowError:
            return "RATE_LIMITED", "Too many codes are waiting; cancel one or let them expire", None
        self._pair_creates[by] = [*recent, now]
        log.info("%s made pairing code %s for a %s device", by, ticket.code_id, ticket.role)  # never the code
        out: Json = {
            "code_id": ticket.code_id,
            "pairing_code": ticket.code,
            "role": ticket.role,
            "expires_at": ticket.expires_at,
        }
        if ticket.name:
            out["device_name"] = ticket.name
        return None, None, out

    def pairing_cancel(self, code_id: str, by: str) -> bool:
        ok = self.pairing.cancel(code_id, by)
        if ok:
            log.info("%s cancelled pairing code %s", by, code_id)
        return ok

    def _device_entry(self, device: Device, asker: str | None) -> Json:
        online = any(slot.session.device.device_id == device.device_id for slot in self._slots.values())
        entry: Json = {
            "device_id": device.device_id,
            "role": device.role,
            "paired_at": device.created_at,
            "online": online,
            "this_device": device.device_id == asker,
        }
        if device.label:
            entry["device_name"] = device.label[:40]
        return entry

    def device_list(self, asker: str) -> list[Json]:
        live = [device for device, revoked in self.registry.list() if not revoked]
        return [self._device_entry(d, asker) for d in sorted(live, key=lambda d: d.created_at)]

    async def device_revoke(self, device_id: str) -> bool:
        if not self.registry.revoke(device_id):
            return False
        cancelled = self.pairing.cancel_by(device_id)  # a revoked device's codes must not outlive it
        log.info("revoked %s from the HUD (%d waiting code(s) cancelled)", device_id, cancelled)
        # All at once: a client that stalls one close handshake must not keep its other connections open (review F1).
        closing = [
            slot.ws.close(1008, "revoked")
            for slot in self._slots.values()
            if slot.session.device.device_id == device_id
        ]
        await asyncio.gather(*closing, return_exceptions=True)
        return True

    async def _tell_redeemed(self, by: str, code_id: str, device: Device) -> None:
        payload = {"code_id": code_id, "device": self._device_entry(device, by)}
        await self._deliver_to_device(by, "pairing.redeemed", payload)

    def _spawn(self, coro: Any) -> None:
        task: asyncio.Future[None] = asyncio.ensure_future(coro)
        self._closers.add(task)
        task.add_done_callback(self._closers.discard)

    async def _deliver_to_device(self, device_id: str, type_: str, payload: Json) -> None:
        for slot in list(self._slots.values()):
            if slot.session.device.device_id == device_id:
                await slot.session.emit(type_, payload)

    async def _broadcast_direct(self, type_: str, payload: Json) -> None:
        for slot in list(self._slots.values()):
            await slot.session.emit(type_, payload)

    async def _core_loop(self) -> None:
        """Stay connected to atlas-core; show ``llm_unreachable`` / CORE_UNREACHABLE while it is away."""
        backoff = 0.25
        while True:
            gate = _EventGate(self._apply)
            client = ControlClient(self.cfg.core_socket, gate.on_event)
            try:
                await client.connect()
                reply = await client.call("subscribe")
                if not reply.get("ok"):
                    raise ControlError("subscribe refused")
                self._core = client
                self.model.load_core_snapshot(reply["snapshot"])
                self.model.host = self._with_voice_status(self.model.host)
                self.version += 1
                self._core_online = True
                gate.open()
                await self._core_came_up()
                backoff = 0.25
                self.core_connected.set()
                await client.closed.wait()
            except (OSError, ControlError):
                pass
            finally:
                await client.close()
            self._core_online = False
            self.core_connected.clear()
            if self._ever_online:
                self._core_went_down()
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, 5.0)

    async def _core_came_up(self) -> None:
        recovered = self._ever_online
        self._ever_online = True
        log.info("connected to atlas-core")
        for slot in list(self._slots.values()):
            await self.core_call(
                "device.announce", device_id=slot.session.device.device_id, role=slot.session.device.role
            )
        await self.resync_privacy()
        for slot in list(self._slots.values()):
            await slot.session.snapshot()
        if recovered:
            self._apply(
                "alert",
                {
                    "alert_id": f"core-{now_ms()}",
                    "level": "info",
                    "code": "CORE_RECOVERED",
                    "message": "ATLAS core is back",
                },
            )

    def _core_went_down(self) -> None:
        log.warning("lost atlas-core")
        self._apply("state.changed", dict(CORE_OFFLINE_STATE))
        self._apply(
            "alert",
            {
                "alert_id": f"core-{now_ms()}",
                "level": "critical",
                "code": "CORE_UNREACHABLE",
                "message": "ATLAS core is offline",
            },
        )


class _EventGate:
    """Holds core events that arrive before the subscribe snapshot is applied, then replays them in order."""

    def __init__(self, apply: Callable[[str, Json], None]) -> None:
        self._apply = apply
        self._backlog: list[tuple[str, Json]] | None = []

    def on_event(self, type_: str, payload: Json) -> None:
        if self._backlog is None:
            self._apply(type_, payload)
        else:
            self._backlog.append((type_, payload))

    def open(self) -> None:
        backlog, self._backlog = self._backlog or [], None
        for type_, payload in backlog:
            self._apply(type_, payload)


def build_server(cfg: UiConfig, *, pin_hasher: Callable[[], Any] | None = None) -> UiServer:
    """Wire the registry, pairing store and PIN verifier from a config."""
    from argon2 import PasswordHasher

    registry = DeviceRegistry(cfg.state_dir, cfg.device_key)
    pairing = PairingStore(cfg.state_dir)
    hasher = pin_hasher() if pin_hasher else PasswordHasher()
    return UiServer(cfg, registry, pairing, PinVerifier(cfg.pin_hash, hasher=hasher))
