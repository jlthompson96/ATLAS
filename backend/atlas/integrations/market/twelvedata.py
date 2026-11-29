"""Twelve Data ``/quote`` (D19): the request set, the fetch and strict parsing into events.v1 ``Quote`` objects.

- One endpoint on ``api.twelvedata.com`` (the ``atlas-market`` egress row, services.md). The API key goes in the
  ``Authorization`` header, never in the URL, so it never lands in a proxy or error log.
- The request set is fixed (D22): index ETFs, the display watchlist and ~20 large-cap decoys, sorted, requested
  identically every round, so the provider can't tell what is shown from what is cover. Decoys never reach the HUD.
- The response is untrusted: size-capped, parsed strictly, and only numbers are taken. Labels are ATLAS's own
  (the provider's ``name`` is never shown). Prices stay ``Decimal`` and become decimal strings (contracts README).
"""

from __future__ import annotations

import asyncio
import json
import math
import re
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Final

HOST: Final = "api.twelvedata.com"
MAX_RESPONSE_BYTES: Final = 512 * 1024
FETCH_TIMEOUT_S: Final = 20.0
SYMBOL_RE: Final = re.compile(r"^[A-Z0-9.^-]{1,12}$")
LABEL_MAX: Final = 40
MAX_DISPLAY: Final = 40  # events.v1 allows 60 quotes; this leaves room in the credit budget

#: ETFs standing in for the indices (the free tier's index coverage is unverified, §2.16). Labelled as proxies.
INDEX_PROXIES: Final[tuple[tuple[str, str], ...]] = (("SPY", "S&P 500"), ("QQQ", "Nasdaq 100"), ("DIA", "Dow Jones"))
#: D22: large-cap decoys requested every round with everything else, never displayed.
#: About 20 broad, well-known names (D22), so the provider can't tell your symbols from the cover. Keep it that way:
#: never a symbol you hold or follow (a decoy you care about reveals instead of hides), and preferably not one on
#: your watchlist either (an overlap is requested once and adds no cover).
DECOYS: Final[tuple[str, ...]] = (
    "AMZN",
    "GOOGL",
    "META",
    "TSLA",
    "AVGO",
    "ORCL",
    "NFLX",
    "JPM",
    "BAC",
    "V",
    "MA",
    "WMT",
    "COST",
    "HD",
    "XOM",
    "UNH",
    "JNJ",
    "PG",
    "KO",
    "PEP",
)


class QuoteError(ValueError):
    """The provider's response is unusable. The message never quotes the response or the key."""


@dataclass(frozen=True)
class Entry:
    """One displayed symbol and ATLAS's own text for it."""

    symbol: str
    label: str = ""
    proxy_for: str = ""

    def __post_init__(self) -> None:
        if not SYMBOL_RE.fullmatch(self.symbol):
            raise ValueError(f"not a ticker symbol: {self.symbol!r}")
        for text in (self.label, self.proxy_for):
            if len(text) > LABEL_MAX or not text.isprintable():
                raise ValueError(f"labels must be printable and at most {LABEL_MAX} characters")


@dataclass(frozen=True)
class Watchlist:
    """What the HUD shows (``display``, in order) and what is requested (``requested``: display, decoys and
    ``hidden``). ``hidden`` is the portfolio's stocks and ETFs: requested every poll like the rest, so the provider
    can't tell them from the cover (D22), and never shown in the Markets panel."""

    display: tuple[Entry, ...]
    decoys: tuple[str, ...] = DECOYS
    hidden: tuple[str, ...] = ()
    requested: tuple[str, ...] = field(init=False)

    def __post_init__(self) -> None:
        if not self.display:
            raise ValueError("the watchlist is empty")
        if len(self.display) > MAX_DISPLAY:
            raise ValueError(f"at most {MAX_DISPLAY} displayed symbols")
        symbols = [e.symbol for e in self.display]
        if len(set(symbols)) != len(symbols):
            raise ValueError("a symbol is listed twice")
        for extra in (*self.decoys, *self.hidden):
            if not SYMBOL_RE.fullmatch(extra):
                raise ValueError(f"not a ticker symbol: {extra!r}")
        object.__setattr__(self, "requested", tuple(sorted(set(symbols) | set(self.decoys) | set(self.hidden))))

    def with_hidden(self, symbols: tuple[str, ...]) -> Watchlist:
        return Watchlist(self.display, self.decoys, tuple(sorted(set(symbols))))

    @classmethod
    def with_indices(cls, symbols: list[str], decoys: tuple[str, ...] = DECOYS) -> Watchlist:
        """The index proxies first, then ``symbols`` (upper-cased; an index already listed isn't repeated)."""
        entries = [Entry(sym, proxy_for=name) for sym, name in INDEX_PROXIES]
        seen = {e.symbol for e in entries}
        for raw in symbols:
            sym = raw.strip().upper()
            if sym and sym not in seen:
                entries.append(Entry(sym))
                seen.add(sym)
        return cls(tuple(entries), decoys)


def quote_url(symbols: tuple[str, ...]) -> str:
    for sym in symbols:
        if not SYMBOL_RE.fullmatch(sym):
            raise ValueError("not a ticker symbol")
    return f"https://{HOST}/quote?" + urllib.parse.urlencode({"symbol": ",".join(symbols)}, safe=",^")


# --- parsing ---------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class RawQuote:
    """What ATLAS keeps from one provider quote."""

    price: Decimal
    change_pct: float
    as_of_ms: int
    previous_close: Decimal | None = None  # exact day change for the portfolio; absent -> derived from change_pct


def _decimal(value: Any, what: str) -> Decimal:
    if not isinstance(value, str) or len(value) > 32:
        raise QuoteError(f"{what}: not a decimal string")
    try:
        number = Decimal(value)
    except InvalidOperation:
        raise QuoteError(f"{what}: not a decimal") from None
    if not number.is_finite() or number <= 0 or number > Decimal(10) ** 9:
        raise QuoteError(f"{what}: out of range")
    return number


def _pct(value: Any, what: str) -> float:
    if not isinstance(value, str) or len(value) > 32:
        raise QuoteError(f"{what}: not a number")
    try:
        number = float(value)
    except ValueError:
        raise QuoteError(f"{what}: not a number") from None
    if not math.isfinite(number) or not -1000.0 <= number <= 100000.0:
        raise QuoteError(f"{what}: out of range")
    return round(number, 2)


def _epoch_s(value: Any, what: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not 0 < value < 2**40:
        raise QuoteError(f"{what}: not a unix time")
    return value


def _one(doc: Any) -> RawQuote:
    if not isinstance(doc, dict) or doc.get("status") == "error":
        raise QuoteError("symbol: error from the provider")
    when = doc.get("last_quote_at", doc.get("timestamp"))
    return RawQuote(
        price=_decimal(doc.get("close"), "close"),
        change_pct=_pct(doc.get("percent_change"), "percent_change"),
        as_of_ms=_epoch_s(when, "last_quote_at") * 1000,
        previous_close=_optional_decimal(doc.get("previous_close"), "previous_close"),
    )


def _optional_decimal(value: Any, what: str) -> Decimal | None:
    try:
        return _decimal(value, what) if value is not None else None
    except QuoteError:
        return None


def parse_quotes(body: bytes, requested: tuple[str, ...]) -> dict[str, RawQuote]:
    """Quotes for the requested symbols that came back usable. Raises ``QuoteError`` for a failed request.

    One symbol is a single quote object; several are an object keyed by symbol. A symbol the provider couldn't
    quote is simply missing from the result; an error for the whole request (rate limit, bad key) raises.
    """
    if len(body) > MAX_RESPONSE_BYTES:
        raise QuoteError("response too large")
    try:
        doc = json.loads(body.decode("utf-8"), parse_constant=_reject_constant)
    except (UnicodeDecodeError, ValueError):
        raise QuoteError("response is not JSON") from None
    if not isinstance(doc, dict):
        raise QuoteError("response is not an object")
    if doc.get("status") == "error":
        code = doc.get("code")
        raise QuoteError(f"request refused (code {code if isinstance(code, int) else '?'})")
    by_symbol = {requested[0]: doc} if len(requested) == 1 else doc
    out: dict[str, RawQuote] = {}
    for sym in requested:
        if sym in by_symbol:
            try:
                out[sym] = _one(by_symbol[sym])
            except QuoteError:
                continue
    return out


def _reject_constant(name: str) -> Any:
    raise ValueError(name)


def price_text(price: Decimal) -> str:
    """events.v1 ``Decimal``: 2 places from $1 up, 4 below (the provider pads floats, e.g. ``358.54001``)."""
    places = Decimal("0.01") if price >= 1 else Decimal("0.0001")
    return format(price.quantize(places), "f")


def display_quotes(
    watchlist: Watchlist, raw: dict[str, RawQuote], *, delayed_after_ms: int | None, now_ms: int
) -> list[dict[str, Any]]:
    """events.v1 ``Quote`` objects for the displayed symbols only, in watchlist order. Decoys never appear."""
    out: list[dict[str, Any]] = []
    for entry in watchlist.display:
        quote = raw.get(entry.symbol)
        if quote is None:
            continue
        item: dict[str, Any] = {"symbol": entry.symbol}
        if entry.label:
            item["label"] = entry.label
        if entry.proxy_for:
            item["proxy_for"] = entry.proxy_for
        item["price"] = price_text(quote.price)
        item["change_pct"] = quote.change_pct
        item["as_of"] = quote.as_of_ms
        item["delayed"] = delayed_after_ms is not None and now_ms - quote.as_of_ms > delayed_after_ms
        out.append(item)
    return out


# --- fetching -----------------------------------------------------------------------------------------------


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


def _fetch_blocking(url: str, key: str, timeout: float) -> bytes:
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme != "https" or parsed.hostname != HOST or parsed.port is not None or parsed.path != "/quote":
        raise QuoteError("refusing a URL outside the allowlist")
    # HTTPS_PROXY (the per-caller atlas-egress port on the Pi) is honoured by urllib's default handlers.
    opener = urllib.request.build_opener(_NoRedirect)
    headers = {"Authorization": f"apikey {key}", "User-Agent": "atlas-market", "Accept": "application/json"}
    request = urllib.request.Request(url, headers=headers)  # noqa: S310 (scheme, host and path checked above)
    with opener.open(request, timeout=timeout) as resp:
        if resp.status != 200:
            raise QuoteError(f"HTTP {resp.status}")
        body: bytes = resp.read(MAX_RESPONSE_BYTES + 1)
    if len(body) > MAX_RESPONSE_BYTES:
        raise QuoteError("response too large")
    return body


async def fetch_quotes(symbols: tuple[str, ...], key: str) -> bytes:
    return await asyncio.to_thread(_fetch_blocking, quote_url(symbols), key, FETCH_TIMEOUT_S)


def read_key_file(path: Path) -> str:
    """The API key: one token in a file outside the repository. The message never contains the key."""
    try:
        with path.open(encoding="utf-8") as f:
            key = f.read(256).strip()
    except (OSError, UnicodeDecodeError):
        raise ValueError("cannot read the Twelve Data key file") from None
    if not re.fullmatch(r"[A-Za-z0-9]{16,64}", key):
        raise ValueError("the Twelve Data key file must hold one key and nothing else")
    return key
