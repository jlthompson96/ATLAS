"""``/run/atlas/health.sock`` (atlas-ui only): ping + Withings/Oura reauth."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import secrets
import socket
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any, Final
from urllib.parse import parse_qs, urlparse

from atlas.audit.peercred import PeerCredentialError
from atlas.integrations.health.figures import (
    exchange_oura_code,
    exchange_withings_code,
    oura_consent_url,
    withings_consent_url,
)
from atlas.uipeer import UI_PEER, PeerAuthenticator

log = logging.getLogger("atlas.health.server")

VENDORS: Final = frozenset({"withings", "oura"})
IDLE_TIMEOUT_S: Final = 60.0
MAX_REQUEST_BYTES: Final = 8_192
MAX_REDIRECT: Final = 2048
FLOW_TTL_MS: Final = 10 * 60 * 1000
# Used when the vendor's client JSON has no redirect_uri. Oura accepts it; Withings refuses localhost and IP callbacks,
# so a Withings client carries its own https redirect_uri (rotate-credentials.md).
DEFAULT_REDIRECT_URI: Final = "http://127.0.0.1:8766/health/callback"


def _reply(**fields: Any) -> bytes:
    return json.dumps(fields, separators=(",", ":"), ensure_ascii=False).encode() + b"\n"


def _now_ms() -> int:
    return time.time_ns() // 1_000_000


def valid_redirect_uri(value: object) -> bool:
    """An absolute http(s) URL with a host, no whitespace or control characters, at most MAX_REDIRECT long."""
    if not isinstance(value, str) or not 1 <= len(value) <= MAX_REDIRECT:
        return False
    if any(ch.isspace() or ord(ch) < 0x20 or ord(ch) == 0x7F for ch in value):
        return False
    parsed = urlparse(value)
    return parsed.scheme in ("http", "https") and bool(parsed.hostname) and not parsed.fragment


def _code_from_redirect(url: str, expected_state: str) -> str:
    parsed = urlparse(url.strip())
    if parsed.scheme not in ("http", "https"):
        raise ValueError("scheme")
    qs = parse_qs(parsed.query)
    if qs.get("error"):
        raise ValueError("vendor_error")
    states = qs.get("state") or []
    codes = qs.get("code") or []
    if not states or states[0] != expected_state:
        raise ValueError("state")
    if not codes or not codes[0]:
        raise ValueError("code")
    return codes[0]


class HealthServer:
    """Reauth: consent URLs when OAuth clients are configured; finish exchanges codes and stores refresh tokens."""

    def __init__(
        self,
        peers: PeerAuthenticator,
        *,
        client_for: Callable[[str], dict[str, str] | None] | None = None,
        store_refresh: Callable[[str, str], None] | None = None,
        connected: dict[str, bool] | None = None,
        redirect_uri: str = DEFAULT_REDIRECT_URI,
        clock_ms: Callable[[], int] | None = None,
    ) -> None:
        self._peers = peers
        self._client_for = client_for or (lambda _v: None)
        self._store_refresh = store_refresh
        self._connected = connected or {"withings": False, "oura": False, "hevy": False}
        self._redirect_uri = redirect_uri
        self._clock = clock_ms or _now_ms
        self._flows: dict[str, dict[str, Any]] = {}
        self._lock = asyncio.Lock()
        self._server: asyncio.Server | None = None

    async def listen_path(
        self, path: Path | None = None, mode: int = 0o660, *, sock: socket.socket | None = None
    ) -> None:
        if (path is None) == (sock is None):
            raise ValueError("give exactly one of path and sock")
        if sock is not None:
            self._server = await asyncio.start_unix_server(
                self._handle, sock=sock, limit=MAX_REQUEST_BYTES, cleanup_socket=False
            )
        elif path is not None:
            self._server = await asyncio.start_unix_server(self._handle, path=str(path), limit=MAX_REQUEST_BYTES)
            await asyncio.to_thread(path.chmod, mode)

    async def close(self) -> None:
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            sock = writer.get_extra_info("socket")
            try:
                if sock is None:
                    raise PeerCredentialError("no socket")
                peer = self._peers.identify(sock)
            except PeerCredentialError:
                peer = None
            if peer != UI_PEER:
                log.warning("refused health connection from a non-ui peer")
                writer.write(_reply(ok=False, code="PEER_REJECTED"))
                await writer.drain()
                return
            while True:
                try:
                    line = await asyncio.wait_for(reader.readuntil(b"\n"), IDLE_TIMEOUT_S)
                except asyncio.LimitOverrunError:
                    writer.write(_reply(ok=False, code="INVALID_MESSAGE"))
                    await writer.drain()
                    return
                except asyncio.IncompleteReadError:
                    return
                writer.write(await self.dispatch(line))
                await writer.drain()
        except (ConnectionError, TimeoutError):
            pass
        finally:
            with contextlib.suppress(Exception):
                writer.close()
                await writer.wait_closed()

    async def dispatch(self, line: bytes) -> bytes:
        try:
            req = json.loads(line.decode("utf-8").strip())
        except (UnicodeDecodeError, ValueError):
            return _reply(ok=False, code="INVALID_MESSAGE")
        if not isinstance(req, dict):
            return _reply(ok=False, code="INVALID_MESSAGE")
        op = req.get("op")
        async with self._lock:
            if op == "ping":
                return _reply(
                    ok=True,
                    withings=bool(self._connected.get("withings")),
                    oura=bool(self._connected.get("oura")),
                    hevy=bool(self._connected.get("hevy")),
                )
            if op in ("reauth.start", "reauth.finish", "reauth.cancel", "reauth.status"):
                vendor = req.get("vendor")
                if vendor not in VENDORS:
                    return _reply(ok=False, code="UNKNOWN_VENDOR")
                if op == "reauth.start":
                    return self._start(str(vendor))
                flow = self._flows.get(str(vendor))
                flow_id = req.get("flow_id")
                if op == "reauth.status":
                    if flow is None or not isinstance(flow_id, str) or flow.get("flow_id") != flow_id:
                        return _reply(ok=False, code="UNKNOWN_FLOW")
                    return _reply(
                        ok=True,
                        status=flow["status"],
                        flow_id=flow["flow_id"],
                        vendor=vendor,
                        expires_at=flow["expires_at"],
                    )
                if op == "reauth.cancel":
                    if flow is not None and isinstance(flow_id, str) and flow.get("flow_id") == flow_id:
                        self._flows.pop(str(vendor), None)
                    return _reply(ok=True)
                if op == "reauth.finish":
                    return await self._finish(str(vendor), req)
            return _reply(ok=False, code="INVALID_MESSAGE")

    def _start(self, vendor: str) -> bytes:
        client = self._client_for(vendor)
        if client is None:
            return _reply(ok=False, code="NOT_AVAILABLE", message=f"{vendor} OAuth client not configured")
        state = secrets.token_urlsafe(24)
        redirect_uri = client.get("redirect_uri") or self._redirect_uri
        if vendor == "withings":
            url = withings_consent_url(client["client_id"], redirect_uri, state)
        else:
            url = oura_consent_url(client["client_id"], redirect_uri, state)
        now = self._clock()
        flow_id = f"h-{vendor}-{now}"
        self._flows[vendor] = {
            "flow_id": flow_id,
            "status": "consent",
            "expires_at": now + FLOW_TTL_MS,
            "consent_url": url,
            "state": state,
            "redirect_uri": redirect_uri,
        }
        return _reply(ok=True, flow_id=flow_id, consent_url=url, vendor=vendor, expires_at=now + FLOW_TTL_MS)

    async def _finish(self, vendor: str, req: dict[str, Any]) -> bytes:
        flow = self._flows.get(vendor)
        flow_id = req.get("flow_id")
        redirect = req.get("redirect_url")
        if flow is None or not isinstance(flow_id, str) or flow.get("flow_id") != flow_id:
            return _reply(ok=False, code="UNKNOWN_FLOW")
        if self._clock() > int(flow["expires_at"]):
            self._flows.pop(vendor, None)
            return _reply(ok=False, code="EXPIRED")
        if not isinstance(redirect, str) or not 1 <= len(redirect) <= MAX_REDIRECT:
            return _reply(ok=False, code="INVALID_MESSAGE")
        client = self._client_for(vendor)
        if client is None or self._store_refresh is None:
            return _reply(ok=False, code="NOT_AVAILABLE")
        try:
            code = _code_from_redirect(redirect, str(flow["state"]))
        except ValueError:
            return _reply(ok=False, code="REAUTH_INVALID")
        redirect_uri = str(flow["redirect_uri"])
        try:
            if vendor == "withings":
                tokens = await asyncio.to_thread(
                    exchange_withings_code,
                    client["client_id"],
                    client["client_secret"],
                    code,
                    redirect_uri,
                )
            else:
                tokens = await asyncio.to_thread(
                    exchange_oura_code,
                    client["client_id"],
                    client["client_secret"],
                    code,
                    redirect_uri,
                )
        except (OSError, ValueError, UnicodeDecodeError):
            log.warning("%s reauth exchange failed", vendor)
            return _reply(ok=False, code="NOT_AVAILABLE", message="token exchange failed")
        try:
            self._store_refresh(vendor, tokens["refresh_token"])
        except OSError:
            return _reply(ok=False, code="NOT_AVAILABLE", message="could not store refresh token")
        self._connected[vendor] = True
        self._flows.pop(vendor, None)
        expires_at = self._clock() + 7 * 24 * 3600 * 1000
        return _reply(ok=True, expires_at=expires_at, vendor=vendor)
