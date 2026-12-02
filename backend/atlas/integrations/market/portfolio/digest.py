"""Deterministic weekday portfolio Discord digest (Mac Phase 6).

Builds the post body from ``portfolio.figures`` — no LLM. The schedule proposes a ``discord.post``
for HUD + PIN approval (writes never auto-send; PLAN §2.9 / UW-1).
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from typing import Any, Final
from zoneinfo import ZoneInfo

EASTERN: Final = ZoneInfo("America/New_York")
MAX_MOVERS: Final = 5
MAX_CONTENT: Final = 2000  # Discord / payload max

# Blanket interactive prompt (paste into the HUD when you want the model to draft once).
BLANKET_PROMPT: Final = (
    "Post today's portfolio digest to Discord. Use get_portfolio (summary + holdings). "
    "Do not ask which channel. Call propose_action once with kind discord.post and this structure "
    "filled from the figures (percentages OK; include dollar amounts only if I asked for value/worth/"
    "dollars):\n"
    "1) Title line: Portfolio digest — {weekday} {YYYY-MM-DD} ET\n"
    "2) Today: {day_change_pct}% ({day_change} USD if amounts allowed)\n"
    "3) Overall: {total_gain_pct}% ({total_value} USD if amounts allowed)\n"
    "4) Top movers today (up to 5 by |day_change_pct|): SYMBOL ±pct (weight %)\n"
    "5) One short closing line if alerts fired; otherwise omit.\n"
    "Keep it under 1500 characters. Then stop — HUD approval is the confirmation."
)


def _pct(value: Any) -> str:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return f"{value:+.2f}"
    return "?"


def format_portfolio_digest(
    figures: Mapping[str, Any],
    *,
    when: datetime | None = None,
    include_amounts: bool = False,
) -> str:
    """Render the fixed digest structure from atlas-core's portfolio figures payload."""
    moment = when or datetime.now(EASTERN)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=EASTERN)
    local = moment.astimezone(EASTERN)
    raw_summary = figures.get("summary")
    summary: dict[str, Any] = raw_summary if isinstance(raw_summary, dict) else {}
    raw_holdings = figures.get("holdings")
    holdings: list[Any] = raw_holdings if isinstance(raw_holdings, list) else []
    lines = [
        f"**Portfolio digest — {local.strftime('%A %Y-%m-%d')} ET**",
        f"Today: {_pct(summary.get('day_change_pct'))}%",
    ]
    if include_amounts and isinstance(summary.get("day_change"), str):
        lines[-1] += f" ({summary['day_change']} USD)"
    if "total_gain_pct" in summary:
        overall = f"Overall: {_pct(summary.get('total_gain_pct'))}%"
        if include_amounts and isinstance(summary.get("total_value"), str):
            overall += f" · value {summary['total_value']} USD"
        lines.append(overall)
    elif include_amounts and isinstance(summary.get("total_value"), str):
        lines.append(f"Value: {summary['total_value']} USD")
    movers = sorted(
        (h for h in holdings if isinstance(h, dict) and isinstance(h.get("day_change_pct"), (int, float))),
        key=lambda h: abs(float(h["day_change_pct"])),
        reverse=True,
    )[:MAX_MOVERS]
    if movers:
        lines.append("Top movers:")
        for row in movers:
            sym = row.get("symbol", "?")
            w = row.get("weight_pct")
            weight = f", wt {w:.1f}%" if isinstance(w, (int, float)) else ""
            lines.append(f"• {sym}: {_pct(row.get('day_change_pct'))}%{weight}")
    text = "\n".join(lines).strip()
    return text if len(text) <= MAX_CONTENT else text[: MAX_CONTENT - 1] + "…"


def next_weekday_digest_at(now: datetime, *, hour: int = 18, minute: int = 0) -> datetime:
    """Next America/New_York weekday at ``hour:minute`` strictly after ``now``."""
    if now.tzinfo is None:
        now = now.replace(tzinfo=EASTERN)
    local = now.astimezone(EASTERN)
    candidate = local.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if candidate <= local:
        from datetime import timedelta

        candidate += timedelta(days=1)
    while candidate.weekday() >= 5:  # Sat/Sun
        from datetime import timedelta

        candidate += timedelta(days=1)
    return candidate
