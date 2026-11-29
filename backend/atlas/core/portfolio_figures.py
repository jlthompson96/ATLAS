"""The portfolio figures atlas-core may give the model, and the rule for when amounts are allowed (§2.16, D23).

* atlas-market computes the figures (Decimal) and sends them with ``portfolio.figures`` over ``core.sock``; ``None``
  means locked. They stay in atlas-core's memory and never go to the HUD or to disk.
* ``check_figures`` validates their structure strictly (atlas-market is another process; nothing it sends reaches a
  prompt without passing this): symbols, decimal strings, bounded percentages, at most 100 rows.
* **Amounts only when you ask (D23), decided in code:** dollar figures go into the tool result only if *your own
  words in this request* ask for an amount (``wants_amounts``). Nothing the model reads (an email, a page) and
  nothing the model chooses can switch them on. Percentages are always allowed. Privacy mode still withholds the
  reply on screens and in speech (atlas-ui, per device).
"""

from __future__ import annotations

import re
from typing import Any, Final

SYMBOL: Final = re.compile(r"^[A-Z0-9.^-]{1,12}$")
DECIMAL: Final = re.compile(r"^-?(0|[1-9][0-9]{0,14})(\.[0-9]{1,8})?$")
DATE: Final = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")
MAX_ROWS: Final = 100
KINDS: Final = frozenset({"equity", "fund", "cash"})

_AMOUNT_WORDS: Final = re.compile(
    r"(\bhow\s+much\b|\bworth\b|\bdollars?\b|\$|\bbalance\b|\bamounts?\b|\bvalue\b|\bvalued\b|\btotal\s+value\b)",
    re.IGNORECASE,
)


class FiguresRefused(ValueError):
    pass


def wants_amounts(request_text: str) -> bool:
    """True when the owner's own request asks for money amounts (not percentages)."""
    return _AMOUNT_WORDS.search(request_text) is not None


def _pct(value: Any, lo: float, hi: float) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and lo <= value <= hi


def _dec(value: Any) -> bool:
    return isinstance(value, str) and DECIMAL.fullmatch(value) is not None


def check_figures(payload: Any) -> dict[str, Any] | None:
    """The figures to keep, or ``None`` (locked). Raises ``FiguresRefused`` on anything malformed."""
    if payload is None:
        return None
    if not isinstance(payload, dict) or set(payload) != {"as_of", "summary", "holdings"}:
        raise FiguresRefused("shape")
    as_of, summary, holdings = payload["as_of"], payload["summary"], payload["holdings"]
    if not isinstance(as_of, int) or isinstance(as_of, bool) or as_of < 0:
        raise FiguresRefused("as_of")
    if not isinstance(summary, dict) or not {"total_value", "day_change", "day_change_pct"} <= set(summary):
        raise FiguresRefused("summary")
    allowed = {"total_value", "day_change", "day_change_pct", "total_gain", "total_gain_pct", "nav_as_of"}
    if not set(summary) <= allowed:
        raise FiguresRefused("summary keys")
    for key in ("total_value", "day_change", "total_gain"):
        if key in summary and not _dec(summary[key]):
            raise FiguresRefused(key)
    for key in ("day_change_pct", "total_gain_pct"):
        if key in summary and not _pct(summary[key], -1000, 100000):
            raise FiguresRefused(key)
    if "nav_as_of" in summary and not (isinstance(summary["nav_as_of"], str) and DATE.fullmatch(summary["nav_as_of"])):
        raise FiguresRefused("nav_as_of")
    if not isinstance(holdings, list) or len(holdings) > MAX_ROWS:
        raise FiguresRefused("holdings")
    for row in holdings:
        if not isinstance(row, dict) or set(row) != {
            "symbol",
            "kind",
            "value",
            "weight_pct",
            "day_change_pct",
            "gain_pct",
        }:
            raise FiguresRefused("row shape")
        if not (isinstance(row["symbol"], str) and SYMBOL.fullmatch(row["symbol"])) or row["kind"] not in KINDS:
            raise FiguresRefused("row symbol")
        if not _dec(row["value"]) or not _pct(row["weight_pct"], 0, 100):
            raise FiguresRefused("row value")
        if not _pct(row["day_change_pct"], -1000, 100000):
            raise FiguresRefused("row change")
        if row["gain_pct"] is not None and not _pct(row["gain_pct"], -1000, 100000):
            raise FiguresRefused("row gain")
    return {"as_of": as_of, "summary": dict(summary), "holdings": [dict(r) for r in holdings]}


class PortfolioFigures:
    """The latest figures in atlas-core's memory. ``locked`` until atlas-market sends some."""

    def __init__(self) -> None:
        self.latest: dict[str, Any] | None = None

    def update(self, payload: Any) -> None:
        self.latest = check_figures(payload)
