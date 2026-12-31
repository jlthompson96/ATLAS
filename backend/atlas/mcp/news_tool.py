"""Headlines for one ticker from Yahoo Finance's public feed (services.md 1.25.0, ``news.headlines``).

- One fixed URL; only a checked ticker varies. The only host is ``feeds.finance.yahoo.com``.
- The feed is untrusted input: read under a size cap, no redirects, and refused if it declares a DTD or an entity.
- Titles are passed on unaltered, or the item is dropped: Yahoo's feed terms ask that content is not modified.
- No key, no account, nothing written to disk.
"""

from __future__ import annotations

import asyncio
import re
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from email.utils import parsedate_to_datetime
from http.client import HTTPException
from typing import Any, Final

from atlas.tickers import valid_ticker

TOOL_NAME: Final = "news.headlines"
HOST: Final = "feeds.finance.yahoo.com"
MAX_RESPONSE_BYTES: Final = 512 * 1024
FETCH_TIMEOUT_S: Final = 10.0  # each socket operation
TOTAL_TIMEOUT_S: Final = 20.0  # the whole request, under atlas-core's 30 s: atlas-mcp answers one call at a time
MAX_ITEMS: Final = 10
MAX_TITLE: Final = 300
MAX_LINK: Final = 400
#: Letters that draw nothing (Hangul fillers, the blank Braille cell).
_BLANK: Final = re.compile("[\u115f\u1160\u2800\u3164\uffa0]")
#: https, a dotted host name (so no address, port or user name), and only characters that cannot end a <link>.
_LINK: Final = re.compile(
    r"https://((?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,24})(?:[/?][A-Za-z0-9._~:/?#@!$&'()*+,;=%-]*)?",
    re.ASCII,
)
#: Any markup declaration except a comment or CDATA. A DTD is how an XML bomb or an external entity starts.
_DECLARATION: Final = re.compile(r"<!(?!--|\[CDATA\[)")


class NewsError(ValueError):
    """The feed is unusable. The message never quotes the response."""


def link_host(link: object) -> str | None:
    """The host of an acceptable article link, or None."""
    if not isinstance(link, str) or len(link) > MAX_LINK:
        return None
    match = _LINK.fullmatch(link)
    return None if match is None else match.group(1)


def clean_title(value: object) -> str | None:
    """The title with its white space collapsed, or None if it cannot be shown as it is."""
    if not isinstance(value, str) or len(value) > MAX_TITLE * 4:
        return None
    title = " ".join(value.split())
    if not title or len(title) > MAX_TITLE:
        return None
    if any(unicodedata.category(ch)[0] == "C" for ch in title):
        return None  # control, format (bidi, zero width) or private-use characters
    if _BLANK.search(title) or not any(ch.isalnum() for ch in title):
        return None
    marks = 0
    for ch in title:
        marks = marks + 1 if unicodedata.category(ch) in ("Mn", "Me") else 0
        if marks > 3:
            return None  # stacked accents that would draw over the lines around them
    return title


def feed_url(ticker: str) -> str:
    """The one URL atlas-mcp fetches for news. Yahoo writes a share class with a dash (``BRK-B``)."""
    if not valid_ticker(ticker):
        raise NewsError("not a ticker")
    query = urllib.parse.urlencode({"s": ticker.replace(".", "-"), "region": "US", "lang": "en-US"})
    return f"https://{HOST}/rss/2.0/headline?{query}"


def _published_ms(raw: str | None) -> int | None:
    if not raw or len(raw) > 60:
        return None
    try:
        when = parsedate_to_datetime(raw.strip())
        if when.tzinfo is None:
            return None
        stamp = int(when.timestamp() * 1000)
    except (ValueError, TypeError, OverflowError):
        return None
    return stamp if stamp > 0 else None


def parse_feed(body: bytes) -> list[dict[str, Any]]:
    """At most ``MAX_ITEMS`` items, newest first. An item without a usable title, link or date is dropped."""
    if len(body) > MAX_RESPONSE_BYTES:
        raise NewsError("feed too large")
    try:
        text = body.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise NewsError("feed is not UTF-8") from None
    if _DECLARATION.search(text):
        raise NewsError("feed declares a DTD")
    try:
        root = ET.fromstring(text)  # noqa: S314 (declarations are refused above, so no entity can be defined)
    except (ET.ParseError, ValueError, RecursionError):
        raise NewsError("feed is not XML") from None
    if root.tag != "rss":
        raise NewsError("feed is not RSS")
    items: list[dict[str, Any]] = []
    for node in root.iterfind("./channel/item"):
        title = clean_title(node.findtext("title"))
        link = (node.findtext("link") or "").strip()
        host = link_host(link)
        published = _published_ms(node.findtext("pubDate"))
        if title is None or host is None or published is None:
            continue
        items.append({"title": title, "link": link, "source": host, "published_at": published})
    items.sort(key=lambda item: item["published_at"], reverse=True)
    return items[:MAX_ITEMS]


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


def _fetch_blocking(url: str, timeout: float) -> bytes:
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme != "https" or parsed.hostname != HOST or parsed.port is not None:
        raise NewsError("refusing a URL outside the allowlist")
    # HTTPS_PROXY (atlas-egress, port 3137) is honoured by urllib and checks the host again. A redirect is a failure.
    opener = urllib.request.build_opener(_NoRedirect)
    headers = {"User-Agent": "atlas-mcp", "Accept": "application/rss+xml, application/xml"}
    request = urllib.request.Request(url, headers=headers)  # noqa: S310 (scheme and host checked above)
    deadline = time.monotonic() + TOTAL_TIMEOUT_S
    body = bytearray()
    with opener.open(request, timeout=timeout) as resp:
        if resp.status != 200:
            raise NewsError(f"HTTP {resp.status}")
        while chunk := resp.read1(65_536):
            body += chunk
            if len(body) > MAX_RESPONSE_BYTES:
                raise NewsError("feed too large")
            if time.monotonic() >= deadline:
                raise NewsError("feed too slow")
    return bytes(body)


async def call_news(ticker: str) -> dict[str, Any]:
    try:
        # The outer limit also covers slow headers, which urllib reads itself.
        async with asyncio.timeout(TOTAL_TIMEOUT_S + 2):
            body = await asyncio.to_thread(_fetch_blocking, feed_url(ticker), FETCH_TIMEOUT_S)
    except (OSError, HTTPException) as exc:  # URLError and HTTPError are OSErrors
        raise NewsError(type(exc).__name__) from None
    return {"ticker": ticker, "items": parse_feed(body)}
