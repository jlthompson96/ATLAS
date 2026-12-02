"""Answer "how's my portfolio?" from the published panel, without the model (PLAN.md §2.16).

* Common portfolio questions don't wake the desktop: a template answers them from the figures atlas-market already
  computed (Decimal arithmetic there, never by a model).
* D23: the answer gives **percentages only**, so it is safe to speak and safe on any screen. Dollar amounts stay on
  the Portfolio panel, where atlas-ui hides them in privacy mode.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any, Final

#: Plain status questions only ("how's my portfolio?", "how are my investments doing today?"). Anything more
#: specific ("which holding fell most?") goes to the model with the read-only ``get_portfolio`` tool.
_ASK: Final = re.compile(
    r"^\s*(hey\s+atlas,?\s+)?how(\s+is|['\u2019]s|\s+are|\s+did)\s+my\s+(portfolio|investments|stocks)"
    r"(\s+(doing|do|looking|today|this\s+morning|so\s+far))*\s*[?.!]*\s*$",
    re.IGNORECASE,
)


def _signed(pct: float) -> str:
    return f"up {pct:.2f}%" if pct > 0 else f"down {abs(pct):.2f}%" if pct < 0 else "flat"


def portfolio_answer(text: str, panel: Mapping[str, Any] | None) -> str | None:
    """A reply for a portfolio question, or None when ``text`` isn't one."""
    if not _ASK.match(text):
        return None
    if panel is None:
        return "There's no portfolio yet, sir. Import a Fidelity positions export first."
    data = panel.get("data") or {}
    if data.get("locked", True):
        return "Your portfolio is locked, sir. Unlock it with your passphrase in the Portfolio panel."
    reply = f"Your portfolio is {_signed(float(data.get('day_change_pct', 0.0)))} today"
    gain = data.get("total_gain_pct")
    if isinstance(gain, (int, float)):
        reply += f", and {_signed(float(gain))} overall"
    reply += ", sir."
    movers = [m for m in data.get("top_movers", []) if isinstance(m, Mapping)][:3]
    if movers:
        parts = [f"{m['symbol']} {_signed(float(m['change_pct']))}" for m in movers]
        reply += " Biggest moves: " + ", ".join(parts) + "."
    if panel.get("stale_since"):
        reply += " Prices may be out of date."
    reply += " The Portfolio panel has the rest."
    return reply


MAX_NOTICE: Final = 3


def alert_notice(panel: Mapping[str, Any] | None, announced: set[str]) -> str | None:
    """Portfolio alerts you haven't been told about yet, as one sentence, or None (PLAN.md §2.16: "a spoken notice at
    the next interaction"). Marks them in ``announced``, and drops ids no longer on the panel, so it stays small.

    The messages come from atlas-market (percentages and public prices only, D23) and were validated against
    events.v1 on their way in. Privacy mode withholds this like any reply (atlas-ui, per device).
    """
    data = (panel or {}).get("data") or {}
    alerts = [a for a in data.get("alerts") or [] if isinstance(a, Mapping)] if not data.get("locked", True) else []
    current = {str(a.get("alert_id")) for a in alerts}
    announced &= current
    new = [a for a in alerts if str(a.get("alert_id")) not in announced]
    if not new:
        return None
    announced |= {str(a.get("alert_id")) for a in new}
    parts = [f"{a.get('symbol')}: {str(a.get('message', '')).rstrip('.')}" for a in new[-MAX_NOTICE:]]
    more = len(new) - len(parts)
    head = "Portfolio alert" if len(new) == 1 else "Portfolio alerts"
    tail = f" And {more} more on the Portfolio panel." if more > 0 else ""
    return f"{head}, sir. " + ". ".join(parts) + "." + tail
