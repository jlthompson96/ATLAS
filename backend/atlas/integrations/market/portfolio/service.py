"""atlas-market's portfolio half: unlock, valuation on every market round, and ``market.sock`` (services.md 1.7.0).

SECURITY-CRITICAL (portfolio encryption, PLAN.md §2.16 D21): reviewer agent before every merge.

* ``portfolio.unlock`` arrives from atlas-ui only (kernel-checked peer) and is answered ``ok``, ``BAD_PASSPHRASE``,
  ``RATE_LIMITED`` or ``NOT_AVAILABLE`` (no portfolio file yet). The passphrase is never logged or stored; the key
  lives in the ``Vault`` until the process ends.
* **Rate limit, enforced here** (the process that holds the secret): after 5 wrong passphrases, unlocking is
  refused for 5 minutes without trying. Failures are only forgotten by a correct passphrase, so after the lockout a
  single further failure locks again. In RAM: a restart resets it, which Argon2id's cost per guess makes acceptable.
* The panel is published ``secret`` and unredacted; atlas-ui redacts it per device (privacy mode, §4.6).
* After unlocking, the holdings' symbols are handed to ``on_holdings`` so the market poller requests them as hidden
  symbols (D22); they are never shown in the Markets panel. Symbols that only have alert rules go the same way.
* Alert rules (``alerts``) are checked on every publish; what fired today goes in the panel's ``alerts``.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import socket
import stat
import time
from collections.abc import Awaitable, Callable, Mapping
from pathlib import Path
from typing import Any, Final

from atlas.audit.peercred import PeerCredentialError
from atlas.integrations.market.portfolio.alerts import AlertEngine
from atlas.integrations.market.portfolio.link import CALL_TIMEOUT_S, MarketClient
from atlas.integrations.market.portfolio.model import Portfolio, figures, panel, valuation
from atlas.integrations.market.portfolio.vault import BadPassphrase, Vault
from atlas.integrations.market.twelvedata import RawQuote
from atlas.uipeer import UI_PEER, PeerAuthenticator

log = logging.getLogger("atlas.market.portfolio")
Json = dict[str, Any]
Publish = Callable[[Json], Awaitable[None]]
PublishFigures = Callable[[Json | None], Awaitable[None]]  # core.sock portfolio.figures (None: locked)
OnHoldings = Callable[[tuple[str, ...]], None]

MAX_FAILURES: Final = 5
LOCKOUT_S: Final = 300.0
MAX_LINE: Final = 8192  # a 1024-character passphrase, JSON-escaped

__all__ = ["MarketClient", "MarketServer", "PortfolioService", "UnlockLimiter"]


class UnlockLimiter:
    def __init__(self, monotonic: Callable[[], float] = time.monotonic) -> None:
        self._mono = monotonic
        self._failures = 0
        self._until = 0.0

    def locked(self) -> bool:
        return self._mono() < self._until

    def failure(self) -> None:
        self._failures += 1
        if self._failures >= MAX_FAILURES:
            self._until = self._mono() + LOCKOUT_S

    def success(self) -> None:
        self._failures, self._until = 0, 0.0


class PortfolioService:
    def __init__(
        self,
        vault: Vault,
        publish: Publish,
        *,
        on_holdings: OnHoldings | None = None,
        publish_figures: PublishFigures | None = None,
        clock: Callable[[], int] = lambda: time.time_ns() // 1_000_000,
        limiter: UnlockLimiter | None = None,
    ) -> None:
        self._vault = vault
        self._publish = publish
        self._on_holdings = on_holdings
        self._publish_figures = publish_figures
        self._clock = clock
        self._limiter = limiter or UnlockLimiter()
        self._lock = asyncio.Lock()
        self.portfolio: Portfolio | None = None
        self._quotes: dict[str, RawQuote] = {}
        self._alerts = AlertEngine()

    @property
    def unlocked(self) -> bool:
        return self.portfolio is not None

    async def start(self) -> None:
        """Publish "Locked" if there is a portfolio file (nothing otherwise: the HUD says "No portfolio data")."""
        if self._vault.exists:
            await self._publish(panel({"locked": True}, self._clock()))

    async def unlock(self, passphrase: str) -> str | None:
        """None on success, else the contract code. One unlock at a time."""
        async with self._lock:
            if self._limiter.locked():
                return "RATE_LIMITED"
            if not self._vault.exists:
                return "NOT_AVAILABLE"
            was_unlocked = self.unlocked
            try:
                doc = await asyncio.to_thread(self._vault.unlock, passphrase)
                portfolio = Portfolio.from_json(doc)
            except BadPassphrase:
                self._limiter.failure()
                log.warning("portfolio unlock: wrong passphrase")
                return "BAD_PASSPHRASE"
            except Exception as exc:  # a corrupt document, an encoding error, Argon2 failing: never a traceback
                if not was_unlocked:  # an earlier good unlock stays as it was (review N2)
                    self._vault.lock()
                log.error("portfolio unlock failed: %s", type(exc).__name__)
                return "NOT_AVAILABLE"
            self._limiter.success()
            self.portfolio = portfolio
            n = sum(len(a.positions) for a in portfolio.accounts)
            log.info("portfolio unlocked: %d accounts, %d positions", len(portfolio.accounts), n)
        try:
            if self._on_holdings is not None:
                self._on_holdings(tuple(sorted({*portfolio.priced_symbols, *portfolio.alerts.symbols})))
            await self.publish()
        except Exception as exc:  # unlocked is unlocked; the panel catches up on the next market round
            log.error("portfolio publish after unlock failed: %s", type(exc).__name__)
        return None

    async def on_quotes(self, quotes: Mapping[str, RawQuote], now_ms: int) -> None:
        """Every good market round (``MarketPoller(on_quotes=...)``)."""
        self._quotes = dict(quotes)
        if self.unlocked:
            await self.publish(now_ms)

    async def publish(self, now_ms: int | None = None) -> None:
        now = self._clock() if now_ms is None else now_ms
        if self.portfolio is None:
            return
        try:
            data = valuation(self.portfolio, self._quotes, now)
            per_holding = figures(self.portfolio, self._quotes, now)
        except Exception as exc:  # a bad quote must not take the market loop down (review S2); log no values
            log.error("portfolio valuation failed: %s", type(exc).__name__)
            return
        try:
            fired = self._alerts.check(self.portfolio, self._quotes, now)
        except Exception as exc:  # alerts are extra: the panel still publishes without them
            log.error("portfolio alerts failed: %s", type(exc).__name__)
            fired = []
        if fired:
            data["alerts"] = [f.to_json() for f in fired]
        await self._publish(panel(data, now))
        if self._publish_figures is not None:
            await self._publish_figures(per_holding)


# --- market.sock ---------------------------------------------------------------------------------------------


class MarketServer:
    """``/run/atlas/market.sock``: one request per connection, ``{"op": "portfolio.unlock", "passphrase": ...}``."""

    def __init__(self, service: PortfolioService, peers: PeerAuthenticator) -> None:
        self._service = service
        self._peers = peers
        self._server: asyncio.Server | None = None

    async def start(self, path: Path | None = None, *, sock: socket.socket | None = None) -> None:
        if (path is None) == (sock is None):
            raise ValueError("give exactly one of path and sock")
        if sock is not None:
            self._server = await asyncio.start_unix_server(
                self._client, sock=sock, limit=MAX_LINE, cleanup_socket=False
            )
        elif path is not None:
            _remove_stale_socket(path)
            old = os.umask(0o117)  # 0660: the socket's group is the access control
            try:
                self._server = await asyncio.start_unix_server(self._client, path=str(path), limit=MAX_LINE)
            finally:
                os.umask(old)

    async def stop(self) -> None:
        if self._server is not None:
            self._server.close()
            with contextlib.suppress(Exception):
                await self._server.wait_closed()
            self._server = None

    async def _client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            if self._peers.identify(writer.get_extra_info("socket")) != UI_PEER:
                raise PeerCredentialError("not atlas-ui")
        except PeerCredentialError as exc:
            log.warning("refused market connection: %s", exc)
            writer.close()
            return
        try:
            try:
                line = await asyncio.wait_for(reader.readline(), CALL_TIMEOUT_S)
            except (ValueError, asyncio.LimitOverrunError, TimeoutError):
                line = b""
            try:
                reply = await self._handle(line)
            except Exception as exc:  # never a traceback (it could carry locals); never the request
                log.error("market request failed: %s", type(exc).__name__)
                reply = {"ok": False, "code": "NOT_AVAILABLE"}
            writer.write(json.dumps(reply, separators=(",", ":")).encode() + b"\n")
            await writer.drain()
        except (ConnectionError, OSError):
            pass
        finally:
            writer.close()

    async def _handle(self, line: bytes) -> Json:
        try:
            req = json.loads(line) if line else None
        except ValueError:
            req = None
        if not isinstance(req, dict):
            return {"ok": False, "code": "INVALID_MESSAGE"}
        if req.get("op") == "ping":
            return {"ok": True}
        if req.get("op") == "portfolio.unlock":
            passphrase = req.get("passphrase")
            if not isinstance(passphrase, str) or not 1 <= len(passphrase) <= 1024:
                return {"ok": False, "code": "INVALID_MESSAGE"}
            code = await self._service.unlock(passphrase)
            return {"ok": True} if code is None else {"ok": False, "code": code}
        return {"ok": False, "code": "INVALID_MESSAGE"}


def _remove_stale_socket(path: Path) -> None:
    if path.exists() or path.is_symlink():
        if not stat.S_ISSOCK(path.lstat().st_mode):
            raise RuntimeError(f"{path} exists and is not a socket")
        path.unlink()
