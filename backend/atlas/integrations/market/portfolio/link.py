"""atlas-ui's client for ``market.sock`` (services.md 1.8.1). Stdlib only: atlas-ui doesn't ship ``cryptography``.

One request per connection. The passphrase and the CSV text are sent once and never kept or logged here.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any, Final

CALL_TIMEOUT_S: Final = 10.0
IMPORT_TIMEOUT_S: Final = 8.0  # parsing a large export on the Pi; under the HUD's 10 s wait for an answer
READ_LIMIT: Final = 1024 * 1024  # a preview of 300 changes is well under this
CODES: Final = frozenset({"BAD_PASSPHRASE", "RATE_LIMITED", "NOT_AVAILABLE", "INVALID_MESSAGE"})
IMPORT_CODES: Final = frozenset(
    {"PORTFOLIO_LOCKED", "RATE_LIMITED", "IMPORT_INVALID", "UNKNOWN_IMPORT", "NOT_AVAILABLE", "INVALID_MESSAGE"}
)
RULE_CODES: Final = frozenset(
    {"PORTFOLIO_LOCKED", "RATE_LIMITED", "RULE_INVALID", "UNKNOWN_RULE", "NOT_AVAILABLE", "INVALID_MESSAGE"}
)
REFRESH_CODES: Final = frozenset({"RATE_LIMITED", "BUSY", "NOT_AVAILABLE", "INVALID_MESSAGE"})
REFRESH_TIMEOUT_S: Final = 120.0  # owner 2026-12-02: past this, a round still running is not NOT_AVAILABLE
Json = dict[str, Any]


class MarketClient:
    """atlas-ui's side. Returns the contract code (None on success), plus atlas-market's short message."""

    def __init__(self, path: Path) -> None:
        self._path = path

    async def _call(
        self, req: Json, reply_within_s: float = CALL_TIMEOUT_S, *, running_on_timeout: bool = False
    ) -> Json | None:
        try:
            reader, writer = await asyncio.wait_for(
                asyncio.open_unix_connection(str(self._path), limit=READ_LIMIT), 2.0
            )
        except (OSError, TimeoutError):
            return None
        try:
            writer.write(json.dumps(req, ensure_ascii=False).encode("utf-8") + b"\n")  # review N4
            await writer.drain()
            try:
                line = await asyncio.wait_for(reader.readline(), reply_within_s)
            except TimeoutError:
                # The server answers when the round ends. No answer yet means that round is still
                # running (owner 2026-12-02): do not turn the wait into NOT_AVAILABLE.
                return {"ok": True} if running_on_timeout else None
            reply = json.loads(line)
        except (OSError, ValueError):
            return None
        finally:
            writer.close()
        return reply if isinstance(reply, dict) else None

    async def unlock(self, passphrase: str) -> str | None:
        reply = await self._call({"op": "portfolio.unlock", "passphrase": passphrase})
        if reply is not None and reply.get("ok") is True:
            return None
        code = reply.get("code") if reply is not None else None
        return code if isinstance(code, str) and code in CODES else "NOT_AVAILABLE"

    async def import_preview(self, csv_text: str) -> tuple[str | None, str | None, Json | None]:
        reply = await self._call({"op": "portfolio.import.preview", "csv": csv_text}, IMPORT_TIMEOUT_S)
        if reply is not None and reply.get("ok") is True and isinstance(reply.get("preview"), dict):
            return None, None, reply["preview"]
        return (*_refused(reply), None)

    async def import_decide(self, import_id: str, decision: str) -> tuple[str | None, str | None]:
        op = "portfolio.import.save" if decision == "save" else "portfolio.import.discard"
        reply = await self._call({"op": op, "import_id": import_id})
        if reply is not None and reply.get("ok") is True:
            return None, None
        return _refused(reply)

    async def alert_rule(self, change: Json) -> tuple[str | None, str | None]:
        """One events.v1 ``PortfolioAlertRule`` (already validated against the contract by atlas-ui)."""
        reply = await self._call({"op": "portfolio.alert_rule", **change})
        if reply is not None and reply.get("ok") is True:
            return None, None
        return _refused(reply, RULE_CODES)

    async def markets_refresh(self, *, timeout_s: float = REFRESH_TIMEOUT_S) -> tuple[str | None, str | None]:
        """One quote round now (events.v1 1.9.0). Panels update when it finishes.

        A read that outlasts ``timeout_s`` is a round still running, not ``NOT_AVAILABLE``
        (owner 2026-12-02). A socket that never connects stays ``NOT_AVAILABLE``.
        """
        reply = await self._call({"op": "markets.refresh"}, timeout_s, running_on_timeout=True)
        if reply is not None and reply.get("ok") is True:
            return None, None
        return _refused(reply, REFRESH_CODES)


def _refused(reply: Json | None, codes: frozenset[str] = IMPORT_CODES) -> tuple[str, str | None]:
    if reply is None:
        return "NOT_AVAILABLE", "The portfolio service isn't reachable"
    code, message = reply.get("code"), reply.get("message")
    code = code if isinstance(code, str) and code in codes else "NOT_AVAILABLE"
    return code, message[:200] if isinstance(message, str) else None
