"""The portfolio document (what the vault encrypts) and its valuation (PLAN.md §2.16).

Arithmetic is ``Decimal`` only, done here and never by the model. Stocks and ETFs are priced from the market
poller's quotes (falling back to the export's last price until the first round); mutual funds at the NAV in the
latest Fidelity export ("NAV as of"); the money-market core position is cash at $1.00.

Document, version 1 (inside the vault only)::

    {"v": 1, "export_date": "YYYY-MM-DD", "imported_at": <ms>,
     "accounts": [{"number": "...", "name": "...",
                   "positions": [{"symbol": "NVDA", "description": "...", "kind": "equity|fund|cash",
                                  "quantity": "<dec>", "price": "<dec>", "cost_basis": "<dec>"|null}]}]}

Account numbers live only in here (encrypted) and are shown masked (``mask``).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from decimal import ROUND_HALF_EVEN, Decimal
from typing import Any, Final, Literal

from atlas.integrations.market.twelvedata import SYMBOL_RE, RawQuote

DOC_VERSION: Final = 1
CENT: Final = Decimal("0.01")
TOP_MOVERS: Final = 5
Kind = Literal["equity", "fund", "cash"]


@dataclass(frozen=True)
class Position:
    symbol: str
    description: str
    kind: Kind
    quantity: Decimal
    price: Decimal  # the export's last price (NAV for funds, 1 for cash)
    cost_basis: Decimal | None

    def to_json(self) -> dict[str, Any]:
        return {
            "symbol": self.symbol,
            "description": self.description,
            "kind": self.kind,
            "quantity": str(self.quantity),
            "price": str(self.price),
            "cost_basis": None if self.cost_basis is None else str(self.cost_basis),
        }

    @classmethod
    def from_json(cls, d: Mapping[str, Any]) -> Position:
        kind = d["kind"]
        if kind not in ("equity", "fund", "cash"):
            raise ValueError("bad position kind")
        basis = d.get("cost_basis")
        return cls(
            str(d["symbol"]),
            str(d.get("description", "")),
            kind,
            Decimal(d["quantity"]),
            Decimal(d["price"]),
            None if basis is None else Decimal(basis),
        )


@dataclass(frozen=True)
class Account:
    number: str
    name: str
    positions: tuple[Position, ...]

    def to_json(self) -> dict[str, Any]:
        return {"number": self.number, "name": self.name, "positions": [p.to_json() for p in self.positions]}

    @classmethod
    def from_json(cls, d: Mapping[str, Any]) -> Account:
        return cls(str(d["number"]), str(d.get("name", "")), tuple(Position.from_json(p) for p in d["positions"]))


@dataclass(frozen=True)
class Portfolio:
    accounts: tuple[Account, ...] = ()
    export_date: str | None = None
    imported_at: int | None = None

    def to_json(self) -> dict[str, Any]:
        return {
            "v": DOC_VERSION,
            "export_date": self.export_date,
            "imported_at": self.imported_at,
            "accounts": [a.to_json() for a in self.accounts],
        }

    @classmethod
    def from_json(cls, d: Mapping[str, Any]) -> Portfolio:
        if d.get("v") != DOC_VERSION:
            raise ValueError("unknown portfolio document version")
        return cls(
            tuple(Account.from_json(a) for a in d.get("accounts", [])), d.get("export_date"), d.get("imported_at")
        )

    @property
    def priced_symbols(self) -> tuple[str, ...]:
        """Stocks and ETFs: what the market poller must request (as hidden symbols, D22)."""
        return tuple(sorted({p.symbol for a in self.accounts for p in a.positions if p.kind == "equity"}))


def mask(number: str) -> str:
    return "…" + number[-4:] if len(number) > 4 else "…"


def money(value: Decimal) -> str:
    """events.v1 ``Decimal`` to the cent; never ``-0.00``."""
    q = value.quantize(CENT, rounding=ROUND_HALF_EVEN)
    return format(q.copy_abs() if q == 0 else q, "f")


def pct(part: Decimal, whole: Decimal) -> float:
    if whole == 0:
        return 0.0
    return round(float(part / whole * 100), 2)


@dataclass
class _Line:
    value: Decimal = Decimal(0)
    day_change: Decimal = Decimal(0)
    priced_live: bool = False


def _price(p: Position, quotes: Mapping[str, RawQuote]) -> tuple[Decimal, Decimal, bool]:
    """(price now, previous close, live?) for one position."""
    if p.kind == "cash":
        return Decimal(1), Decimal(1), False
    q = quotes.get(p.symbol) if p.kind == "equity" else None
    if q is None:
        return p.price, p.price, False  # no change known: funds price once a day; equities until the first round
    prev = q.previous_close
    if prev is None:
        prev = q.price / (1 + Decimal(str(q.change_pct)) / 100)
    return q.price, prev, True


def valuation(portfolio: Portfolio, quotes: Mapping[str, RawQuote], now_ms: int) -> dict[str, Any]:
    """events.v1 ``PortfolioData`` (unlocked)."""
    total, day, basis_total, gain_total = Decimal(0), Decimal(0), Decimal(0), Decimal(0)
    by_symbol: dict[str, _Line] = {}
    has_funds = False
    for account in portfolio.accounts:
        for p in account.positions:
            price, prev, live = _price(p, quotes)
            value = p.quantity * price
            change = p.quantity * (price - prev)
            total += value
            day += change
            if p.kind == "fund":
                has_funds = True
            if p.kind != "cash" and p.cost_basis is not None:
                basis_total += p.cost_basis
                gain_total += value - p.cost_basis
            if p.kind != "cash" and SYMBOL_RE.fullmatch(p.symbol):
                line = by_symbol.setdefault(p.symbol, _Line())
                line.value += value
                line.day_change += change
                line.priced_live = line.priced_live or live
    data: dict[str, Any] = {
        "locked": False,
        "currency": "USD",
        "total_value": money(total),
        "day_change": money(day),
        "day_change_pct": pct(day, total - day),
        "as_of": now_ms,
        "top_movers": _movers(by_symbol, total),
    }
    if basis_total > 0:
        data["total_gain"] = money(gain_total)
        data["total_gain_pct"] = pct(gain_total, basis_total)
    if has_funds and portfolio.export_date:
        data["nav_as_of"] = portfolio.export_date
    return data


def _movers(lines: dict[str, _Line], total: Decimal) -> list[dict[str, Any]]:
    rows = []
    for sym, line in lines.items():
        prev_value = line.value - line.day_change
        rows.append((abs(pct(line.day_change, prev_value)), sym, line))
    rows.sort(key=lambda r: (-r[0], r[1]))
    out = []
    for _, sym, line in rows[:TOP_MOVERS]:
        out.append(
            {
                "symbol": sym,
                "change_pct": pct(line.day_change, line.value - line.day_change),
                "value": money(line.value),
                "weight_pct": min(100.0, max(0.0, pct(line.value, total))),
            }
        )
    return out


def panel(data: dict[str, Any], updated_at: int, stale_since: int | None = None) -> dict[str, Any]:
    """The ``panel.update`` payload atlas-market publishes (``secret``; atlas-ui redacts it per device)."""
    payload: dict[str, Any] = {
        "panel_id": "portfolio",
        "sensitivity": "secret",
        "redacted": False,
        "updated_at": updated_at,
        "data": data,
    }
    if stale_since is not None:
        payload["stale_since"] = stale_since
    return payload
