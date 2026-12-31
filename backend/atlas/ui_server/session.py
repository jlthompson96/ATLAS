"""One authenticated browser connection to ``/ws/events``.

Transport-agnostic (the server passes a ``send`` coroutine; tests pass a collector). Every outgoing frame
goes through the pipeline the mock server uses: privacy filter -> envelope -> events.v1 validation ->
stream checks -> send. A frame that fails validation is logged and dropped, never sent; a frame that breaks
the state machine also triggers a fresh ``sync.snapshot`` so the HUD can't end up showing a wrong orb.

Privacy mode is per connection and enforced here, on the server (PLAN.md section 4.6).
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import secrets
import time
from collections.abc import Awaitable, Callable, Mapping
from typing import Any, Final, Protocol

from atlas.ui_server import privacy
from atlas.ui_server.devices import Device
from atlas.ui_server.model import Model
from atlas.ui_server.pin import PinVerifier
from atlas.ui_server.protocol import Contract, ContractViolation, Sequencer, StreamChecker, now_ms, redact_for_log
from atlas.ui_server.voice import REPLY_UNITS, VoiceDesk

log = logging.getLogger("atlas.ui")
Json = dict[str, Any]

STEP_UP_TTL_MS: Final = 60_000
MAX_TOKENS: Final = 8
REAUTH_STARTS: Final = 5  # per device per 10 minutes (events.v1 1.8.0 GoogleReauth)
REAUTH_WINDOW_S: Final = 600.0
TRAIL_GETS: Final = 60  # per device per minute (events.v1 1.12.0 TaskTrailGet)
TRAIL_WINDOW_S: Final = 60.0
MEMORY_LISTS: Final = 30  # per device per minute (events.v1 1.15.0 memory.list)
MEMORY_WINDOW_S: Final = 60.0
HISTORY_SEARCHES: Final = 30  # per device per minute (events.v1 1.18.0 history.search)
SKILL_LISTS: Final = 30  # per device per minute (events.v1 1.19.0 skill.list)
REVIEW_LISTS: Final = 30  # per device per minute (events.v1 1.20.0 memory.review.list)
JOB_LISTS: Final = 30  # per device per minute (events.v1 1.21.0 job.list)
TIMELINE_LISTS: Final = 30  # per device per minute (events.v1 1.22.0 learning.timeline)
HEALTH_GETS: Final = 30  # per device per minute (events.v1 1.24.0 health.get)
REAUTH_POLL_S: Final = 2.0  # a flow that can finish on its own (same machine): check its state this often
INACTIVITY_S: Final = {"remote": 300.0, "kiosk": 600.0}  # PLAN.md section 4.6
NO_ACTIVITY: Final = frozenset({"clock.ping", "sync.request"})


class Backend(Protocol):
    """What a session needs from the server: the shared model and a way to call atlas-core."""

    model: Model
    version: int  # bumped for every event applied to ``model``
    server_version: str
    boot_id: str
    voice: VoiceDesk | None  # None: no voice service configured

    async def portfolio_unlock(self, passphrase: str) -> str | None:
        """Hand the passphrase to atlas-market (market.sock). None on success, else the contract code."""
        ...

    async def portfolio_import_preview(self, csv_text: str) -> tuple[str | None, str | None, Json | None]:
        """The CSV text to atlas-market (market.sock, never core): (code, message, events.v1 PortfolioPreview)."""
        ...

    async def portfolio_import_decide(self, import_id: str, decision: str) -> tuple[str | None, str | None]:
        """``save`` or ``discard`` a pending import: (code, message); code None on success."""
        ...

    async def portfolio_alert_rule(self, change: Json) -> tuple[str | None, str | None]:
        """One alert-rule change to atlas-market (market.sock, never core): (code, message); code None on success."""
        ...

    async def markets_refresh(self) -> tuple[str | None, str | None]:
        """One market quote round now (market.sock, never core): (code, message); code None on success."""
        ...

    async def google_reauth(self, op: str, **fields: Any) -> tuple[str | None, str | None, Json]:
        """One google.sock call (services.md 1.8.0): (code, message, reply); code None on success."""
        ...

    async def health_reauth(self, op: str, **fields: Any) -> tuple[str | None, str | None, Json]:
        """One health.sock call (services.md 1.13.0): (code, message, reply); code None on success."""
        ...

    def pairing_create(self, role: str, name: str, by: str) -> tuple[str | None, str | None, Json | None]:
        """A pairing code for a new device, made by device ``by``: (code, message, events.v1 PairingCode)."""
        ...

    def pairing_cancel(self, code_id: str, by: str) -> bool:
        """Stop a code ``by`` made. False if it's gone (used, expired, cancelled) or another device's."""
        ...

    def device_list(self, asker: str) -> list[Json]:
        """Every paired device as events.v1 DeviceEntry, ``this_device`` set for ``asker``."""
        ...

    async def device_revoke(self, device_id: str) -> bool:
        """Unpair a device and close its connections. False if it isn't paired."""
        ...

    def device_is_live(self, device_id: str) -> bool:
        """Still paired (read live, so a revoke from the HUD or the CLI applies to the very next frame)."""
        ...

    def device_can_talk(self, device_id: str) -> bool:
        """The device's current voice permission (read live, so ``voice DEVICE off`` applies at once)."""
        ...

    async def core_call(self, op: str, **fields: Any) -> Json | None:
        """One control-socket call. ``None`` means atlas-core is unreachable."""
        ...

    def save_layouts(self) -> None: ...


_CONSENT_URL: Final = re.compile(r"^https://accounts\.google\.com/o/oauth2/v2/auth\?")  # events.v1 GoogleReauthState
_HEALTH_CONSENT_URL: Final = re.compile(
    r"^https://(account\.withings\.com/oauth2_user/authorize2|cloud\.ouraring\.com/oauth/authorize)\?"
)
_FLOW_ID: Final = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}$")
_HEALTH_VENDOR: Final = frozenset({"withings", "oura"})


def _units(p: Json) -> Json:
    """``units`` for the core.sock body, if the HUD sent a valid one (events.v1 1.17.0). Absent means metric."""
    units = p.get("units")
    return {"units": units} if units in REPLY_UNITS else {}


def _health_payload(reply: Json) -> Json:
    """The ``health.listed`` payload in a core.sock reply: everything but the envelope (``id``, ``ok``)."""
    return {k: v for k, v in reply.items() if k not in ("id", "ok")}


def _consent_ok(consent: Json) -> bool:
    url, flow_id, expires = consent.get("consent_url"), consent.get("flow_id"), consent.get("expires_at")
    return (
        isinstance(url, str)
        and len(url) <= 2048
        and _CONSENT_URL.match(url) is not None
        and isinstance(flow_id, str)
        and _FLOW_ID.fullmatch(flow_id) is not None
        and isinstance(expires, int)
        and not isinstance(expires, bool)
    )


def _health_consent_ok(consent: Json) -> bool:
    url, flow_id, expires, vendor = (
        consent.get("consent_url"),
        consent.get("flow_id"),
        consent.get("expires_at"),
        consent.get("vendor"),
    )
    return (
        vendor in _HEALTH_VENDOR
        and isinstance(url, str)
        and len(url) <= 2048
        and _HEALTH_CONSENT_URL.match(url) is not None
        and isinstance(flow_id, str)
        and _FLOW_ID.fullmatch(flow_id) is not None
        and isinstance(expires, int)
        and not isinstance(expires, bool)
    )


class Session:
    def __init__(
        self,
        send: Callable[[str], Awaitable[None]],
        *,
        device: Device,
        backend: Backend,
        pin: PinVerifier,
        contract: Contract | None = None,
        wall_ms: Callable[[], int] = now_ms,
        monotonic: Callable[[], float] = time.monotonic,
        inactivity_s: float | None = None,
    ) -> None:
        self.device = device
        self.contract = contract or Contract.load()
        self._backend = backend
        self._pin = pin
        self._send = send
        self._wall = wall_ms
        self._mono = monotonic
        self._inactivity_s = INACTIVITY_S[device.role] if inactivity_s is None else inactivity_s
        self.seq = Sequencer(clock=wall_ms)
        self.checker = StreamChecker(self.contract)
        self.privacy: Json = {"on": False, "reason": "user"}
        self._lock = asyncio.Lock()
        self._tokens: dict[str, int] = {}
        self._client_seq = -1
        self._last_activity = monotonic()
        self.frames_sent = 0
        self.dropped = 0
        self._snapshot_version = -1
        self._reauth_starts: list[float] = []
        self._trail_gets: list[float] = []
        self._memory_lists: list[float] = []
        self._history_searches: list[float] = []
        self._skill_lists: list[float] = []
        self._review_lists: list[float] = []
        self._job_lists: list[float] = []
        self._timeline_lists: list[float] = []
        self._health_gets: list[float] = []
        self._reauth_watch: asyncio.Task[None] | None = None

    # --- outgoing -------------------------------------------------------------------------------

    async def emit(self, type_: str, payload: Mapping[str, Any]) -> None:
        async with self._lock:
            await self._emit_locked(type_, dict(payload))

    async def push(self, type_: str, payload: Json, version: int) -> None:
        """An event from atlas-core. The shared model already includes it, so a snapshot sent since then does too."""
        async with self._lock:
            if version > self._snapshot_version:
                await self._emit_locked(type_, dict(payload))

    async def _emit_locked(self, type_: str, payload: Json) -> None:
        if type_ == "privacy.mode":
            self.privacy = payload
        if type_ == "panel.update":
            payload = dict(privacy.for_role(payload, self.device.role))
        try:
            out = privacy.filter_outgoing(type_, payload, self.privacy["on"], self._wall())
        except (ValueError, KeyError) as exc:
            self._drop(type_, f"privacy filter: {type(exc).__name__}")
            return
        if out is None:
            return
        if not await self._send_frame(type_, out):
            if type_ == "state.changed":  # the orb must not stay wrong: resend the whole picture
                await self._send_snapshot_locked()
            return
        if type_ == "privacy.mode":  # contract: every privacy change is followed by a fresh snapshot
            await self._send_snapshot_locked()

    async def _send_frame(self, type_: str, payload: Json) -> bool:
        """Build, validate and send one frame. ``False`` (and nothing sent) if it breaks events.v1."""
        saved_seq, saved_last = self.seq.next_seq, self.checker.last_seq
        saved_state, saved_stage = self.checker.state, self.checker.wake_stage_index
        frame = self.seq.envelope(type_, payload)
        try:
            self.contract.validate("server", frame)
            self.checker.check(frame)
        except ContractViolation as exc:
            self.seq.next_seq, self.checker.last_seq = saved_seq, saved_last
            self.checker.state, self.checker.wake_stage_index = saved_state, saved_stage
            self._drop(type_, exc.safe[:200])  # never str(exc): schema messages quote values (review B1)
            return False
        self.frames_sent += 1
        await self._send(json.dumps(frame, separators=(",", ":")))
        return True

    def _drop(self, type_: str, why: str) -> None:
        self.dropped += 1
        log.error("dropped outgoing %s for %s: %s", type_, self.device.device_id, why)

    async def snapshot(self) -> None:
        async with self._lock:
            await self._send_snapshot_locked()

    async def _send_snapshot_locked(self) -> None:
        self._snapshot_version = self._backend.version
        if not await self._send_frame("sync.snapshot", self._snapshot_payload()):
            raise ContractViolation("sync.snapshot failed validation")

    def _snapshot_payload(self) -> Json:
        m, on, now = self._backend.model, self.privacy["on"], self._wall()
        return {
            "server": {
                "version": self._backend.server_version,
                "schema_revision": self.contract.revision,
                "boot_id": self._backend.boot_id,
            },
            "device": {
                "device_id": self.device.device_id,
                "role": self.device.role,
                "can_approve": self.device.can_approve,
                "can_unlock_portfolio": self.device.can_unlock_portfolio,
                "can_talk": self._backend.voice is not None and self._backend.device_can_talk(self.device.device_id),
            },
            "state": m.state,
            "host": m.host,
            "privacy": self.privacy,
            "panels": [
                privacy.redact_panel(p, now) if on else privacy.for_role(p, self.device.role) for p in m.panels.values()
            ][:8],
            "actions": [privacy.redact_action(a) if on else a for a in m.actions.values()][:50],
            "tasks": [privacy.redact_task(t) if on else t for t in list(m.tasks.values())[-50:]],
            "alerts": m.alerts,
            "transcript": [] if on else m.transcript,
            "layouts": m.layouts,
        }

    # --- inactivity ------------------------------------------------------------------------------

    async def check_inactivity(self) -> bool:
        """Turn privacy mode on if this device has been idle for its window. Returns True if it did."""
        if self.privacy["on"] or self._mono() - self._last_activity < self._inactivity_s:
            return False
        clear = getattr(self._backend, "clear_hud_pin", None)
        if callable(clear):
            clear(self.device.device_id)
        await self.emit("privacy.mode", {"on": True, "reason": "inactivity"})
        announce = getattr(self._backend, "announce_privacy", None)
        if callable(announce):
            await announce(self.device.device_id)
        else:
            await self._backend.core_call("privacy.announce", on=True, device_id=self.device.device_id)
        return True

    # --- incoming --------------------------------------------------------------------------------

    async def handle_raw(self, raw: str | bytes) -> None:
        try:
            frame = json.loads(raw)
        except ValueError:
            await self._result(-1, False, "INVALID_JSON")
            return
        errors = self.contract.errors("client", frame)
        seq = frame.get("seq", -1) if isinstance(frame, dict) else -1
        if errors:
            # Metadata only: redaction works by field name, so a malformed frame (typed text under a wrong key) would
            # slip through, and a schema error quotes the offending value. Type (if known), size and error count.
            kind = frame.get("type") if isinstance(frame, dict) else None
            log.warning(
                "invalid client frame from %s: type %s, %d bytes, %d schema error(s)",
                self.device.device_id,
                kind if kind in self.contract.client_types else "?",
                len(raw),
                len(errors),
            )
            # Shapes, never the schema's message: it quotes the offending value (an oversized CSV, passphrase, text).
            shapes = self.contract.shapes("client", frame)
            await self._result(
                seq if isinstance(seq, int) else -1, False, "INVALID_MESSAGE", (shapes or ["invalid"])[0][:200]
            )
            return
        if seq <= self._client_seq:
            await self._result(seq, False, "SEQ_NOT_INCREASING")
            return
        if not self._backend.device_is_live(self.device.device_id):
            # Revoked (HUD or CLI) but not yet disconnected: the connection closes within seconds, and until then it
            # may do nothing at all, above all not make a pairing code that would outlive the revoke (review F1).
            await self._result(seq, False, "FORBIDDEN_DEVICE", "This device was revoked")
            return
        self._client_seq = seq
        if frame["type"] not in NO_ACTIVITY:
            self._last_activity = self._mono()
        # DEBUG, not INFO: on the Pi, INFO lines are journal writes on the SD card (budget: 100 MB/day), and a frame per
        # heartbeat adds up. Redacted either way (events.v1 x-atlas-sensitive: what you type is never logged).
        if frame["type"] not in ("clock.ping", "ptt.audio"):  # audio: up to 8 frames a second, and never content
            log.debug("client %s %s", self.device.device_id, redact_for_log(frame))
        await getattr(self, "_on_" + frame["type"].replace(".", "_"))(seq, frame["payload"])

    async def _result(self, ref_seq: int, ok: bool, code: str | None = None, message: str | None = None) -> None:
        payload: Json = {"ref_seq": max(ref_seq, 0), "ok": ok}
        if code:
            payload["code"] = code
        if message:
            payload["message"] = message
        await self.emit("request.result", payload)

    async def _forward(self, seq: int, op: str, **fields: Any) -> Json | None:
        """Call atlas-core and answer the client's request from its reply. Returns the reply if ok."""
        reply = await self._backend.core_call(op, **fields)
        if reply is None:
            await self._result(seq, False, "CORE_UNREACHABLE", "ATLAS core is offline")
            return None
        if not reply.get("ok"):
            await self._result(seq, False, str(reply.get("code", "INTERNAL")))
            return None
        await self._result(seq, True)
        return reply

    async def _on_clock_ping(self, seq: int, p: Json) -> None:
        await self.emit("clock.pong", {"client_t": p["client_t"], "server_t": self._wall()})

    async def _on_activity_ping(self, seq: int, p: Json) -> None:
        return  # resets the inactivity timer in handle_raw; no reply (contracts/README.md, "Inactivity")

    async def _on_sync_request(self, seq: int, p: Json) -> None:
        await self.snapshot()

    async def _on_layout_save(self, seq: int, p: Json) -> None:
        self._backend.model.layouts[p["profile"]] = p["slots"]
        self._backend.save_layouts()
        await self._result(seq, True)

    async def _on_stepup_verify(self, seq: int, p: Json) -> None:
        if not self.device.can_approve:
            await self._result(seq, False, "FORBIDDEN_DEVICE", "This device can't approve actions")
            return
        outcome = await self._pin.verify(self.device.device_id, p["pin"])
        if outcome == "locked":
            await self._result(seq, False, "RATE_LIMITED", "Too many attempts; try again later")
            return
        if outcome == "bad":
            await self._result(seq, False, "BAD_PIN")
            return
        token, expires = secrets.token_urlsafe(24), self._wall() + STEP_UP_TTL_MS
        reply = await self._backend.core_call(
            "stepup.register", device_id=self.device.device_id, token=token, expires_at=expires
        )
        if reply is None or not reply.get("ok"):
            await self._result(seq, False, "CORE_UNREACHABLE" if reply is None else str(reply.get("code", "INTERNAL")))
            return
        now = self._wall()
        self._tokens = {t: e for t, e in self._tokens.items() if e > now}
        if len(self._tokens) < MAX_TOKENS:
            self._tokens[token] = expires
        await self.emit("stepup.granted", {"token": token, "expires_at": expires})

    def _step_up_ok(self, token: str | None) -> bool:
        return token is not None and self._tokens.get(token, 0) > self._wall()

    async def _spend(self, token: str) -> None:
        """One PIN entry, one action: forget the token here and in atlas-core (which would still accept it for an
        approval). Best effort in core: if it is unreachable, the token expires there within 60 s anyway."""
        self._tokens.pop(token, None)
        await self._backend.core_call("stepup.consume", token=token)

    async def _on_privacy_set(self, seq: int, p: Json) -> None:
        if not p["on"] and self.device.role == "remote" and not self._step_up_ok(p.get("step_up_token")):
            await self._result(seq, False, "STEP_UP_REQUIRED", privacy.LEAVE_PRIVACY_PIN)
            return
        if not p["on"] and p.get("step_up_token"):
            await self._spend(str(p["step_up_token"]))
        await self._result(seq, True)
        if p["on"]:
            clear = getattr(self._backend, "clear_hud_pin", None)
            if callable(clear):
                clear(self.device.device_id)
        await self.emit("privacy.mode", {"on": p["on"], "reason": "user"})
        announce = getattr(self._backend, "announce_privacy", None)
        if callable(announce):
            await announce(self.device.device_id)
        else:
            await self._backend.core_call("privacy.announce", on=p["on"], device_id=self.device.device_id)

    async def _on_portfolio_unlock(self, seq: int, p: Json) -> None:
        if not self.device.can_unlock_portfolio:
            await self._result(seq, False, "FORBIDDEN_DEVICE", "This device can't unlock the portfolio")
            return
        # The passphrase goes straight to atlas-market and nowhere else (never core, never a log; D21).
        code = await self._backend.portfolio_unlock(p["passphrase"])
        if code is None:
            await self._result(seq, True)
        elif code == "NOT_AVAILABLE":
            await self._result(seq, False, code, "The portfolio can't be unlocked right now")
        elif code == "RATE_LIMITED":
            await self._result(seq, False, code, "Too many attempts; try again in a few minutes")
        else:
            await self._result(seq, False, code if code == "BAD_PASSPHRASE" else "NOT_AVAILABLE")

    # --- portfolio import from the HUD (events.v1 1.4.0; contracts/README.md "Portfolio import") -------------

    async def _import_allowed(self, seq: int, *, discard: bool = False) -> bool:
        if not self.device.can_unlock_portfolio:
            await self._result(seq, False, "FORBIDDEN_DEVICE", "This device can't change the portfolio")
            return False
        if self.privacy["on"] and not discard:  # discarding only reduces exposure
            await self._result(seq, False, "PRIVACY_MODE", privacy.PRIVACY_IMPORT)
            return False
        return True

    async def _on_portfolio_import(self, seq: int, p: Json) -> None:
        if not await self._import_allowed(seq):
            return
        # The CSV goes straight to atlas-market and nowhere else (never core, never a log, never disk; §2.16).
        code, message, preview = await self._backend.portfolio_import_preview(p["csv"])
        if code is not None or preview is None:
            await self._result(seq, False, code or "NOT_AVAILABLE", message)
            return
        await self._result(seq, True)
        await self.emit("portfolio.preview", preview)  # this device only; the privacy filter withholds it too

    async def _on_portfolio_import_decide(self, seq: int, p: Json) -> None:
        if not await self._import_allowed(seq, discard=p["decision"] == "discard"):
            return
        if p["decision"] == "save":
            token = p.get("step_up_token")
            if not self._step_up_ok(token):
                await self._result(seq, False, "STEP_UP_REQUIRED", "Enter your PIN to save the import")
                return
            await self._spend(str(token))  # single use, here and in atlas-core
        code, message = await self._backend.portfolio_import_decide(p["import_id"], p["decision"])
        await self._result(seq, code is None, code, message)

    async def _on_portfolio_alert_rule(self, seq: int, p: Json) -> None:
        """events.v1 1.7.0: same device rules as an import, no step-up (owner, 2026-11-30). atlas-market checks the
        values and the rate limit; the Portfolio panel republishes after an ok."""
        if not self.device.can_unlock_portfolio:
            await self._result(seq, False, "FORBIDDEN_DEVICE", "This device can't change the portfolio")
            return
        if self.privacy["on"]:
            await self._result(seq, False, "PRIVACY_MODE", privacy.PRIVACY_ALERTS)
            return
        code, message = await self._backend.portfolio_alert_rule(dict(p))
        await self._result(seq, code is None, code, message)

    async def _on_markets_refresh(self, seq: int, p: Json) -> None:
        """events.v1 1.9.0. Owner 2026-12-02: the market capability, not in privacy mode, no step-up.

        A remote device may ask. The kiosk is view-only. Markets and Portfolio update via panel.update
        when the round finishes.
        """
        if not self.device.can_refresh_markets:
            await self._result(seq, False, "FORBIDDEN_DEVICE", "This device can't refresh markets")
            return
        if self.privacy["on"]:
            await self._result(seq, False, "PRIVACY_MODE", privacy.PRIVACY_REFRESH)
            return
        code, message = await self._backend.markets_refresh()
        await self._result(seq, code is None, code, message)

    # --- devices from the HUD (events.v1 1.10.0; contracts/README.md "Devices from the HUD") -------------------

    async def _on_pairing_create(self, seq: int, p: Json) -> None:
        if not self.device.can_approve:
            await self._result(seq, False, "FORBIDDEN_DEVICE", "This device can't pair other devices")
            return
        if self.privacy["on"]:  # someone else may be looking at this screen
            await self._result(seq, False, "PRIVACY_MODE", privacy.PRIVACY_PAIRING)
            return
        token = p.get("step_up_token")
        if not self._step_up_ok(token):
            await self._result(seq, False, "STEP_UP_REQUIRED", "Enter your PIN to pair a device")
            return
        await self._spend(str(token))  # single use, here and in atlas-core
        code, message, ticket = self._backend.pairing_create(
            p["role"], str(p.get("device_name", "")), self.device.device_id
        )
        if code is not None or ticket is None:
            await self._result(seq, False, code or "NOT_AVAILABLE", message)
            return
        await self._result(seq, True)
        await self.emit("pairing.code", ticket)  # this device only; withheld in privacy mode

    async def _on_pairing_cancel(self, seq: int, p: Json) -> None:
        if not self.device.can_approve:
            await self._result(seq, False, "FORBIDDEN_DEVICE", "This device can't pair other devices")
            return
        # Allowed in privacy mode: it only takes access away. One answer for used, expired, cancelled or another
        # device's code, so a device can't probe for codes it didn't make.
        if self._backend.pairing_cancel(p["code_id"], self.device.device_id):
            await self._result(seq, True)
        else:
            await self._result(seq, False, "EXPIRED", "That code has already ended")

    async def _on_device_list(self, seq: int, p: Json) -> None:
        if not self.device.can_approve:
            await self._result(seq, False, "FORBIDDEN_DEVICE", "This device can't manage devices")
            return
        if self.privacy["on"]:
            await self._result(seq, False, "PRIVACY_MODE", privacy.PRIVACY_DEVICES)
            return
        await self._result(seq, True)
        await self.emit("devices.listed", {"devices": self._backend.device_list(self.device.device_id)[:32]})

    async def _on_device_revoke(self, seq: int, p: Json) -> None:
        if not self.device.can_approve:
            await self._result(seq, False, "FORBIDDEN_DEVICE", "This device can't manage devices")
            return
        if p["device_id"] == self.device.device_id:  # the easy way to lock yourself out
            await self._result(seq, False, "FORBIDDEN_DEVICE", "Revoke this device from another device or the Pi")
            return
        token = p.get("step_up_token")
        if not self._step_up_ok(token):
            await self._result(seq, False, "STEP_UP_REQUIRED", "Enter your PIN to revoke a device")
            return
        await self._spend(str(token))
        if not await self._backend.device_revoke(p["device_id"]):
            await self._result(seq, False, "UNKNOWN_DEVICE", "That device isn't paired")
            return
        await self._result(seq, True)
        await self.emit("devices.listed", {"devices": self._backend.device_list(self.device.device_id)[:32]})

    # --- Google reconnect (events.v1 1.8.0; contracts/README.md "Google sign-in from the HUD") -----------------

    async def _on_google_reauth(self, seq: int, p: Json) -> None:
        if not self.device.can_approve:
            await self._result(seq, False, "FORBIDDEN_DEVICE", "This device can't reconnect Google")
            return
        step = p["step"]
        if step == "start":
            now = self._mono()
            self._reauth_starts = [t for t in self._reauth_starts if now - t < REAUTH_WINDOW_S]
            if len(self._reauth_starts) >= REAUTH_STARTS:
                await self._result(seq, False, "RATE_LIMITED", "Too many reconnects; try again in a few minutes")
                return
            self._reauth_starts.append(now)
            code, message, reply = await self._backend.google_reauth("reauth.start")
            consent = {k: reply.get(k) for k in ("flow_id", "consent_url", "expires_at")}
            if code is None and not _consent_ok(consent):  # the HUD will open this URL: only Google's consent page
                code, message = "NOT_AVAILABLE", "Google sign-in answered something unexpected"
            if code is not None:
                await self._result(seq, False, code, message)
                return
            await self._result(seq, True)
            await self.emit("google.reauth.state", {**consent, "state": "consent"})  # this device only
            self._watch_reauth(str(consent["flow_id"]) if reply.get("auto") is True else None)
            return
        if step == "finish":
            token = p.get("step_up_token")
            if not self._step_up_ok(token):
                await self._result(seq, False, "STEP_UP_REQUIRED", "Enter your PIN to reconnect Google")
                return
            await self._spend(str(token))  # single use, here and in atlas-core; never sent to atlas-google
            # The pasted address carries a one-time code: straight to atlas-google, never core, never a log.
            code, message, reply = await self._backend.google_reauth(
                "reauth.finish", flow_id=p["flow_id"], redirect_url=p["redirect_url"]
            )
            await self._result(seq, code is None, code, message)
            expires = reply.get("expires_at")
            if code is None and isinstance(expires, int) and not isinstance(expires, bool):
                self._watch_reauth(None)
                await self.emit(
                    "google.reauth.state", {"flow_id": p["flow_id"], "state": "done", "expires_at": expires}
                )
            return
        self._watch_reauth(None)
        code, message, _ = await self._backend.google_reauth("reauth.cancel", flow_id=p["flow_id"])
        await self._result(seq, code is None, code, message)

    async def _on_health_reauth(self, seq: int, p: Json) -> None:
        if not self.device.can_approve:
            await self._result(seq, False, "FORBIDDEN_DEVICE", "This device can't reconnect health vendors")
            return
        vendor = p.get("vendor")
        if vendor not in _HEALTH_VENDOR:
            await self._result(seq, False, "UNKNOWN_VENDOR", "Unknown health vendor")
            return
        step = p["step"]
        if step == "start":
            now = self._mono()
            self._reauth_starts = [t for t in self._reauth_starts if now - t < REAUTH_WINDOW_S]
            if len(self._reauth_starts) >= REAUTH_STARTS:
                await self._result(seq, False, "RATE_LIMITED", "Too many reconnects; try again in a few minutes")
                return
            self._reauth_starts.append(now)
            code, message, reply = await self._backend.health_reauth("reauth.start", vendor=vendor)
            consent = {k: reply.get(k) for k in ("flow_id", "consent_url", "expires_at", "vendor")}
            if code is None and not _health_consent_ok(consent):
                code, message = "NOT_AVAILABLE", "Health sign-in answered something unexpected"
            if code is not None:
                await self._result(seq, False, code, message)
                return
            await self._result(seq, True)
            await self.emit("health.reauth.state", {**consent, "state": "consent"})
            return
        if step == "finish":
            token = p.get("step_up_token")
            if not self._step_up_ok(token):
                await self._result(seq, False, "STEP_UP_REQUIRED", "Enter your PIN to reconnect health")
                return
            await self._spend(str(token))
            code, message, reply = await self._backend.health_reauth(
                "reauth.finish",
                vendor=vendor,
                flow_id=p["flow_id"],
                redirect_url=p["redirect_url"],
            )
            await self._result(seq, code is None, code, message)
            expires = reply.get("expires_at")
            if code is None and isinstance(expires, int) and not isinstance(expires, bool):
                await self.emit(
                    "health.reauth.state",
                    {"flow_id": p["flow_id"], "vendor": vendor, "state": "done", "expires_at": expires},
                )
            return
        code, message, _ = await self._backend.health_reauth("reauth.cancel", vendor=vendor, flow_id=p["flow_id"])
        await self._result(seq, code is None, code, message)

    def _watch_reauth(self, flow_id: str | None) -> None:
        """Same machine only (``auto``): tell this device when the flow ends without a paste."""
        if self._reauth_watch is not None:
            self._reauth_watch.cancel()
            self._reauth_watch = None
        if flow_id is not None:
            self._reauth_watch = asyncio.ensure_future(self._reauth_poll(flow_id))

    async def _reauth_poll(self, flow_id: str) -> None:
        while True:
            await asyncio.sleep(REAUTH_POLL_S)
            code, _, reply = await self._backend.google_reauth("reauth.status", flow_id=flow_id)
            state = reply.get("state") if code is None else "failed"
            if state == "consent":
                continue
            if state == "done" and isinstance(reply.get("expires_at"), int):
                await self.emit(
                    "google.reauth.state", {"flow_id": flow_id, "state": "done", "expires_at": reply["expires_at"]}
                )
            elif state == "failed":
                failed = reply.get("code") if code is None else code
                if failed != "UNKNOWN_FLOW":  # replaced or cancelled: nothing to tell
                    await self.emit("google.reauth.state", {"flow_id": flow_id, "state": "failed", "code": str(failed)})
            self._reauth_watch = None
            return

    async def _on_action_decide(self, seq: int, p: Json) -> None:
        if not self.device.can_approve:
            await self._result(seq, False, "FORBIDDEN_DEVICE", "Approvals are disabled on this device")
            return
        await self._forward(
            seq,
            "action.decide",
            device_id=self.device.device_id,
            action_id=p["action_id"],
            decision=p["decision"],
            payload_sha256=p["payload_sha256"],
            step_up_token=p["step_up_token"],
        )
        self._tokens.pop(p["step_up_token"], None)  # core consumed it; it can't save an import either

    async def _on_task_kill(self, seq: int, p: Json) -> None:
        await self._forward(seq, "task.kill", task_id=p["task_id"])

    async def _on_memory_export(self, seq: int, p: Json) -> None:
        """events.v1 1.14.0: a remote device, not in privacy mode, one spent step-up token."""
        if self.device.role != "remote":
            await self._result(seq, False, "FORBIDDEN_DEVICE", "This device can't export memories")
            return
        if self.privacy["on"]:
            await self._result(seq, False, "PRIVACY_MODE", privacy.PRIVACY_EXPORT)
            return
        token = p.get("step_up_token")
        if not isinstance(token, str) or not self._step_up_ok(token):
            await self._result(seq, False, "STEP_UP_REQUIRED", "Enter your PIN to export memories")
            return
        await self._spend(token)
        reply = await self._forward(seq, "memory.export", format=p["format"])
        if reply is None:
            return
        markdown, filename, count, truncated = (
            reply.get("markdown"),
            reply.get("filename"),
            reply.get("count"),
            reply.get("truncated"),
        )
        if (
            not isinstance(markdown, str)
            or not isinstance(filename, str)
            or isinstance(count, bool)
            or not isinstance(count, int)
            or not isinstance(truncated, bool)
        ):
            log.error("memory export reply was not markdown")
            return
        await self.emit(
            "memory.exported",
            {
                "format": "markdown",
                "markdown": markdown,
                "filename": filename,
                "count": count,
                "truncated": truncated,
            },
        )

    # --- the Memory tab (events.v1 1.15.0; contracts/README.md "Memory tab") ---------------------------------

    async def _memory_device_ok(self, seq: int, *, private_ok: bool) -> bool:
        """A remote device; and, unless the message only deletes or shows nothing, not in privacy mode."""
        if self.device.role != "remote":
            await self._result(seq, False, "FORBIDDEN_DEVICE", "Memories aren't managed on this device")
            return False
        if not private_ok and self.privacy["on"]:
            await self._result(seq, False, "PRIVACY_MODE", privacy.PRIVACY_MEMORY)
            return False
        return True

    async def _on_memory_list(self, seq: int, p: Json) -> None:
        if not await self._memory_device_ok(seq, private_ok=False):
            return
        now = self._mono()
        self._memory_lists = [t for t in self._memory_lists if now - t < MEMORY_WINDOW_S]
        if len(self._memory_lists) >= MEMORY_LISTS:
            await self._result(seq, False, "RATE_LIMITED", "Too many memory requests; try again in a minute")
            return
        self._memory_lists.append(now)
        reply = await self._forward(seq, "memory.list")
        if reply is None:
            return
        rows, settings = reply.get("rows"), reply.get("settings")
        if not isinstance(rows, list) or not isinstance(settings, dict):
            log.error("memory list reply was malformed")
            return
        # This device only; withheld in privacy mode; validated against events.v1 on the way out.
        await self.emit(
            "memory.listed", {"rows": rows[:200], "settings": settings, "truncated": reply.get("truncated") is True}
        )

    async def _on_memory_forget(self, seq: int, p: Json) -> None:
        if await self._memory_device_ok(seq, private_ok=True):  # forgetting only deletes
            await self._forward(seq, "memory.forget", row=p["id"])

    async def _on_memory_pin(self, seq: int, p: Json) -> None:
        if await self._memory_device_ok(seq, private_ok=False):
            await self._forward(seq, "memory.pin", row=p["id"], pinned=p["pinned"])

    async def _on_memory_edit(self, seq: int, p: Json) -> None:
        if await self._memory_device_ok(seq, private_ok=False):
            await self._forward(seq, "memory.edit", row=p["id"], text=p["text"])

    async def _on_memory_settings(self, seq: int, p: Json) -> None:
        if await self._memory_device_ok(seq, private_ok=True):  # a toggle shows no rows
            await self._forward(seq, "memory.settings", **p)

    async def _on_memory_wipe(self, seq: int, p: Json) -> None:
        if not await self._memory_device_ok(seq, private_ok=True):  # wiping only deletes
            return
        token = p.get("step_up_token")
        if not isinstance(token, str) or not self._step_up_ok(token):
            await self._result(seq, False, "STEP_UP_REQUIRED", "Enter your PIN to wipe memories")
            return
        await self._spend(token)
        await self._forward(seq, "memory.wipe")

    # --- conversation history (events.v1 1.18.0) ----------------------------------------------------

    async def _history_device_ok(self, seq: int, *, private_ok: bool) -> bool:
        if self.device.role != "remote":
            await self._result(seq, False, "FORBIDDEN_DEVICE", "Conversation history isn't shown on this device")
            return False
        if not private_ok and self.privacy["on"]:
            await self._result(seq, False, "PRIVACY_MODE", privacy.PRIVACY_HISTORY)
            return False
        return True

    async def _on_history_search(self, seq: int, p: Json) -> None:
        if not await self._history_device_ok(seq, private_ok=False):
            return
        now = self._mono()
        self._history_searches = [t for t in self._history_searches if now - t < MEMORY_WINDOW_S]
        if len(self._history_searches) >= HISTORY_SEARCHES:
            await self._result(seq, False, "RATE_LIMITED", "Too many history requests; try again in a minute")
            return
        self._history_searches.append(now)
        query = p.get("query", "")
        reply = await self._forward(seq, "history.search", query=query if isinstance(query, str) else "")
        if reply is None:
            return
        turns = reply.get("turns")
        if not isinstance(turns, list):
            log.error("history search reply was malformed")
            return
        await self.emit("history.found", {"turns": turns[:50], "truncated": reply.get("truncated") is True})

    async def _on_history_forget(self, seq: int, p: Json) -> None:
        if await self._history_device_ok(seq, private_ok=True):
            await self._forward(seq, "history.forget", row=p["id"])

    async def _on_history_wipe(self, seq: int, p: Json) -> None:
        if not await self._history_device_ok(seq, private_ok=True):
            return
        token = p.get("step_up_token")
        if not isinstance(token, str) or not self._step_up_ok(token):
            await self._result(seq, False, "STEP_UP_REQUIRED", "Enter your PIN to wipe conversation history")
            return
        await self._spend(token)
        await self._forward(seq, "history.wipe")

    # --- skills (events.v1 1.19.0) ------------------------------------------------------------------

    async def _skill_device_ok(self, seq: int, *, private_ok: bool) -> bool:
        if self.device.role != "remote":
            await self._result(seq, False, "FORBIDDEN_DEVICE", "Skills aren't managed on this device")
            return False
        if not private_ok and self.privacy["on"]:
            await self._result(seq, False, "PRIVACY_MODE", privacy.PRIVACY_SKILLS)
            return False
        return True

    async def _skill_step_up(self, seq: int, p: Json, hint: str) -> str | None:
        token = p.get("step_up_token")
        if not isinstance(token, str) or not self._step_up_ok(token):
            await self._result(seq, False, "STEP_UP_REQUIRED", hint)
            return None
        await self._spend(token)
        return token

    async def _on_skill_list(self, seq: int, p: Json) -> None:
        if not await self._skill_device_ok(seq, private_ok=False):
            return
        now = self._mono()
        self._skill_lists = [t for t in self._skill_lists if now - t < MEMORY_WINDOW_S]
        if len(self._skill_lists) >= SKILL_LISTS:
            await self._result(seq, False, "RATE_LIMITED", "Too many skill requests; try again in a minute")
            return
        self._skill_lists.append(now)
        reply = await self._forward(seq, "skill.list")
        if reply is None:
            return
        skills = reply.get("skills")
        if not isinstance(skills, list):
            log.error("skill list reply was malformed")
            return
        raw_dups = reply.get("duplicates")
        duplicates = raw_dups if isinstance(raw_dups, list) else []
        await self.emit(
            "skill.listed",
            {
                "skills": skills[:80],
                "pending_count": int(reply.get("pending_count") or 0),
                "truncated": reply.get("truncated") is True,
                "duplicates": duplicates[:20],
            },
        )

    async def _on_skill_approve(self, seq: int, p: Json) -> None:
        if not await self._skill_device_ok(seq, private_ok=False):
            return
        if await self._skill_step_up(seq, p, "Enter your PIN to approve a skill") is None:
            return
        await self._forward(seq, "skill.approve", row=p["id"])

    async def _on_skill_edit(self, seq: int, p: Json) -> None:
        if not await self._skill_device_ok(seq, private_ok=False):
            return
        if await self._skill_step_up(seq, p, "Enter your PIN to edit a skill") is None:
            return
        fields = {k: v for k, v in p.items() if k != "step_up_token" and k != "id"}
        await self._forward(seq, "skill.edit", row=p["id"], **fields)

    async def _on_skill_reject(self, seq: int, p: Json) -> None:
        if await self._skill_device_ok(seq, private_ok=True):
            await self._forward(seq, "skill.reject", row=p["id"])

    async def _on_skill_disable(self, seq: int, p: Json) -> None:
        if await self._skill_device_ok(seq, private_ok=True):
            await self._forward(seq, "skill.disable", row=p["id"], disabled=p["disabled"])

    async def _on_skill_delete(self, seq: int, p: Json) -> None:
        if not await self._skill_device_ok(seq, private_ok=True):
            return
        if await self._skill_step_up(seq, p, "Enter your PIN to delete a skill") is None:
            return
        await self._forward(seq, "skill.delete", row=p["id"])

    async def _on_skill_restore(self, seq: int, p: Json) -> None:
        if await self._skill_device_ok(seq, private_ok=True):
            await self._forward(seq, "skill.restore", row=p["id"])

    async def _on_skill_duplicate_dismiss(self, seq: int, p: Json) -> None:
        if await self._skill_device_ok(seq, private_ok=True):
            await self._forward(seq, "skill.duplicate.dismiss", row=p["id"])

    async def _on_learning_timeline(self, seq: int, p: Json) -> None:
        if self.device.role != "remote":
            await self._result(seq, False, "FORBIDDEN_DEVICE", "The learning timeline isn't shown on this device")
            return
        now = self._mono()
        self._timeline_lists = [t for t in self._timeline_lists if now - t < MEMORY_WINDOW_S]
        if len(self._timeline_lists) >= TIMELINE_LISTS:
            await self._result(seq, False, "RATE_LIMITED", "Too many timeline requests; try again in a minute")
            return
        self._timeline_lists.append(now)
        fields: Json = {"hide_text": self.privacy["on"]}
        if "kind" in p:
            fields["kind"] = p["kind"]
        reply = await self._forward(seq, "learning.timeline", **fields)
        if reply is None:
            return
        events = reply.get("events")
        if not isinstance(events, list):
            log.error("learning timeline reply was malformed")
            return
        cleaned: list[Json] = []
        for item in events[:100]:
            if not isinstance(item, dict):
                continue
            row = dict(item)
            if self.privacy["on"]:
                row.pop("text", None)
            cleaned.append(row)
        await self.emit(
            "learning.timeline.listed",
            {"events": cleaned, "truncated": reply.get("truncated") is True},
        )

    # --- learning review (events.v1 1.20.0) ---------------------------------------------------------

    async def _review_device_ok(self, seq: int, *, private_ok: bool) -> bool:
        if self.device.role != "remote":
            await self._result(seq, False, "FORBIDDEN_DEVICE", "Memory review isn't managed on this device")
            return False
        if not private_ok and self.privacy["on"]:
            await self._result(seq, False, "PRIVACY_MODE", privacy.PRIVACY_REVIEW)
            return False
        return True

    async def _on_memory_review_list(self, seq: int, p: Json) -> None:
        if not await self._review_device_ok(seq, private_ok=False):
            return
        now = self._mono()
        self._review_lists = [t for t in self._review_lists if now - t < MEMORY_WINDOW_S]
        if len(self._review_lists) >= REVIEW_LISTS:
            await self._result(seq, False, "RATE_LIMITED", "Too many review requests; try again in a minute")
            return
        self._review_lists.append(now)
        reply = await self._forward(seq, "memory.review.list")
        if reply is None:
            return
        items = reply.get("items")
        if not isinstance(items, list):
            log.error("memory review list reply was malformed")
            return
        await self.emit(
            "memory.review.listed",
            {
                "items": items[:50],
                "pending_count": int(reply.get("pending_count") or 0),
                "truncated": reply.get("truncated") is True,
            },
        )

    async def _on_memory_review_approve(self, seq: int, p: Json) -> None:
        if not await self._review_device_ok(seq, private_ok=False):
            return
        if await self._skill_step_up(seq, p, "Enter your PIN to approve a memory change") is None:
            return
        fields: Json = {"row": p["id"]}
        if "text" in p:
            fields["text"] = p["text"]
        await self._forward(seq, "memory.review.approve", **fields)

    async def _on_memory_review_reject(self, seq: int, p: Json) -> None:
        if await self._review_device_ok(seq, private_ok=True):
            await self._forward(seq, "memory.review.reject", row=p["id"])

    # --- jobs (events.v1 1.21.0) --------------------------------------------------------------------

    async def _job_device_ok(self, seq: int, *, private_ok: bool) -> bool:
        if self.device.role != "remote":
            await self._result(seq, False, "FORBIDDEN_DEVICE", "Jobs aren't managed on this device")
            return False
        if not private_ok and self.privacy["on"]:
            await self._result(seq, False, "PRIVACY_MODE", privacy.PRIVACY_JOBS)
            return False
        return True

    async def _on_job_list(self, seq: int, p: Json) -> None:
        if not await self._job_device_ok(seq, private_ok=False):
            return
        now = self._mono()
        self._job_lists = [t for t in self._job_lists if now - t < MEMORY_WINDOW_S]
        if len(self._job_lists) >= JOB_LISTS:
            await self._result(seq, False, "RATE_LIMITED", "Too many job requests; try again in a minute")
            return
        self._job_lists.append(now)
        reply = await self._forward(seq, "job.list")
        if reply is None:
            return
        jobs = reply.get("jobs")
        if not isinstance(jobs, list):
            log.error("job list reply was malformed")
            return
        await self.emit(
            "job.listed",
            {
                "jobs": jobs[:30],
                "pending_count": int(reply.get("pending_count") or 0),
                "truncated": reply.get("truncated") is True,
            },
        )

    async def _on_job_approve(self, seq: int, p: Json) -> None:
        if not await self._job_device_ok(seq, private_ok=False):
            return
        if await self._skill_step_up(seq, p, "Enter your PIN to approve a job") is None:
            return
        await self._forward(seq, "job.approve", row=p["id"])

    async def _on_job_edit(self, seq: int, p: Json) -> None:
        if not await self._job_device_ok(seq, private_ok=False):
            return
        if await self._skill_step_up(seq, p, "Enter your PIN to edit a job") is None:
            return
        fields = {k: v for k, v in p.items() if k != "step_up_token" and k != "id"}
        await self._forward(seq, "job.edit", row=p["id"], **fields)

    async def _on_job_pause(self, seq: int, p: Json) -> None:
        if await self._job_device_ok(seq, private_ok=True):
            await self._forward(seq, "job.pause", row=p["id"], paused=p["paused"])

    async def _on_job_reject(self, seq: int, p: Json) -> None:
        if await self._job_device_ok(seq, private_ok=True):
            await self._forward(seq, "job.reject", row=p["id"])

    async def _on_job_delete(self, seq: int, p: Json) -> None:
        if not await self._job_device_ok(seq, private_ok=True):
            return
        if await self._skill_step_up(seq, p, "Enter your PIN to delete a job") is None:
            return
        await self._forward(seq, "job.delete", row=p["id"])

    async def _on_task_trail_get(self, seq: int, p: Json) -> None:
        """events.v1 1.12.0 (contracts/README.md "Research trail"): a remote device, not in privacy mode."""
        if self.device.role != "remote":  # the trail names the pages a question led to: more than the panel shows
            await self._result(seq, False, "FORBIDDEN_DEVICE", "The research trail isn't shown on this device")
            return
        if self.privacy["on"]:
            await self._result(seq, False, "PRIVACY_MODE", privacy.PRIVACY_TRAIL)
            return
        now = self._mono()
        self._trail_gets = [t for t in self._trail_gets if now - t < TRAIL_WINDOW_S]
        if len(self._trail_gets) >= TRAIL_GETS:
            await self._result(seq, False, "RATE_LIMITED", "Too many trail requests; try again in a minute")
            return
        self._trail_gets.append(now)
        reply = await self._forward(seq, "task.trail.get", task_id=p["task_id"])
        if reply is None:
            return
        entries = reply.get("entries")
        payload: Json = {
            "task_id": p["task_id"],
            "entries": entries[:200] if isinstance(entries, list) else [],
            "truncated": reply.get("truncated") is True,
        }
        await self.emit("task.trail", payload)  # this device only; withheld in privacy mode; validated on the way out

    async def _on_killswitch_all(self, seq: int, p: Json) -> None:
        await self._forward(seq, "killswitch.all")

    async def _on_text_input(self, seq: int, p: Json) -> None:
        desk = self._backend.voice
        armed = desk.arm_text_speaker(self.device.device_id) if desk is not None else False
        privacy = self.privacy.get("on") is True
        # speak: the reply will be spoken, so core runs thinking -> speaking -> rest like a voice turn. Not in privacy
        # mode: the session withholds tts.audio there, and the orb shouldn't claim to speak.
        await self._forward(
            seq,
            "text.input",
            device_id=self.device.device_id,
            text=p["text"],
            privacy=privacy,
            **_units(p),
            **({"speak": True} if armed and not privacy else {}),
        )

    # --- voice (tap-to-talk, ADR 0003; rules in atlas.ui_server.voice) -----------------------------

    async def _on_ptt_start(self, seq: int, p: Json) -> None:
        desk = self._backend.voice
        if desk is None:
            await self._result(seq, False, "VOICE_UNAVAILABLE", "Voice isn't running; type instead")
            return
        if not self._backend.device_can_talk(self.device.device_id):
            await self._result(seq, False, "FORBIDDEN_DEVICE", "Voice is turned off for this device")
            return
        out = await desk.start(self.device.device_id, p.get("units"))
        await self._result(seq, out.ok, out.code, out.message)

    async def _on_ptt_audio(self, seq: int, p: Json) -> None:
        desk = self._backend.voice
        if desk is None:
            await self._result(seq, False, "NOT_LISTENING")
            return
        out = await desk.audio(self.device.device_id, p["chunk"], p["pcm"])
        if not out.ok:  # accepted chunks get no reply (contracts/README.md, voice rules)
            await self._result(seq, False, out.code, out.message)

    async def _on_ptt_stop(self, seq: int, p: Json) -> None:
        desk = self._backend.voice
        if desk is None:
            await self._result(seq, False, "NOT_LISTENING")
            return
        out = await desk.stop(self.device.device_id, cancel=bool(p.get("cancel")))
        await self._result(seq, out.ok, out.code, out.message)

    # --- system health (events.v1 1.24.0) -----------------------------------------------------------

    async def _on_health_get(self, seq: int, p: Json) -> None:
        now = self._mono()
        self._health_gets = [t for t in self._health_gets if now - t < MEMORY_WINDOW_S]
        if len(self._health_gets) >= HEALTH_GETS:
            await self._result(seq, False, "RATE_LIMITED", "Too many health requests; try again in a minute")
            return
        self._health_gets.append(now)
        reply = await self._forward(seq, "health.get")
        if reply is None:
            return
        from atlas.core.health.collect import reduce_snapshot

        snap = _health_payload(reply)
        if self.device.role != "remote":
            snap = reduce_snapshot(snap)
        await self.emit("health.listed", snap)

    async def _on_health_settings(self, seq: int, p: Json) -> None:
        if self.device.role != "remote":
            await self._result(seq, False, "FORBIDDEN_DEVICE", "Health settings aren't changed on this device")
            return
        if await self._skill_step_up(seq, p, "Enter your PIN to change health alerts") is None:
            return
        reply = await self._forward(seq, "health.settings", alerts_enabled=p["alerts_enabled"])
        if reply is None:
            return
        listed = await self._backend.core_call("health.get")
        if listed is not None and listed.get("ok"):
            await self.emit("health.listed", _health_payload(listed))

    async def closed(self) -> None:
        """The connection ended: a recording it held is dropped; a reconnect watch stops (the flow runs out)."""
        self._watch_reauth(None)
        if self._backend.voice is not None:
            await self._backend.voice.drop(self.device.device_id)
