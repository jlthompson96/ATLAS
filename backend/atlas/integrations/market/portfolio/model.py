"""The portfolio document (what the vault encrypts) and its valuation (PLAN.md §2.16).

Arithmetic is ``Decimal`` only, done here and never by the model. Stocks and ETFs are priced from the market
poller's quotes (falling back to the export's last price until the first round); mutual funds at the NAV in the
latest Fidelity export ("NAV as of"); the money-market core position is cash at $1.00.

Document, version 1 (inside the vault only)::

    {"v": 1, "export_date": "YYYY-MM-DD", "imported_at": <ms>,
     "accounts": [{"number": "...", "name": "...",
                   "positions": [{"symbol": "NVDA", "description": "...", "kind": "equity|fund|cash",
                                  "quantity": "<dec>", "price": "<dec>", "cost_basis": "<dec>"|null,
                                  "price_from": "cost" (optional; absent: the export's price)}]}],
     "alerts": {"move_pct": "<dec>"|null, "rules": [{"id": "r1", "symbol": "SPY", "kind": "move|above|below",
                                                     "value": "<dec>"}]}}

``history`` (optional): ``[{"date": "YYYY-MM-DD", "value": "<dec>", "cost_basis": "<dec>"|null}]``, one point per
trading day's close, oldest first (events.v1 1.6.0). Amounts over time: encrypted with everything else (D21).

``alerts`` is optional (a document without it gets the default: every holding, ±5% in a day). The rules live in
here because they say what you hold and what you watch (``atlas.integrations.market.portfolio.alerts``).

Account numbers live only in here (encrypted) and are shown masked (``mask``).
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from decimal import ROUND_HALF_EVEN, Decimal
from typing import Any, Final, Literal

from atlas.integrations.market.twelvedata import SYMBOL_RE, RawQuote

DOC_VERSION: Final = 1
CENT: Final = Decimal("0.01")
TOP_MOVERS: Final = 5
#: Sanity bounds (review S2): far above any real position, low enough for Decimal and the contract's Decimal pattern.
MAX_QUANTITY: Final = Decimal(10) ** 12
MAX_PRICE: Final = Decimal(10) ** 9
MAX_MONEY: Final = Decimal(10) ** 15
SIGNED_PCT: Final = (-1000.0, 100000.0)  # events.v1 SignedPct
Kind = Literal["equity", "fund", "cash"]
PriceFrom = Literal["export", "cost"]


def bounded(value: Decimal, limit: Decimal, what: str, *, allow_zero: bool = False) -> Decimal:
    """Refuse non-finite, negative, absurdly large or over-precise numbers (an import or a tampered document).

    Zero is checked after rounding to 8 places (review B1): 1e-9 would otherwise be kept as ``0E-8``, saved, and then
    refused on every later load, locking the owner out of their own file.
    """
    if not value.is_finite() or value < 0 or value >= limit:
        raise ValueError(f"{what} out of range")
    if value.as_tuple().exponent < -8:  # type: ignore[operator]
        value = value.quantize(Decimal("0.00000001"))
    if value == 0 and not allow_zero:
        raise ValueError(f"{what} out of range")
    return value


@dataclass(frozen=True)
class Position:
    symbol: str
    description: str
    kind: Kind
    quantity: Decimal
    price: Decimal  # the export's last price (NAV for funds, 1 for cash), or the average cost (``price_from``)
    cost_basis: Decimal | None
    price_from: PriceFrom = "export"  # "cost": a simple holdings list has no price, only your average cost

    def __post_init__(self) -> None:
        object.__setattr__(self, "quantity", bounded(self.quantity, MAX_QUANTITY, "quantity"))
        object.__setattr__(self, "price", bounded(self.price, MAX_PRICE, "price"))
        if self.cost_basis is not None:
            basis = bounded(self.cost_basis, MAX_MONEY, "cost basis", allow_zero=True)
            object.__setattr__(self, "cost_basis", basis)

    def to_json(self) -> dict[str, Any]:
        return {
            "symbol": self.symbol,
            "description": self.description,
            "kind": self.kind,
            "quantity": str(self.quantity),
            "price": str(self.price),
            "cost_basis": None if self.cost_basis is None else str(self.cost_basis),
        } | ({"price_from": "cost"} if self.price_from == "cost" else {})

    @classmethod
    def from_json(cls, d: Mapping[str, Any]) -> Position:
        kind = d["kind"]
        if kind not in ("equity", "fund", "cash"):
            raise ValueError("bad position kind")
        basis = d.get("cost_basis")
        price_from = d.get("price_from", "export")
        if price_from not in ("export", "cost"):
            raise ValueError("bad price_from")
        return cls(
            str(d["symbol"]),
            str(d.get("description", "")),
            kind,
            Decimal(d["quantity"]),
            Decimal(d["price"]),
            None if basis is None else Decimal(basis),
            price_from,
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


RuleKind = Literal["move", "above", "below"]
DEFAULT_MOVE_PCT: Final = Decimal(5)
MAX_RULES: Final = 50
MAX_MOVE_PCT: Final = Decimal(100)
RULE_ID_RE: Final = re.compile(r"^r[1-9][0-9]{0,5}$")


@dataclass(frozen=True)
class AlertRule:
    """``move``: the symbol moves at least ``value`` % in a day (either way). ``above``/``below``: its price reaches
    ``value``. Symbols you don't hold are allowed (an index, a watchlist name): ``alerts add`` requests them."""

    id: str
    symbol: str
    kind: RuleKind
    value: Decimal

    def __post_init__(self) -> None:
        if not RULE_ID_RE.fullmatch(self.id) or not SYMBOL_RE.fullmatch(self.symbol):
            raise ValueError("bad alert rule id or symbol")
        if self.kind not in ("move", "above", "below"):
            raise ValueError("bad alert rule kind")
        limit = MAX_MOVE_PCT + 1 if self.kind == "move" else MAX_PRICE
        object.__setattr__(self, "value", bounded(self.value, limit, "alert value"))

    def to_json(self) -> dict[str, Any]:
        return {"id": self.id, "symbol": self.symbol, "kind": self.kind, "value": str(self.value)}

    @classmethod
    def from_json(cls, d: Mapping[str, Any]) -> AlertRule:
        return cls(str(d["id"]), str(d["symbol"]), d["kind"], Decimal(d["value"]))


@dataclass(frozen=True)
class AlertRules:
    """``move_pct``: the default rule for every stock and ETF you hold (None: off). ``rules``: your own."""

    move_pct: Decimal | None = DEFAULT_MOVE_PCT
    rules: tuple[AlertRule, ...] = ()

    def __post_init__(self) -> None:
        if self.move_pct is not None:
            object.__setattr__(self, "move_pct", bounded(self.move_pct, MAX_MOVE_PCT + 1, "move %"))
        if len(self.rules) > MAX_RULES:
            raise ValueError("too many alert rules")
        if len({r.id for r in self.rules}) != len(self.rules):
            raise ValueError("duplicate alert rule id")

    def to_json(self) -> dict[str, Any]:
        return {
            "move_pct": None if self.move_pct is None else str(self.move_pct),
            "rules": [r.to_json() for r in self.rules],
        }

    @classmethod
    def from_json(cls, d: Mapping[str, Any] | None) -> AlertRules:
        if d is None:
            return cls()
        move = d.get("move_pct")
        return cls(None if move is None else Decimal(move), tuple(AlertRule.from_json(r) for r in d.get("rules", [])))

    def add(self, symbol: str, kind: RuleKind, value: Decimal) -> tuple[AlertRules, AlertRule]:
        used = {int(r.id[1:]) for r in self.rules}
        rule = AlertRule(f"r{next(n for n in range(1, MAX_RULES + 2) if n not in used)}", symbol, kind, value)
        return AlertRules(self.move_pct, (*self.rules, rule)), rule

    def remove(self, rule_id: str) -> AlertRules | None:
        """None if there is no such rule."""
        kept = tuple(r for r in self.rules if r.id != rule_id)
        return None if len(kept) == len(self.rules) else AlertRules(self.move_pct, kept)

    @property
    def symbols(self) -> tuple[str, ...]:
        return tuple(sorted({r.symbol for r in self.rules}))


DATE_RE: Final = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")
MAX_HISTORY: Final = 5000  # about 20 years of trading days
HISTORY_SHOWN: Final = 400  # events.v1 PortfolioData.history maxItems


@dataclass(frozen=True)
class HistoryPoint:
    date: str
    value: Decimal
    cost_basis: Decimal | None = None

    def __post_init__(self) -> None:
        if not DATE_RE.fullmatch(self.date):
            raise ValueError("bad history date")
        object.__setattr__(self, "value", bounded(self.value, MAX_MONEY, "history value", allow_zero=True))
        if self.cost_basis is not None:
            basis = bounded(self.cost_basis, MAX_MONEY, "history cost basis", allow_zero=True)
            object.__setattr__(self, "cost_basis", basis)

    def to_json(self) -> dict[str, Any]:
        return {"date": self.date, "value": money(self.value)} | (
            {} if self.cost_basis is None else {"cost_basis": money(self.cost_basis)}
        )

    @classmethod
    def from_json(cls, d: Mapping[str, Any]) -> HistoryPoint:
        basis = d.get("cost_basis")
        return cls(str(d["date"]), Decimal(d["value"]), None if basis is None else Decimal(basis))


@dataclass(frozen=True)
class Portfolio:
    accounts: tuple[Account, ...] = ()
    export_date: str | None = None
    imported_at: int | None = None
    alerts: AlertRules = AlertRules()
    history: tuple[HistoryPoint, ...] = ()

    def __post_init__(self) -> None:
        if len(self.history) > MAX_HISTORY:
            object.__setattr__(self, "history", self.history[-MAX_HISTORY:])
        dates = [p.date for p in self.history]
        if dates != sorted(set(dates)):
            raise ValueError("history dates out of order or repeated")

    def to_json(self) -> dict[str, Any]:
        return {
            "v": DOC_VERSION,
            "export_date": self.export_date,
            "imported_at": self.imported_at,
            "accounts": [a.to_json() for a in self.accounts],
            "alerts": self.alerts.to_json(),
            "history": [p.to_json() for p in self.history],
        }

    @classmethod
    def from_json(cls, d: Mapping[str, Any]) -> Portfolio:
        if d.get("v") != DOC_VERSION:
            raise ValueError("unknown portfolio document version")
        return cls(
            tuple(Account.from_json(a) for a in d.get("accounts", [])),
            d.get("export_date"),
            d.get("imported_at"),
            AlertRules.from_json(d.get("alerts")),
            tuple(HistoryPoint.from_json(p) for p in d.get("history", [])),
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


def pct(part: Decimal, whole: Decimal, bounds: tuple[float, float] = SIGNED_PCT) -> float:
    """A percentage rounded to 0.01 and clamped to the contract's range (review B1: an out-of-range value made the
    whole panel fail validation, and the failure was logged with its amounts)."""
    if whole <= 0:
        return 0.0
    return min(bounds[1], max(bounds[0], round(float(part / whole * 100), 2)))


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
        change = Decimal(str(q.change_pct))
        prev = q.price / (1 + change / 100) if change > -100 else q.price  # -100% or worse: no usable close (S2)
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
    data["holdings"] = holdings(portfolio, quotes, total)
    if portfolio.history:
        data["history"] = [p.to_json() for p in portfolio.history[-HISTORY_SHOWN:]]
    return data


def cost_basis_total(portfolio: Portfolio) -> Decimal | None:
    """The cost basis of the positions that have one (cash never counts); None if none has (review N3)."""
    total = sum(
        (
            p.cost_basis
            for a in portfolio.accounts
            for p in a.positions
            if p.kind != "cash" and p.cost_basis is not None
        ),
        Decimal(0),
    )
    return total if total > 0 else None


MAX_HOLDING_ROWS: Final = 100  # events.v1 PortfolioData.holdings maxItems
EIGHT: Final = Decimal("0.00000001")


def plain(value: Decimal) -> str:
    """events.v1 ``Decimal`` for quantities and prices: up to 8 places, no exponent, no trailing zeros."""
    return format(value.quantize(EIGHT).normalize(), "f")


def holdings(portfolio: Portfolio, quotes: Mapping[str, RawQuote], total: Decimal) -> list[dict[str, Any]]:
    """events.v1 ``PortfolioData.holdings``: one row per symbol across accounts, largest value first. Never sent to
    the kiosk (atlas-ui removes it) nor in privacy mode (the redacted shape has no holdings)."""
    rows: dict[str, dict[str, Any]] = {}
    for account in portfolio.accounts:
        for p in account.positions:
            key = "CASH" if p.kind == "cash" else p.symbol
            if not SYMBOL_RE.fullmatch(key):
                continue
            price, prev, live = _price(p, quotes)
            r = rows.setdefault(
                key,
                {"kind": p.kind, "qty": Decimal(0), "price": price, "value": Decimal(0), "change": Decimal(0),
                 "basis": Decimal(0), "has_basis": p.kind != "cash", "priced": "export"},
            )  # fmt: skip
            r["qty"] += p.quantity
            r["value"] += p.quantity * price
            r["change"] += p.quantity * (price - prev)
            r["has_basis"] = r["has_basis"] and p.cost_basis is not None
            r["basis"] += p.cost_basis or Decimal(0)
            if live:
                r["priced"], r["price"] = "live", price
            elif r["priced"] != "live" and p.price_from == "cost":
                r["priced"] = "cost"
    out = []
    for sym, r in sorted(rows.items(), key=lambda kv: (-kv[1]["value"], kv[0]))[:MAX_HOLDING_ROWS]:
        row: dict[str, Any] = {
            "symbol": sym,
            "kind": r["kind"],
            "quantity": plain(r["qty"]),
            "price": plain(r["price"]),
            "priced": r["priced"],
            "value": money(r["value"]),
            "weight_pct": pct(r["value"], total, (0.0, 100.0)),
            "day_change": money(r["change"]),
            "day_change_pct": pct(r["change"], r["value"] - r["change"]),
        }
        if r["has_basis"]:
            row["cost_basis"] = money(r["basis"])
            row["gain"] = money(r["value"] - r["basis"])
            row["gain_pct"] = pct(r["value"] - r["basis"], r["basis"])
        out.append(row)
    return out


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
                "weight_pct": pct(line.value, total, (0.0, 100.0)),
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


MAX_HOLDINGS: Final = 100


def figures(portfolio: Portfolio, quotes: Mapping[str, RawQuote], now_ms: int) -> dict[str, Any]:
    """What atlas-core's ``get_portfolio`` tool may answer from: the panel's summary plus one row per symbol,
    aggregated across accounts (no account numbers, no descriptions), largest first. Cash is one ``CASH`` row.

    Sent only to atlas-core (``portfolio.figures``), never to the HUD; computed here in Decimal like the panel.
    """
    summary = valuation(portfolio, quotes, now_ms)
    total = Decimal(summary["total_value"])
    rows: dict[str, dict[str, Any]] = {}
    for account in portfolio.accounts:
        for p in account.positions:
            price, prev, _ = _price(p, quotes)
            key = "CASH" if p.kind == "cash" else p.symbol
            if not SYMBOL_RE.fullmatch(key):
                continue
            r = rows.setdefault(key, {"kind": p.kind, "value": Decimal(0), "change": Decimal(0), "basis": Decimal(0)})
            r["value"] += p.quantity * price
            r["change"] += p.quantity * (price - prev)
            r["has_basis"] = r.get("has_basis", True) and p.cost_basis is not None and p.kind != "cash"
            r["basis"] += p.cost_basis or Decimal(0)
    holdings = []
    for sym, r in sorted(rows.items(), key=lambda kv: (-kv[1]["value"], kv[0]))[:MAX_HOLDINGS]:
        holdings.append(
            {
                "symbol": sym,
                "kind": r["kind"],
                "value": money(r["value"]),
                "weight_pct": pct(r["value"], total, (0.0, 100.0)),
                "day_change_pct": pct(r["change"], r["value"] - r["change"]),
                "gain_pct": pct(r["value"] - r["basis"], r["basis"]) if r["has_basis"] and r["basis"] > 0 else None,
            }
        )
    keep = ("total_value", "day_change", "day_change_pct", "total_gain", "total_gain_pct", "nav_as_of")
    return {"as_of": now_ms, "summary": {k: summary[k] for k in keep if k in summary}, "holdings": holdings}
