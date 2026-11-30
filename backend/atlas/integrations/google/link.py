"""atlas-ui's client for ``google.sock`` (services.md 1.8.0). Stdlib only.

One request per connection. The pasted redirect address is sent once and never kept or logged here.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any, Final

CALL_TIMEOUT_S: Final = 30.0  # finish: the code exchange, a refresh and the profile call, through the proxy on the Pi
READ_LIMIT: Final = 64 * 1024
CODES: Final = frozenset(
    {
        "REAUTH_INVALID",
        "UNKNOWN_FLOW",
        "EXPIRED",
        "GOOGLE_REFUSED",
        "ACCOUNT_CHANGED",
        "RATE_LIMITED",
        "NOT_AVAILABLE",
        "INVALID_MESSAGE",
    }
)
Json = dict[str, Any]


class GoogleClient:
    """Each call returns ``(code, message, reply)``: code None on success, else a contract code."""

    def __init__(self, path: Path) -> None:
        self._path = path

    async def call(self, op: str, **fields: Any) -> tuple[str | None, str | None, Json]:
        reply = await self._call({"op": op, **fields})
        if reply is not None and reply.get("ok") is True:
            return None, None, reply
        if reply is None:
            return "NOT_AVAILABLE", "Google sign-in isn't reachable", {}
        code, message = reply.get("code"), reply.get("message")
        code = code if isinstance(code, str) and code in CODES else "NOT_AVAILABLE"
        return code, (message[:200] if isinstance(message, str) else None), {}

    async def _call(self, req: Json) -> Json | None:
        try:
            reader, writer = await asyncio.wait_for(
                asyncio.open_unix_connection(str(self._path), limit=READ_LIMIT), 2.0
            )
        except (OSError, TimeoutError):
            return None
        try:
            writer.write(json.dumps(req, ensure_ascii=False).encode("utf-8") + b"\n")
            await writer.drain()
            line = await asyncio.wait_for(reader.readline(), CALL_TIMEOUT_S)
            reply = json.loads(line)
        except (OSError, TimeoutError, ValueError):
            return None
        finally:
            writer.close()
        return reply if isinstance(reply, dict) else None
