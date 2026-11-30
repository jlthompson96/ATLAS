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
* **Value history** (events.v1 1.6.0): after each trading day's close, the first good round whose quotes are from
  that session adds one point (date, value, cost basis) to the encrypted document: one small vault write a trading
  day, only while unlocked (locked days are gaps). The startup round on a weekend records the Friday it missed.
* **CSV import from the HUD** (events.v1 1.4.0, services.md 1.7.1): ``portfolio.import.preview`` parses the CSV text
  in memory (never written, never logged) and keeps one pending import for 10 minutes; ``portfolio.import.save``
  writes it to the vault (alert rules kept), adds new holdings to the request set (D22, as the terminal import does)
  and republishes; ``portfolio.import.discard`` forgets it. Only while unlocked; at most 10 previews in 10 minutes.
  atlas-ui checks the device, privacy mode and the step-up PIN before it asks for a save.
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import json
import logging
import os
import re
import secrets
import socket
import stat
import time
from collections.abc import Awaitable, Callable, Mapping
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, Final

from atlas.audit.peercred import PeerCredentialError
from atlas.integrations.market import requestset
from atlas.integrations.market.calendar import EASTERN, last_close_before
from atlas.integrations.market.portfolio.alerts import AlertEngine
from atlas.integrations.market.portfolio.fidelity import ImportError_, diff, parse_positions, quantity_text
from atlas.integrations.market.portfolio.link import CALL_TIMEOUT_S, MarketClient
from atlas.integrations.market.portfolio.model import HistoryPoint, Portfolio, figures, panel, valuation
from atlas.integrations.market.portfolio.vault import BadPassphrase, Vault, VaultError
from atlas.integrations.market.twelvedata import SYMBOL_RE, RawQuote
from atlas.uipeer import UI_PEER, PeerAuthenticator

log = logging.getLogger("atlas.market.portfolio")
Json = dict[str, Any]
Publish = Callable[[Json], Awaitable[None]]
PublishFigures = Callable[[Json | None], Awaitable[None]]  # core.sock portfolio.figures (None: locked)
OnHoldings = Callable[[tuple[str, ...]], None]

MAX_FAILURES: Final = 5
LOCKOUT_S: Final = 300.0
MAX_LINE: Final = 512 * 1024  # a 200 000-character CSV, JSON-escaped (events.v1 PortfolioImport)
MAX_CSV: Final = 200_000
PREVIEW_TTL_MS: Final = 600_000
MAX_IMPORTS: Final = 10  # previews per IMPORT_WINDOW_MS
IMPORT_WINDOW_MS: Final = 600_000
MAX_CHANGES: Final = 300  # events.v1 PortfolioPreview.changes
MAX_SKIPPED: Final = 50
IMPORT_ID_RE: Final = re.compile(r"^imp-[0-9a-f]{16}$")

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


@dataclasses.dataclass(frozen=True)
class _Pending:
    import_id: str
    portfolio: Portfolio
    expires_at: int


def _masked(number: str) -> str:
    """events.v1 ``PortfolioPreview`` account: ``…`` and the last 4 letters or digits, as ``model.mask``: nothing
    of a number that short (review nit: ``X-12`` would otherwise be shown whole)."""
    clean = re.sub(r"[^A-Za-z0-9]", "", number)
    return "\u2026" + (clean[-4:] if len(clean) > 4 else "")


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
        request_dir: Path | None = None,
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
        self._request_dir = request_dir  # market.json lives here; None: the request set isn't updated (tests)
        self._pending: _Pending | None = None
        self._previews: list[int] = []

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

    # --- CSV import from the HUD ------------------------------------------------------------------------------

    async def import_preview(self, csv_text: str) -> tuple[str | None, str | None, Json | None]:
        """(code, message, preview). On success the preview is the events.v1 ``PortfolioPreview`` payload."""
        async with self._lock:
            if self.portfolio is None:
                return "PORTFOLIO_LOCKED", "Unlock the portfolio first", None
            now = self._clock()
            self._previews = [t for t in self._previews if t > now - IMPORT_WINDOW_MS]
            if len(self._previews) >= MAX_IMPORTS:
                return "RATE_LIMITED", "Too many imports; try again in a few minutes", None
            self._previews.append(now)
            if not 1 <= len(csv_text) <= MAX_CSV:
                return "IMPORT_INVALID", "The file is empty or too large for a positions export", None
            try:
                data = csv_text.encode("utf-8")
                result = await asyncio.to_thread(
                    parse_positions, data, export_date=date.today().isoformat(), imported_at=now
                )
            except ImportError_ as exc:  # names columns and row numbers, never values (reviewed)
                return "IMPORT_INVALID", str(exc)[:200], None
            except Exception as exc:  # never a traceback, never the text
                log.warning("portfolio import: unreadable file (%s)", type(exc).__name__)
                return "IMPORT_INVALID", "The file isn't a readable Fidelity positions export", None
            # Your alert rules and value history stay.
            new = dataclasses.replace(result.portfolio, alerts=self.portfolio.alerts, history=self.portfolio.history)
            rows, unchanged = diff(self.portfolio, new)
            changes = []
            for number, symbol, before, after in rows[:MAX_CHANGES]:
                shown = symbol if SYMBOL_RE.fullmatch(symbol) else "CASH"
                changes.append(
                    {
                        "account": _masked(number),
                        "symbol": shown,
                        "before": None if before is None else quantity_text(before),
                        "after": None if after is None else quantity_text(after),
                    }
                )
            pending = _Pending(f"imp-{secrets.token_hex(8)}", new, now + PREVIEW_TTL_MS)
            self._pending = pending  # one at a time: a new preview replaces the last
            preview: Json = {
                "import_id": pending.import_id,
                "expires_at": pending.expires_at,
                "accounts": len(new.accounts),
                "positions": sum(len(a.positions) for a in new.accounts),
                "changes": changes,
                "unchanged": unchanged,
                "skipped": [{"what": what[:100], "why": why[:200]} for what, why in result.skipped[:MAX_SKIPPED]],
            }
            if new.export_date:
                preview["export_date"] = new.export_date
            log.info("portfolio import preview: %d changes, %d unchanged", len(rows), unchanged)
            return None, None, preview

    async def import_save(self, import_id: str) -> tuple[str | None, str | None]:
        async with self._lock:
            pending, now = self._pending, self._clock()
            if self.portfolio is None:
                return "PORTFOLIO_LOCKED", "Unlock the portfolio first"
            if pending is None or pending.import_id != import_id or now > pending.expires_at:
                self._pending = None if pending is not None and now > pending.expires_at else pending
                return "UNKNOWN_IMPORT", "That import has expired; drop the file again"
            new = pending.portfolio
            if (
                self._request_dir is not None
            ):  # the request set first (review S2 of the alerts): never a holding unrequested
                try:
                    await asyncio.to_thread(requestset.add_extra, self._request_dir, new.priced_symbols)
                except requestset.RequestSetError as exc:
                    log.error("portfolio import: request set refused the new symbols: %s", type(exc).__name__)
                    return "NOT_AVAILABLE", "The market request set is full or unreadable; nothing changed"
            try:
                await asyncio.to_thread(self._vault.save, new.to_json())
            except (VaultError, OSError) as exc:
                log.error("portfolio import: save failed: %s", type(exc).__name__)
                return "NOT_AVAILABLE", "The portfolio file couldn't be written; nothing changed"
            self.portfolio, self._pending = new, None
            n = sum(len(a.positions) for a in new.accounts)
            log.info("portfolio imported: %d accounts, %d positions", len(new.accounts), n)
        try:
            if self._on_holdings is not None:
                self._on_holdings(tuple(sorted({*new.priced_symbols, *new.alerts.symbols})))
            await self.publish()
        except Exception as exc:  # saved is saved; the panel catches up on the next market round
            log.error("portfolio publish after import failed: %s", type(exc).__name__)
        return None, None

    async def import_discard(self, import_id: str) -> str | None:
        async with self._lock:
            if self._pending is None or self._pending.import_id != import_id:
                return "UNKNOWN_IMPORT"
            self._pending = None
            return None

    async def on_quotes(self, quotes: Mapping[str, RawQuote], now_ms: int) -> None:
        """Every good market round (``MarketPoller(on_quotes=...)``)."""
        self._quotes = dict(quotes)
        if self.unlocked:
            await self._record_close(now_ms)
            await self.publish(now_ms)

    async def _record_close(self, now_ms: int) -> None:
        """One history point for the most recent session that has closed, if these quotes are from it."""
        async with self._lock:
            portfolio, quotes = self.portfolio, self._quotes
            if portfolio is None or not quotes:
                return
            try:
                close = last_close_before(datetime.fromtimestamp(now_ms / 1000, UTC))
                latest = max(q.as_of_ms for q in quotes.values())
                if close is None:
                    return
                day = close.astimezone(EASTERN).date().isoformat()
                quoted = datetime.fromtimestamp(latest / 1000, UTC).astimezone(EASTERN).date().isoformat()
                if quoted != day or (portfolio.history and portfolio.history[-1].date >= day):
                    return  # mid-session, stale quotes, or already recorded
                data = valuation(portfolio, quotes, now_ms)
                value = Decimal(data["total_value"])
                basis = value - Decimal(data["total_gain"]) if "total_gain" in data else None
                point = HistoryPoint(day, value, basis)
                new = dataclasses.replace(portfolio, history=(*portfolio.history, point))
                await asyncio.to_thread(self._vault.save, new.to_json())
            except Exception as exc:  # the panel still publishes; the point is tried again next round
                log.error("portfolio history: close not recorded: %s", type(exc).__name__)
                return
            self.portfolio = new
            log.info("portfolio history: close of %s recorded (%d points)", day, len(new.history))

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
        op = req.get("op")
        if op == "portfolio.unlock":
            passphrase = req.get("passphrase")
            if not isinstance(passphrase, str) or not 1 <= len(passphrase) <= 1024:
                return {"ok": False, "code": "INVALID_MESSAGE"}
            code = await self._service.unlock(passphrase)
            return {"ok": True} if code is None else {"ok": False, "code": code}
        if op == "portfolio.import.preview":
            csv_text = req.get("csv")
            if not isinstance(csv_text, str) or not 1 <= len(csv_text) <= MAX_CSV:
                return {"ok": False, "code": "INVALID_MESSAGE"}
            code, message, preview = await self._service.import_preview(csv_text)
            return {"ok": True, "preview": preview} if code is None else _refusal(code, message)
        if op in ("portfolio.import.save", "portfolio.import.discard"):
            import_id = req.get("import_id")
            if not isinstance(import_id, str) or not IMPORT_ID_RE.fullmatch(import_id):
                return {"ok": False, "code": "UNKNOWN_IMPORT"}
            if op == "portfolio.import.save":
                code, message = await self._service.import_save(import_id)
            else:
                code, message = await self._service.import_discard(import_id), None
            return {"ok": True} if code is None else _refusal(code, message)
        return {"ok": False, "code": "INVALID_MESSAGE"}


def _refusal(code: str, message: str | None) -> Json:
    return {"ok": False, "code": code, "message": message} if message else {"ok": False, "code": code}


def _remove_stale_socket(path: Path) -> None:
    if path.exists() or path.is_symlink():
        if not stat.S_ISSOCK(path.lstat().st_mode):
            raise RuntimeError(f"{path} exists and is not a socket")
        path.unlink()
