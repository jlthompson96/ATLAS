"""Portfolio alerts: your threshold rules, checked on every market round (PLAN.md §2.16).

* **Rules** (``model.AlertRules``, inside the encrypted portfolio file): by default every stock and ETF you hold
  raises an alert when it moves 5% or more in a day; your own rules add a per-symbol move threshold (it replaces the
  default for that symbol) or a price level (``above``/``below``). Set them with
  ``python -m atlas.integrations.market.portfolio alerts``.
* **Only today's moves.** A quote counts only if it is from today (US Eastern), so Friday's last quote can't raise an
  alert on Saturday. Each rule fires at most once a day; a price-level rule also has to be back on the other side
  of its level before it can fire again (no repeats while the price hovers around it).
* **What fires** goes into the Portfolio panel's ``alerts`` (``secret``: atlas-ui hides it in privacy mode); the HUD
  chimes for new ones, and atlas-core mentions them at your next turn. Messages carry percentages and the
  symbol's public price, never quantities or dollar values of your holdings (D23).
* **Alerts never trigger actions.** This module only produces text for the panel.
  atlas-core reads that text aloud as-is (never to the model): a compromised atlas-market could make ATLAS say a
  short sentence, nothing more (review N2).
* State is in RAM (no card writes): a restart can raise the same alert again that day.
"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any, Final

from atlas.integrations.market.calendar import EASTERN
from atlas.integrations.market.portfolio.model import Portfolio, RuleKind
from atlas.integrations.market.twelvedata import SYMBOL_RE, RawQuote

MAX_SHOWN: Final = 10  # events.v1 PortfolioData.alerts maxItems


@dataclass(frozen=True)
class Fired:
    alert_id: str
    symbol: str
    message: str
    at_ms: int

    def to_json(self) -> dict[str, Any]:
        return {"alert_id": self.alert_id, "symbol": self.symbol, "message": self.message}


@dataclass(frozen=True)
class _Check:
    key: str  # what is checked, never the reusable rule id (review S1): "move|NVDA|3", "default|NVDA|5"
    symbol: str
    kind: RuleKind
    value: Decimal
    default: bool = False


def _eastern_day(ms: int) -> date:
    return datetime.fromtimestamp(ms / 1000, UTC).astimezone(EASTERN).date()


def _price(value: Decimal) -> str:
    return f"{value:,.2f}"


def _signed_pct(pct: float) -> str:
    return f"up {pct:.2f}%" if pct >= 0 else f"down {abs(pct):.2f}%"


def _key(kind: str, symbol: str, value: Decimal) -> str:
    return f"{kind}|{symbol}|{format(value.normalize(), 'f')}"


def checks(portfolio: Portfolio) -> list[_Check]:
    """What to check this round: your rules, plus the default move rule for held symbols without a move rule."""
    rules = portfolio.alerts
    out = [_Check(_key(r.kind, r.symbol, r.value), r.symbol, r.kind, r.value) for r in rules.rules]
    if rules.move_pct is not None:
        own_moves = {r.symbol for r in rules.rules if r.kind == "move"}
        out += [
            _Check(_key("default", sym, rules.move_pct), sym, "move", rules.move_pct, default=True)
            for sym in portfolio.priced_symbols
            if sym not in own_moves
        ]
    return out


class AlertEngine:
    def __init__(self) -> None:
        self._day: date | None = None
        self._fired: dict[str, Fired] = {}  # today's, by check key
        self._waiting_to_rearm: set[str] = set()  # price-level rules that fired and haven't crossed back yet

    def check(self, portfolio: Portfolio, quotes: Mapping[str, RawQuote], now_ms: int) -> list[Fired]:
        """Today's alerts, oldest first, at most ``MAX_SHOWN`` (the newest)."""
        today = _eastern_day(now_ms)
        if today != self._day:
            self._day, self._fired = today, {}
        todo = checks(portfolio)
        live = {c.key for c in todo}
        self._waiting_to_rearm &= live  # a removed rule forgets its state...
        self._fired = {k: f for k, f in self._fired.items() if k in live}  # ...and leaves the panel (review S1)
        for c in todo:
            q = quotes.get(c.symbol)
            if q is None or _eastern_day(q.as_of_ms) != today or not SYMBOL_RE.fullmatch(c.symbol):
                continue
            hit = self._hit(c, q)
            if c.kind != "move" and not hit:
                self._waiting_to_rearm.discard(c.key)
            if not hit or c.key in self._fired or c.key in self._waiting_to_rearm:
                continue
            if c.kind != "move":
                self._waiting_to_rearm.add(c.key)
            self._fired[c.key] = Fired(_alert_id(today, c.key), c.symbol, _message(c, q), now_ms)
        shown = sorted(self._fired.values(), key=lambda f: (f.at_ms, f.symbol, f.alert_id))
        return shown[-MAX_SHOWN:]

    @staticmethod
    def _hit(c: _Check, q: RawQuote) -> bool:
        if c.kind == "move":
            return abs(Decimal(str(q.change_pct))) >= c.value
        return q.price >= c.value if c.kind == "above" else q.price <= c.value


def _alert_id(day: date, key: str) -> str:
    """Stable for the day (the HUD chimes once per id; atlas-core mentions each once). No symbol in it."""
    digest = hashlib.sha256(f"{day.isoformat()}|{key}".encode()).hexdigest()[:12]
    return f"pa-{day:%Y%m%d}-{digest}"


def _message(c: _Check, q: RawQuote) -> str:
    if c.kind == "move":
        threshold = format(c.value.normalize(), "f")  # 5, 2.5, 50 (not 5E+1)
        rule = f"±{threshold}% alert" if c.default else f"your ±{threshold}% alert"
        return f"{_signed_pct(q.change_pct).capitalize()} today ({rule})"[:120]
    side = "above" if c.kind == "above" else "below"
    return f"At {_price(q.price)}, {side} your {_price(c.value)} alert"[:120]
