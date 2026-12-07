"""``/run/atlas/mcp.sock`` handler (contracts/services.md: atlas-core only)."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import socket
from pathlib import Path
from typing import Any, Final

from atlas.audit.peercred import PeerCredentialError, PeerCredentials, UserDirectory, actor_for_peer
from atlas.core.schema import strict_json_loads
from atlas.mcp.service import McpService

log = logging.getLogger("atlas.mcp.server")

ALLOWED_PEER: Final = "atlas-core"
IDLE_TIMEOUT_S: Final = 60.0
MAX_REQUEST_BYTES: Final = 16_384


def _reply(**fields: Any) -> bytes:
    return json.dumps(fields, separators=(",", ":"), ensure_ascii=False).encode() + b"\n"


class McpServer:
    def __init__(self, service: McpService, creds: PeerCredentials, users: UserDirectory) -> None:
        self._service = service
        self._creds = creds
        self._users = users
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
                actor = actor_for_peer(sock, self._creds, self._users)
            except PeerCredentialError:
                actor = None
            if actor != ALLOWED_PEER:
                log.warning("refused an mcp connection from a peer other than atlas-core")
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
            req = strict_json_loads(line.decode("utf-8").strip(), max_bytes=MAX_REQUEST_BYTES)
        except (UnicodeDecodeError, ValueError):
            return _reply(ok=False, code="INVALID_MESSAGE")
        if not isinstance(req, dict):
            return _reply(ok=False, code="INVALID_MESSAGE")
        op = req.get("op")
        async with self._lock:
            if op == "ping":
                return _reply(ok=True)
            if op == "list_tools":
                return _reply(ok=True, tools=self._service.list_tools())
            if op == "call_tool":
                name = req.get("name")
                args = req.get("args")
                if not isinstance(name, str):
                    return _reply(ok=False, code="INVALID_MESSAGE")
                if args is not None and not isinstance(args, dict):
                    return _reply(ok=False, code="INVALID_ARGS")
                return _reply(**(await self._service.call_tool(name, args)))
            return _reply(ok=False, code="INVALID_MESSAGE")
