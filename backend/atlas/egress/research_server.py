"""Unix-socket server for ``/run/atlas/egress-research.sock`` (contracts/services.md §2).

Only ``atlas-research`` may connect (checked via kernel ``SO_PEERCRED``). Wraps ``LocalResearchGateway``
so all budgets, provenance, denylist, private-address blocks, and audit records stay inside ``atlas-egress``.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import logging
import os
import socket
import stat
from pathlib import Path
from typing import Any, Final

from atlas.audit.peercred import PeerCredentialError, PeerCredentials, UserDirectory, actor_for_peer
from atlas.egress.gateway import LocalResearchGateway
from atlas.egress.research_api import FetchRequest, GatewayError, SearchRequest

log = logging.getLogger("atlas.egress.research")

ALLOWED_PEER: Final = "atlas-research"
MAX_LINE: Final = 64 * 1024
CALL_TIMEOUT_S: Final = 60.0


def _reply(**fields: Any) -> bytes:
    return json.dumps(fields, separators=(",", ":")).encode("utf-8") + b"\n"


def _remove_stale_socket(path: Path) -> None:
    if path.exists() or path.is_symlink():
        if not stat.S_ISSOCK(path.lstat().st_mode):
            raise RuntimeError(f"{path} exists and is not a socket")
        path.unlink()


class ResearchEgressServer:
    """Serves ``LocalResearchGateway`` operations over ``egress-research.sock``."""

    def __init__(
        self,
        gateway: LocalResearchGateway,
        creds: PeerCredentials,
        users: UserDirectory,
    ) -> None:
        self._gateway = gateway
        self._creds = creds
        self._users = users
        self._server: asyncio.Server | None = None

    async def start(self, path: Path | None = None, *, sock: socket.socket | None = None) -> None:
        if (path is None) == (sock is None):
            raise ValueError("give exactly one of path and sock")
        if sock is not None:
            self._server = await asyncio.start_unix_server(
                self._handle, sock=sock, limit=MAX_LINE, cleanup_socket=False
            )
        elif path is not None:
            await asyncio.to_thread(_remove_stale_socket, path)
            old = os.umask(0o117)
            try:
                self._server = await asyncio.start_unix_server(self._handle, path=str(path), limit=MAX_LINE)
            finally:
                os.umask(old)

    async def close(self) -> None:
        if self._server is not None:
            self._server.close()
            with contextlib.suppress(Exception):
                await self._server.wait_closed()
            self._server = None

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
                log.warning("refused egress-research connection from non-research peer")
                writer.write(_reply(ok=False, code="PEER_REJECTED"))
                await writer.drain()
                return
            while True:
                try:
                    line = await asyncio.wait_for(reader.readline(), CALL_TIMEOUT_S)
                except (ValueError, asyncio.LimitOverrunError):
                    writer.write(_reply(ok=False, code="INVALID_MESSAGE"))
                    await writer.drain()
                    return
                if not line:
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
            req = json.loads(line)
        except ValueError:
            return _reply(ok=False, code="INVALID_MESSAGE")
        if not isinstance(req, dict):
            return _reply(ok=False, code="INVALID_MESSAGE")
        op = req.get("op")
        if op == "ping":
            return _reply(ok=True)
        try:
            if op == "issue":
                task_id = req.get("task_id")
                unattended = bool(req.get("unattended", False))
                if not isinstance(task_id, str) or not 1 <= len(task_id) <= 64:
                    return _reply(ok=False, code="INVALID_MESSAGE")
                token = self._gateway.issue(task_id, unattended=unattended)
                return _reply(ok=True, token=token)
            if op == "revoke":
                rev_tok = req.get("token")
                if not isinstance(rev_tok, str) or not rev_tok:
                    return _reply(ok=False, code="INVALID_MESSAGE")
                self._gateway.revoke(rev_tok)
                return _reply(ok=True)
            if op == "allow_url":
                task_id, url = req.get("task_id"), req.get("url")
                if not isinstance(task_id, str) or not isinstance(url, str):
                    return _reply(ok=False, code="INVALID_MESSAGE")
                self._gateway.allow_url(task_id, url)
                return _reply(ok=True)
            if op == "search":
                task_id, query, token = req.get("task_id"), req.get("query"), req.get("token", "")
                if not isinstance(task_id, str) or not isinstance(query, str) or not isinstance(token, str):
                    return _reply(ok=False, code="INVALID_MESSAGE")
                hits = await self._gateway.search(SearchRequest(task_id=task_id, query=query, token=token))
                return _reply(
                    ok=True,
                    hits=[{"url": h.url, "title": h.title, "snippet": h.snippet} for h in hits],
                )
            if op == "fetch":
                task_id, url, token = req.get("task_id"), req.get("url"), req.get("token", "")
                if not isinstance(task_id, str) or not isinstance(url, str) or not isinstance(token, str):
                    return _reply(ok=False, code="INVALID_MESSAGE")
                res = await self._gateway.fetch(FetchRequest(task_id=task_id, url=url, token=token))
                return _reply(
                    ok=True,
                    url=res.url,
                    status=res.status,
                    content_sha256=res.content_sha256,
                    body_b64=base64.b64encode(res.body).decode("ascii"),
                    tainted=res.tainted,
                )
        except GatewayError as exc:
            return _reply(ok=False, code=exc.code, reason=exc.reason)
        return _reply(ok=False, code="INVALID_MESSAGE")
