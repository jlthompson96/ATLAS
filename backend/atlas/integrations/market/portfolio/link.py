"""atlas-ui's client for ``market.sock`` (services.md 1.7.0). Stdlib only: atlas-ui doesn't ship ``cryptography``.

One request per connection; the passphrase is sent once and never kept or logged here.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Final

CALL_TIMEOUT_S: Final = 10.0
CODES: Final = frozenset({"BAD_PASSPHRASE", "RATE_LIMITED", "NOT_AVAILABLE", "INVALID_MESSAGE"})


class MarketClient:
    """atlas-ui's side. Returns the contract code, or None on success."""

    def __init__(self, path: Path) -> None:
        self._path = path

    async def unlock(self, passphrase: str) -> str | None:
        try:
            reader, writer = await asyncio.wait_for(asyncio.open_unix_connection(str(self._path)), 2.0)
        except (OSError, TimeoutError):
            return "NOT_AVAILABLE"
        try:
            writer.write(json.dumps({"op": "portfolio.unlock", "passphrase": passphrase}).encode() + b"\n")
            await writer.drain()
            line = await asyncio.wait_for(reader.readline(), CALL_TIMEOUT_S)
            reply = json.loads(line)
        except (OSError, TimeoutError, ValueError):
            return "NOT_AVAILABLE"
        finally:
            writer.close()
        if isinstance(reply, dict) and reply.get("ok") is True:
            return None
        code = reply.get("code") if isinstance(reply, dict) else None
        return (
            code if code in ("BAD_PASSPHRASE", "RATE_LIMITED", "NOT_AVAILABLE", "INVALID_MESSAGE") else "NOT_AVAILABLE"
        )
