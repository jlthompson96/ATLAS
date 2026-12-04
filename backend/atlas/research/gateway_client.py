"""Client for ``/run/atlas/egress-research.sock`` implementing ``ResearchGateway``."""

from __future__ import annotations

import asyncio
import base64
import json
from pathlib import Path
from typing import Any, Final

from atlas.egress.research_api import (
    FetchRequest,
    FetchResult,
    GatewayError,
    ResearchGateway,
    SearchHit,
    SearchRequest,
)

DEFAULT_RESEARCH_SOCKET: Final = Path("/run/atlas/egress-research.sock")
CALL_TIMEOUT_S: Final = 60.0
READ_LIMIT: Final = 1024 * 1024


class RemoteResearchGateway(ResearchGateway):
    """Forwards ``ResearchGateway`` calls over ``/run/atlas/egress-research.sock``."""

    def __init__(self, socket_path: Path = DEFAULT_RESEARCH_SOCKET) -> None:
        self._path = socket_path

    def _call_sync(self, req: dict[str, Any]) -> dict[str, Any]:
        import socket

        line = json.dumps(req, separators=(",", ":")).encode("utf-8") + b"\n"
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
            sock.settimeout(CALL_TIMEOUT_S)
            sock.connect(str(self._path))
            sock.sendall(line)
            buf = bytearray()
            while len(buf) < READ_LIMIT:
                chunk = sock.recv(4096)
                if not chunk:
                    break
                buf.extend(chunk)
                if b"\n" in chunk:
                    break
        if not buf:
            raise GatewayError("EGRESS_UNAVAILABLE")
        reply = json.loads(bytes(buf).split(b"\n", 1)[0])
        if not isinstance(reply, dict):
            raise GatewayError("EGRESS_UNAVAILABLE")
        if not reply.get("ok"):
            raise GatewayError(str(reply.get("code", "EGRESS_ERROR")), reason=reply.get("reason"))
        return reply

    async def _call_async(self, req: dict[str, Any]) -> dict[str, Any]:
        reader, writer = await asyncio.wait_for(
            asyncio.open_unix_connection(str(self._path), limit=READ_LIMIT),
            timeout=5.0,
        )
        try:
            writer.write(json.dumps(req, separators=(",", ":")).encode("utf-8") + b"\n")
            await writer.drain()
            raw = await asyncio.wait_for(reader.readline(), CALL_TIMEOUT_S)
        finally:
            writer.close()
        if not raw:
            raise GatewayError("EGRESS_UNAVAILABLE")
        reply = json.loads(raw)
        if not isinstance(reply, dict):
            raise GatewayError("EGRESS_UNAVAILABLE")
        if not reply.get("ok"):
            raise GatewayError(str(reply.get("code", "EGRESS_ERROR")), reason=reply.get("reason"))
        return reply

    def issue(self, task_id: str, *, unattended: bool = False) -> str:
        reply = self._call_sync({"op": "issue", "task_id": task_id, "unattended": unattended})
        return str(reply["token"])

    def revoke(self, token: str) -> None:
        self._call_sync({"op": "revoke", "token": token})

    def allow_url(self, task_id: str, url: str) -> None:
        self._call_sync({"op": "allow_url", "task_id": task_id, "url": url})

    async def search(self, request: SearchRequest) -> list[SearchHit]:
        reply = await self._call_async(
            {"op": "search", "task_id": request.task_id, "query": request.query, "token": request.token}
        )
        hits = reply.get("hits", [])
        return [SearchHit(url=str(h["url"]), title=str(h["title"]), snippet=str(h["snippet"])) for h in hits]

    async def fetch(self, request: FetchRequest) -> FetchResult:
        reply = await self._call_async(
            {"op": "fetch", "task_id": request.task_id, "url": request.url, "token": request.token}
        )
        body = base64.b64decode(str(reply["body_b64"]).encode("ascii"))
        return FetchResult(
            url=str(reply["url"]),
            status=int(reply["status"]),
            content_sha256=str(reply["content_sha256"]),
            body=body,
            tainted=bool(reply.get("tainted", True)),
        )
