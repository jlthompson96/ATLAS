"""atlas-core client for ``/run/atlas/mcp.sock``."""

from __future__ import annotations

import asyncio
import contextlib
import json
from pathlib import Path
from typing import Any


class SocketMcpLink:
    def __init__(self, path: Path, timeout_s: float = 30.0) -> None:
        self._path = path
        self._timeout = timeout_s

    async def call(self, op: str, **fields: Any) -> dict[str, Any]:
        envelope = {"op": op, **fields}
        data = json.dumps(envelope, separators=(",", ":"), ensure_ascii=False).encode("utf-8") + b"\n"
        try:
            reader, writer = await asyncio.wait_for(asyncio.open_unix_connection(str(self._path)), self._timeout)
        except (OSError, TimeoutError):
            return {"ok": False, "code": "NOT_AVAILABLE"}
        try:
            writer.write(data)
            await writer.drain()
            line = await asyncio.wait_for(reader.readuntil(b"\n"), self._timeout)
            reply = json.loads(line)
        except (OSError, TimeoutError, asyncio.IncompleteReadError, asyncio.LimitOverrunError, ValueError):
            return {"ok": False, "code": "NOT_AVAILABLE"}
        finally:
            writer.close()
            with contextlib.suppress(Exception):
                await writer.wait_closed()
        return reply if isinstance(reply, dict) else {"ok": False, "code": "NOT_AVAILABLE"}
