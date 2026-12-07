"""``/run/atlas/health.sock`` (atlas-ui only): ping + vendor reauth stubs."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import socket
import time
from pathlib import Path
from typing import Any, Final

from atlas.audit.peercred import PeerCredentialError
from atlas.uipeer import UI_PEER, PeerAuthenticator

log = logging.getLogger("atlas.health.server")

VENDORS: Final = frozenset({"withings", "oura"})
IDLE_TIMEOUT_S: Final = 60.0
MAX_REQUEST_BYTES: Final = 8_192
FLOW_TTL_MS: Final = 10 * 60 * 1000


def _reply(**fields: Any) -> bytes:
    return json.dumps(fields, separators=(",", ":"), ensure_ascii=False).encode() + b"\n"


def _now_ms() -> int:
    return time.time_ns() // 1_000_000


class HealthServer:
    """Reauth: returns consent URLs only when OAuth clients are configured; otherwise NOT_AVAILABLE."""

    def __init__(
        self,
        peers: PeerAuthenticator,
        *,
        consent_urls: dict[str, str] | None = None,
        connected: dict[str, bool] | None = None,
    ) -> None:
        self._peers = peers
        self._consent = consent_urls or {}
        self._connected = connected or {"withings": False, "oura": False}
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
                    ok=True, withings=self._connected.get("withings", False), oura=self._connected.get("oura", False)
                )
            if op in ("reauth.start", "reauth.finish", "reauth.cancel", "reauth.status"):
                vendor = req.get("vendor")
                if vendor not in VENDORS:
                    return _reply(ok=False, code="UNKNOWN_VENDOR")
                if op == "reauth.start":
                    url = self._consent.get(vendor)
                    if not url:
                        return _reply(ok=False, code="NOT_AVAILABLE", message=f"{vendor} OAuth client not configured")
                    flow_id = f"h-{vendor}-{_now_ms()}"
                    self._flows[vendor] = {
                        "flow_id": flow_id,
                        "status": "consent",
                        "expires_at": _now_ms() + FLOW_TTL_MS,
                        "consent_url": url,
                    }
                    return _reply(ok=True, flow_id=flow_id, consent_url=url, vendor=vendor)
                flow = self._flows.get(vendor)
                if op == "reauth.status":
                    if flow is None:
                        return _reply(ok=False, code="UNKNOWN_FLOW")
                    return _reply(ok=True, status=flow["status"], flow_id=flow["flow_id"], vendor=vendor)
                if op == "reauth.cancel":
                    self._flows.pop(vendor, None)
                    return _reply(ok=True)
                # finish: full code exchange lands in a later change once OAuth apps exist.
                return _reply(
                    ok=False,
                    code="NOT_AVAILABLE",
                    message="Paste finish for health OAuth is not wired until client apps are registered",
                )
            return _reply(ok=False, code="INVALID_MESSAGE")
