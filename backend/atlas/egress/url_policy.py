"""URL and query-string policy for research fetches (PLAN §2.13).

Enforced by the research gateway, never by the LLM: public hosts only, GET targets, capped query
strings, and a light entropy check so a page cannot smuggle private data out through a URL.
"""

from __future__ import annotations

import ipaddress
import math
import re
from collections import Counter
from dataclasses import dataclass
from typing import Final
from urllib.parse import parse_qsl, urlparse

MAX_URL_LEN: Final = 2048
MAX_QUERY_LEN: Final = 200
MAX_QUERY_PARAM_LEN: Final = 64
_HOST: Final = re.compile(
    r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)+$"
)
_LOCAL_HOSTS: Final = frozenset({"localhost", "localhost."})


@dataclass(frozen=True)
class ParsedUrl:
    scheme: str
    host: str
    port: int
    path: str
    query: str
    url: str  # normalized form used for provenance keys


class UrlPolicyError(Exception):
    """``code`` is UPPER_SNAKE; ``reason`` matches audit-record.v1 ``block_reason`` when set."""

    def __init__(self, code: str, *, reason: str | None = "malformed_request") -> None:
        super().__init__(code)
        self.code = code
        self.reason = reason


def parse_http_url(raw: str, *, allow_http: bool = True) -> ParsedUrl:
    """Parse an absolute http(s) URL. Raises ``UrlPolicyError`` on anything unexpected."""
    if not isinstance(raw, str) or not raw or len(raw) > MAX_URL_LEN or any(ord(c) < 32 for c in raw):
        raise UrlPolicyError("BAD_URL")
    try:
        parts = urlparse(raw)
    except ValueError as exc:
        raise UrlPolicyError("BAD_URL") from exc
    scheme = parts.scheme.lower()
    if scheme == "https":
        default_port = 443
    elif scheme == "http" and allow_http:
        default_port = 80
    else:
        raise UrlPolicyError("BAD_SCHEME", reason="method")
    if parts.username is not None or parts.password is not None or parts.fragment:
        raise UrlPolicyError("BAD_URL")
    host = (parts.hostname or "").lower().rstrip(".")
    if not host or host in _LOCAL_HOSTS:
        raise UrlPolicyError("PRIVATE_HOST", reason="private_address")
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        if not _HOST.fullmatch(host):
            raise UrlPolicyError("BAD_HOST") from None
    else:
        # Literals are judged here; resolved names are judged again after DNS (gateway).
        from atlas.egress.addresses import is_public_address

        if not is_public_address(ip):
            raise UrlPolicyError("PRIVATE_HOST", reason="private_address")
    port = parts.port or default_port
    if port not in (80, 443):
        raise UrlPolicyError("BAD_PORT", reason="not_allowlisted")
    query = parts.query or ""
    check_query(query)
    path = parts.path or "/"
    normalized = f"{scheme}://{host}{'' if port == default_port else f':{port}'}{path}"
    if query:
        normalized += f"?{query}"
    return ParsedUrl(scheme=scheme, host=host, port=port, path=path, query=query, url=normalized)


def check_query(query: str) -> None:
    """Length and entropy caps on the query string (data-in-URL defence)."""
    if len(query) > MAX_QUERY_LEN:
        raise UrlPolicyError("QUERY_TOO_LONG", reason="limit")
    for key, value in parse_qsl(query, keep_blank_values=True):
        if len(key) > MAX_QUERY_PARAM_LEN or len(value) > MAX_QUERY_PARAM_LEN:
            raise UrlPolicyError("QUERY_PARAM_TOO_LONG", reason="limit")
        if _high_entropy(value):
            raise UrlPolicyError("QUERY_ENTROPY", reason="limit")


def _high_entropy(value: str) -> bool:
    """True when a parameter looks like encoded payload (long + high Shannon entropy)."""
    if len(value) < 24:
        return False
    counts = Counter(value)
    total = len(value)
    entropy = -sum((n / total) * math.log2(n / total) for n in counts.values())
    return entropy >= 4.5
