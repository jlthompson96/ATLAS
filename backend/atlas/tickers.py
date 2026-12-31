"""The one shape a stock ticker may have (proposal 2026-12-31-stock-news-jobs).

atlas-core checks it before a job is stored and before every request; atlas-mcp checks it again before a URL is built.
"""

from __future__ import annotations

import re
from typing import Final

MAX_TICKERS: Final = 5
_TICKER: Final = re.compile(r"[A-Z]{1,5}(?:\.[A-Z])?", re.ASCII)


def valid_ticker(value: object) -> bool:
    return isinstance(value, str) and _TICKER.fullmatch(value) is not None
