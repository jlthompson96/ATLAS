"""In-process research gateway (Mac interactive path; same rules as the future Unix-socket service).

Budgets, provenance, private-address block, query-string caps and kill-switch revocation live here
(PLAN §2.13). Search backends: a deterministic fake corpus (tests / default Mac), or a private
SearXNG on loopback. Fetch backends: the fake corpus, or a real GET to a pinned public address.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import logging
import os
import re
import secrets
import socket
import ssl
import threading
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from http.client import HTTPConnection, HTTPException, HTTPSConnection
from pathlib import Path
from typing import Any, Final
from urllib.error import HTTPError, URLError
from urllib.parse import quote_plus, urlparse
from urllib.request import Request, urlopen

from atlas.core.auditing import AuditSink
from atlas.egress.addresses import IPNetwork, is_public_address, normalize
from atlas.egress.config import DEFAULT_CONFIG, load_config
from atlas.egress.proxy import audit_host
from atlas.egress.research_api import (
    BUDGET_INTERACTIVE,
    BUDGET_UNATTENDED,
    FetchRequest,
    FetchResult,
    GatewayError,
    ResearchGateway,
    SearchHit,
    SearchRequest,
)
from atlas.egress.url_policy import UrlPolicyError, parse_http_url

log = logging.getLogger("atlas.egress.gateway")

MAX_SEARCH_HITS: Final = 8
MAX_BODY_BYTES: Final = 512 * 1024
SEARCH_TIMEOUT_S: Final = 20.0
FETCH_TIMEOUT_S: Final = 15.0  # per socket operation
FETCH_TOTAL_S: Final = 30.0  # the whole request, connect to last byte (a slow drip can't hold a fetch longer)
SEARCH_TOTAL_S: Final = 25.0
_DENY_HOST_SUFFIXES: Final = (".onion", ".i2p", ".local")


_WIKIPEDIA_SUFFIX: Final = ".wikipedia.org"

# FI-11: research never queries a search engine itself; only SearXNG (atlas-search) does. The allowlist denies
# the four engines SearXNG uses; these deny the rest. A brand matches as a label followed only by a public
# suffix (``google.de``, ``www.google.co.uk``, ``html.duckduckgo.com``) and takes every subdomain with it, so
# ``developers.google.com`` is refused too: failing closed costs a few documentation sources. Domains in
# ``_SEARCH_ENGINE_DOMAINS`` match themselves and their subdomains.
_SEARCH_ENGINE_BRANDS: Final = frozenset(
    {"baidu", "bing", "duckduckgo", "ecosia", "google", "mojeek", "qwant", "startpage", "yandex"}
)
_SEARCH_ENGINE_DOMAINS: Final = ("ask.com", "kagi.com", "search.aol.com", "search.brave.com", "search.yahoo.com")


def _is_search_engine_host(host: str) -> bool:
    labels = host.lower().rstrip(".").split(".")
    for i, label in enumerate(labels[:-1]):
        tail = labels[i + 1 :]
        if label in _SEARCH_ENGINE_BRANDS and len(tail) <= 2 and all(len(t) <= 3 for t in tail):
            return True
    h = ".".join(labels)
    return any(h == d or h.endswith("." + d) for d in _SEARCH_ENGINE_DOMAINS)


def _is_wikipedia_host(host: str) -> bool:
    h = host.lower().rstrip(".")
    return h == "wikipedia.org" or h.endswith(_WIKIPEDIA_SUFFIX)


def integration_hosts(path: Path | None = None) -> frozenset[str]:
    """Every host another service may reach through the CONNECT proxy (``allowlist.json``, = services.md §3).

    Research never may (UW-4, PLAN §8.8): ``atlas-research`` has no integration hostnames, so an unattended or
    injected task cannot reach the Gmail, Discord, Calendar, weather, market, or search-engine APIs through
    the research gateway. ``atlas-search``'s Wikipedia host(s) are exempt so Wikipedia articles stay
    fetchable as research sources (ADR 0005). A malformed allowlist raises ``ConfigError``, so the gateway
    fails closed instead of starting without it.
    """
    config = load_config(path or DEFAULT_CONFIG)
    return frozenset(
        host
        for name, caller in config.callers.items()
        for host in caller.hosts
        if not (name == "atlas-search" and _is_wikipedia_host(host))
    )


_LOOPBACK_SEARX_HOSTS: Final = frozenset({"127.0.0.1", "::1", "localhost"})

SearchFn = Callable[[str], Awaitable[list[SearchHit]]]
FetchFn = Callable[[str, str, int], Awaitable[tuple[int, bytes]]]  # url, host, port → status, body


@dataclass
class _TaskState:
    task_id: str
    token: str
    unattended: bool
    started: float
    pages: int = 0
    bytes_in: int = 0
    steps: int = 0
    allowed: set[str] = field(default_factory=set)
    alive: bool = True
    inflight: set[asyncio.Task[Any]] = field(default_factory=set)


# --- fake corpus (tests + Mac without SearXNG) -----------------------------------------------------

_FAKE_PAGES: Final[Mapping[str, bytes]] = {
    "https://en.wikipedia.org/wiki/Solar_panel": (
        b"<html><body><h1>Solar panel</h1><p>A solar panel converts sunlight into electricity. "
        b"Photovoltaic modules are the common form for homes. Typical residential arrays are rated "
        b"in kilowatts. See also battery storage.</p>"
        b'<p><a href="https://en.wikipedia.org/wiki/Photovoltaics">Photovoltaics</a></p></body></html>'
    ),
    "https://en.wikipedia.org/wiki/Photovoltaics": (
        b"<html><body><h1>Photovoltaics</h1><p>Photovoltaics is the conversion of light into "
        b"electricity using semiconducting materials. Efficiency of commercial panels is often "
        b"around 15 to 22 percent.</p></body></html>"
    ),
    "https://example.org/hiking-boots-2026": (
        b"<html><body><h1>Hiking boots 2026</h1><p>Waterproof membranes and sticky rubber outsoles "
        b"remain the main upgrades this year. Look for a supportive midsole on rocky trails.</p>"
        b"</body></html>"
    ),
    "https://example.org/tts-voices": (
        b"<html><body><h1>Open-source TTS</h1><p>Piper and Kokoro are common on-device options. "
        b"Piper has many English voices; Kokoro is lighter.</p></body></html>"
    ),
    "https://en.wikipedia.org/wiki/Saturn": (
        b"<html><body><h1>Saturn</h1><p>Saturn is the sixth planet from the Sun and the second-largest "
        b"in the Solar System, after Jupiter. It is a gas giant with an extensive ring system made "
        b"mostly of ice particles, with some rock and dust.</p>"
        b'<p><a href="https://en.wikipedia.org/wiki/Rings_of_Saturn">Rings of Saturn</a></p></body></html>'
    ),
    "https://en.wikipedia.org/wiki/Rings_of_Saturn": (
        b"<html><body><h1>Rings of Saturn</h1><p>The rings of Saturn are the most extensive in the "
        b"Solar System. They consist of countless small particles, ranging from micrometres to metres "
        b"in size, that orbit Saturn.</p></body></html>"
    ),
}

_FAKE_SEARCH: Final[tuple[tuple[tuple[str, ...], tuple[SearchHit, ...]], ...]] = (
    (
        ("solar", "photovoltaic", "pv "),
        (
            SearchHit("https://en.wikipedia.org/wiki/Solar_panel", "Solar panel", "Converts sunlight into electricity"),
            SearchHit("https://en.wikipedia.org/wiki/Photovoltaics", "Photovoltaics", "Light into electricity"),
        ),
    ),
    (
        ("hik", "boot"),
        (SearchHit("https://example.org/hiking-boots-2026", "Hiking boots 2026", "Waterproof membranes"),),
    ),
    (
        ("tts", "piper", "voice"),
        (SearchHit("https://example.org/tts-voices", "Open-source TTS", "Piper and Kokoro"),),
    ),
    (
        ("saturn", "ringed planet"),
        (
            SearchHit("https://en.wikipedia.org/wiki/Saturn", "Saturn", "Sixth planet from the Sun"),
            SearchHit(
                "https://en.wikipedia.org/wiki/Rings_of_Saturn", "Rings of Saturn", "Extensive ice and dust rings"
            ),
        ),
    ),
)


async def fake_search(query: str) -> list[SearchHit]:
    """Keyword match only. Unknown topics return no hits — never a random unrelated page."""
    q = query.lower()
    for keys, hits in _FAKE_SEARCH:
        if any(k in q for k in keys):
            return list(hits)
    return []


async def fake_fetch(url: str, host: str, port: int) -> tuple[int, bytes]:
    body = _FAKE_PAGES.get(url)
    if body is None:
        # Try without query string variants already normalized by parse_http_url.
        raise GatewayError("NOT_FOUND", reason="not_allowlisted")
    return 200, body


# --- SearXNG (optional live) -----------------------------------------------------------------------


class SearxError(Exception):
    """Controlled failure talking to a private SearXNG. ``message`` is safe to log (no query text)."""

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


def normalize_searx_base_url(base_url: str) -> str:
    """Require an absolute http(s) URL on loopback (Mac ``--searx-url``). Raises ``ValueError``."""
    if not isinstance(base_url, str) or not base_url.strip():
        raise ValueError("SearXNG URL is empty; expected e.g. http://127.0.0.1:8888")
    raw = base_url.strip()
    parts = urlparse(raw)
    if parts.scheme not in ("http", "https"):
        raise ValueError("SearXNG URL must be http:// or https:// on loopback")
    if parts.username is not None or parts.password is not None or parts.query or parts.fragment:
        raise ValueError("SearXNG URL must be just scheme://host[:port] with optional path")
    host = (parts.hostname or "").lower().rstrip(".")
    if host not in _LOOPBACK_SEARX_HOSTS:
        raise ValueError("SearXNG URL must target 127.0.0.1, ::1, or localhost (private instance only)")
    # Prefer the numeric loopback form in logs and requests (avoids odd localhost resolution).
    if host == "localhost":
        host = "127.0.0.1"
    port = parts.port
    if port is None:
        port = 443 if parts.scheme == "https" else 80
    path = (parts.path or "").rstrip("/")
    if path in ("", "/"):
        path = ""
    return f"{parts.scheme}://{host}:{port}{path}"


def searx_search(base_url: str) -> SearchFn:
    """JSON search against a private SearXNG (``search.formats`` must include ``json``)."""
    endpoint_base = normalize_searx_base_url(base_url)

    async def _search(query: str) -> list[SearchHit]:
        endpoint = endpoint_base + "/search?q=" + quote_plus(query) + "&format=json"
        # Loopback SearXNG only (Mac --searx-url); Pi path will use the egress socket instead.
        # endpoint is normalize_searx_base_url()'d to loopback only (not user-controlled host).
        req = Request(endpoint, headers={"Accept": "application/json", "User-Agent": "atlas-research/0"})  # noqa: S310

        def _get() -> bytes:
            try:
                with urlopen(req, timeout=SEARCH_TIMEOUT_S) as resp:  # noqa: S310
                    ctype = (resp.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
                    raw = bytes(resp.read(MAX_BODY_BYTES + 1))
            except HTTPError as exc:
                if exc.code == 403:
                    raise SearxError(
                        "SearXNG refused JSON (enable search.formats json and set server.limiter false)"
                    ) from exc
                raise SearxError(f"SearXNG HTTP {exc.code}") from exc
            except URLError as exc:
                raise SearxError(
                    f"SearXNG unreachable at {endpoint_base} (is deploy/searxng up? see docs/runbooks/research-dev.md)"
                ) from exc
            except TimeoutError as exc:
                raise SearxError("SearXNG timed out") from exc
            if len(raw) > MAX_BODY_BYTES:
                raise SearxError("SearXNG response too large")
            if ctype and "json" not in ctype and not raw.lstrip().startswith((b"{", b"[")):
                raise SearxError("SearXNG returned non-JSON (add json under search.formats in settings.yml)")
            return raw

        try:
            raw = await asyncio.wait_for(asyncio.ensure_future(asyncio.to_thread(_get)), SEARCH_TOTAL_S)
        except TimeoutError as exc:
            raise SearxError("SearXNG timed out") from exc
        try:
            data = json.loads(raw.decode("utf-8", errors="replace"))
        except json.JSONDecodeError as exc:
            raise SearxError("SearXNG returned invalid JSON") from exc
        if not isinstance(data, dict):
            raise SearxError("SearXNG JSON root must be an object")
        results = data.get("results")
        if results is None:
            return []
        if not isinstance(results, list):
            raise SearxError("SearXNG results field must be a list")
        hits: list[SearchHit] = []
        for row in results[:MAX_SEARCH_HITS]:
            if not isinstance(row, dict):
                continue
            url = str(row.get("url") or "")
            title = str(row.get("title") or "")[:200]
            snippet = str(row.get("content") or row.get("snippet") or "")[:400]
            if url and title:
                hits.append(SearchHit(url=url, title=title, snippet=snippet))
        return hits

    return _search


# --- live page fetch (Mac --searx-url) -------------------------------------------------------------


class _Abortable:
    """Lets the event loop end a blocking fetch thread: closing the socket wakes its recv at once."""

    def __init__(self) -> None:
        self.aborted = False
        self.sock: socket.socket | None = None

    def abort(self) -> None:
        self.aborted = True
        sock = self.sock
        if sock is not None:
            with contextlib.suppress(OSError):
                socket.socket.shutdown(sock, socket.SHUT_RDWR)


def live_http_fetch_for(site_prefixes: tuple[IPNetwork, ...] = ()) -> FetchFn:
    """``FetchFn``: DNS once → public unicast only (and not the site's own prefixes) → GET the pinned IP
    (no redirects; RT-9). The whole request is bounded by ``FETCH_TOTAL_S``, and cancelling it (the kill
    switch) closes the socket, so the thread does not outlive the task (KS-1)."""

    async def fetch(url: str, host: str, port: int) -> tuple[int, bytes]:
        box = _Abortable()
        work = asyncio.ensure_future(asyncio.to_thread(_live_http_fetch_blocking, url, host, port, site_prefixes, box))
        try:
            return await asyncio.wait_for(work, FETCH_TOTAL_S)
        except TimeoutError as exc:
            box.abort()
            raise GatewayError("FETCH_FAILED", reason="limit") from exc
        except asyncio.CancelledError:
            box.abort()
            raise

    return fetch


live_http_fetch: Final = live_http_fetch_for()


def _live_http_fetch_blocking(
    url: str, host: str, port: int, site_prefixes: tuple[IPNetwork, ...] = (), box: _Abortable | None = None
) -> tuple[int, bytes]:
    box = box or _Abortable()
    try:
        parsed = parse_http_url(url)
    except UrlPolicyError as exc:
        raise GatewayError(exc.code, reason=exc.reason) from exc
    if parsed.host != host or parsed.port != port:
        raise GatewayError("BAD_URL", reason="malformed_request")

    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM, proto=socket.IPPROTO_TCP)
    except OSError as exc:
        raise GatewayError("DNS_FAILED", reason="dns") from exc

    pinned: str | None = None
    for _family, _type, _proto, _canon, sockaddr in infos:
        ip = normalize(str(sockaddr[0]))
        if ip is None or not is_public_address(ip, site_prefixes):
            continue
        pinned = str(ip)
        break
    if pinned is None:
        raise GatewayError("PRIVATE_HOST", reason="private_address")

    path = parsed.path or "/"
    if parsed.query:
        path = f"{path}?{parsed.query}"
    headers = {
        "Host": host if port in (80, 443) else f"{host}:{port}",
        "User-Agent": "atlas-research/0",
        "Accept": "text/html,application/xhtml+xml;q=0.9,*/*;q=0.8",
        "Connection": "close",
    }

    conn: HTTPConnection | HTTPSConnection | None = None
    try:
        if parsed.scheme == "https":
            ctx = ssl.create_default_context()
            https = HTTPSConnection(host, port=port, timeout=FETCH_TIMEOUT_S, context=ctx)
            https.connect = _pinned_https_connect(https, pinned, host, port, ctx)  # type: ignore[method-assign]
            conn = https
        else:
            conn = HTTPConnection(pinned, port=port, timeout=FETCH_TIMEOUT_S)
            headers["Host"] = host if port == 80 else f"{host}:{port}"
        if box.aborted:
            raise GatewayError("FETCH_FAILED", reason="limit")
        conn.connect()
        box.sock = conn.sock
        if box.aborted:
            raise GatewayError("FETCH_FAILED", reason="limit")
        conn.request("GET", path, headers=headers)
        resp = conn.getresponse()
        # Do not follow redirects: a 3xx Location could point at a private host (SSRF).
        if 300 <= resp.status < 400:
            raise GatewayError("REDIRECT", reason="method")
        body = resp.read(MAX_BODY_BYTES + 1)
        status = int(resp.status)
    except GatewayError:
        raise
    except (OSError, ssl.SSLError, TimeoutError, HTTPException, UnicodeError) as exc:
        # HTTPException: a hostile server's IncompleteRead / LineTooLong; UnicodeError: a non-ASCII path.
        # Either is one failed page, audited as blocked, not an aborted task (review N4).
        raise GatewayError("FETCH_FAILED", reason="limit") from exc
    finally:
        box.sock = None
        if conn is not None:
            with contextlib.suppress(OSError):
                conn.close()

    if len(body) > MAX_BODY_BYTES:
        body = body[:MAX_BODY_BYTES]
    return status, body


def _pinned_https_connect(
    conn: HTTPSConnection,
    pinned_ip: str,
    server_hostname: str,
    port: int,
    ctx: ssl.SSLContext,
) -> Callable[[], None]:
    def connect() -> None:
        sock = socket.create_connection((pinned_ip, port), timeout=conn.timeout)
        try:
            conn.sock = ctx.wrap_socket(sock, server_hostname=server_hostname)
        except Exception:
            sock.close()
            raise

    return connect


# --- gateway ---------------------------------------------------------------------------------------


class LocalResearchGateway(ResearchGateway):
    """In-process gateway: capability tokens, budgets, provenance, address policy, audit."""

    def __init__(
        self,
        audit: AuditSink,
        *,
        search: SearchFn = fake_search,
        fetch: FetchFn | None = None,
        denylist: Sequence[str] = (),
        monotonic: Callable[[], float] = time.monotonic,
        query_log: list[tuple[str, str]] | None = None,
        query_log_path: Path | None = None,
        wall_clock: Callable[[], float] = time.time,
    ) -> None:
        self._audit = audit
        self._search = search
        self._fetch = fetch or fake_fetch
        # Integration hosts are always denied (UW-4); ``denylist`` adds to them and cannot remove any.
        self._denylist = tuple(sorted({h.lower().rstrip(".") for h in denylist} | integration_hosts()))
        self._monotonic = monotonic
        self._query_log = query_log  # (task_id, query) for tests; never audited as text
        self._query_log_path = query_log_path
        self._query_log_lock = threading.Lock()
        self._wall_clock = wall_clock
        if query_log_path is not None:
            self._rotate_query_log(query_log_path)  # a restart after a quiet month still expires old queries
        self._tasks: dict[str, _TaskState] = {}  # token → state
        self._by_task: dict[str, str] = {}  # task_id → token

    def issue(self, task_id: str, *, unattended: bool = False) -> str:
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}", task_id):
            raise GatewayError("BAD_TASK")
        old = self._by_task.get(task_id)
        if old is not None:
            self.revoke(old)
        token = "tok-" + secrets.token_hex(12)
        state = _TaskState(task_id=task_id, token=token, unattended=unattended, started=self._monotonic())
        self._tasks[token] = state
        self._by_task[task_id] = token
        return token

    def revoke(self, token: str) -> None:
        state = self._tasks.get(token)
        if state is None:
            return
        state.alive = False
        self._tasks.pop(token, None)
        if self._by_task.get(state.task_id) == token:
            del self._by_task[state.task_id]
        for task in list(state.inflight):
            task.cancel()

    def allow_url(self, task_id: str, url: str) -> None:
        token = self._by_task.get(task_id)
        if token is None:
            raise GatewayError("UNKNOWN_TASK")
        state = self._tasks[token]
        try:
            parsed = parse_http_url(url)
        except UrlPolicyError as exc:
            raise GatewayError(exc.code, reason=exc.reason) from exc
        state.allowed.add(parsed.url)

    def _state(self, task_id: str, token: str) -> _TaskState:
        state = self._tasks.get(token)
        if state is None or not state.alive or state.task_id != task_id:
            raise GatewayError("KILLED", reason="kill_switch")
        return state

    @staticmethod
    def _revoked(state: _TaskState) -> bool:
        return not state.alive

    def _budget(self, state: _TaskState) -> Mapping[str, int]:
        return BUDGET_UNATTENDED if state.unattended else BUDGET_INTERACTIVE

    def _check_budget(self, state: _TaskState, *, pages: int = 0, bytes_in: int = 0) -> None:
        budget = self._budget(state)
        elapsed = self._monotonic() - state.started
        if elapsed > budget["time_s"]:
            raise GatewayError("BUDGET_TIME", reason="budget_exceeded")
        if state.steps + 1 > budget["steps"]:
            raise GatewayError("BUDGET_STEPS", reason="budget_exceeded")
        if state.pages + pages > budget["pages"]:
            raise GatewayError("BUDGET_PAGES", reason="budget_exceeded")
        if state.bytes_in + bytes_in > budget["bytes"]:
            raise GatewayError("BUDGET_BYTES", reason="budget_exceeded")

    def _host_denied(self, host: str) -> bool:
        h = host.lower().rstrip(".")
        if any(h == d or h.endswith("." + d) for d in self._denylist):
            return True
        if _is_search_engine_host(h):
            return True
        return any(h.endswith(suf) for suf in _DENY_HOST_SUFFIXES)

    async def search(self, request: SearchRequest) -> list[SearchHit]:
        state = self._state(request.task_id, request.token)
        self._check_budget(state)
        query = request.query.strip()
        if not query or len(query) > 300 or "\n" in query or "\r" in query:
            await self._audit_search(state, query, decision="blocked", reason="malformed_request", code="BAD_QUERY")
            raise GatewayError("BAD_QUERY", reason="malformed_request")
        state.steps += 1
        if self._query_log is not None:
            self._query_log.append((state.task_id, query))
        if self._query_log_path is not None:
            await asyncio.to_thread(self._append_query_log, state.task_id, query)
        if self._revoked(state):
            await self._audit_search(state, query, decision="blocked", reason="kill_switch", code="KILLED")
            raise GatewayError("KILLED", reason="kill_switch")
        search_task: asyncio.Task[list[SearchHit]] = asyncio.ensure_future(
            asyncio.wait_for(self._search(query), timeout=SEARCH_TIMEOUT_S)
        )
        state.inflight.add(search_task)
        try:
            hits = await search_task
        except asyncio.CancelledError:
            if self._revoked(state):
                await self._audit_search(state, query, decision="blocked", reason="kill_switch", code="KILLED")
                raise GatewayError("KILLED", reason="kill_switch") from None
            raise
        except SearxError as exc:
            log.warning("research search failed: %s", exc.message)
            await self._audit_search(state, query, decision="blocked", reason="limit", code="SEARCH_FAILED")
            raise GatewayError("SEARCH_FAILED", reason="limit") from exc
        except TimeoutError as exc:
            log.warning("research search failed: timeout")
            await self._audit_search(state, query, decision="blocked", reason="limit", code="SEARCH_FAILED")
            raise GatewayError("SEARCH_FAILED", reason="limit") from exc
        except Exception as exc:
            log.warning("research search failed: %s", type(exc).__name__)
            await self._audit_search(state, query, decision="blocked", reason="limit", code="SEARCH_FAILED")
            raise GatewayError("SEARCH_FAILED", reason="limit") from exc
        finally:
            state.inflight.discard(search_task)
        if self._revoked(state):
            await self._audit_search(state, query, decision="blocked", reason="kill_switch", code="KILLED")
            raise GatewayError("KILLED", reason="kill_switch")
        allowed: list[SearchHit] = []
        for hit in hits[:MAX_SEARCH_HITS]:
            try:
                parsed = parse_http_url(hit.url)
            except UrlPolicyError:
                continue
            if self._host_denied(parsed.host):
                continue
            state.allowed.add(parsed.url)
            allowed.append(SearchHit(url=parsed.url, title=hit.title[:200], snippet=hit.snippet[:400]))
        await self._audit_search(state, query, decision="allowed", host="127.0.0.1")
        return allowed

    async def fetch(self, request: FetchRequest) -> FetchResult:
        state = self._state(request.task_id, request.token)
        self._check_budget(state, pages=1)
        try:
            parsed = parse_http_url(request.url)
        except UrlPolicyError as exc:
            await self._audit_fetch(state, request.url, decision="blocked", reason=exc.reason, code=exc.code)
            raise GatewayError(exc.code, reason=exc.reason) from exc
        if self._host_denied(parsed.host):
            await self._audit_fetch(state, parsed.url, decision="blocked", reason="denylisted", code="DENYLIST")
            raise GatewayError("DENYLIST", reason="denylisted")
        if parsed.url not in state.allowed:
            await self._audit_fetch(state, parsed.url, decision="blocked", reason="provenance", code="NO_PROVENANCE")
            raise GatewayError("NO_PROVENANCE", reason="provenance")
        # Backends decide how to retrieve bytes. ``live_http_fetch`` resolves, checks public
        # addresses, then GETs the pinned IP; ``fake_fetch`` and test stubs skip the wire.
        fetch_task: asyncio.Task[tuple[int, bytes]] = asyncio.ensure_future(
            self._fetch(parsed.url, parsed.host, parsed.port)
        )
        state.inflight.add(fetch_task)
        try:
            status, body = await fetch_task
        except asyncio.CancelledError:
            if self._revoked(state):
                await self._audit_fetch(state, parsed.url, decision="blocked", reason="kill_switch", code="KILLED")
                raise GatewayError("KILLED", reason="kill_switch") from None
            raise
        except GatewayError as exc:
            await self._audit_fetch(state, parsed.url, decision="blocked", reason=exc.reason, code=exc.code)
            raise
        finally:
            state.inflight.discard(fetch_task)
        if self._revoked(state):
            await self._audit_fetch(state, parsed.url, decision="blocked", reason="kill_switch", code="KILLED")
            raise GatewayError("KILLED", reason="kill_switch")
        if len(body) > MAX_BODY_BYTES:
            body = body[:MAX_BODY_BYTES]
        self._check_budget(state, pages=1, bytes_in=len(body))
        state.steps += 1
        state.pages += 1
        state.bytes_in += len(body)
        digest = hashlib.sha256(body).hexdigest()
        await self._audit_fetch(
            state,
            parsed.url,
            decision="allowed",
            host=parsed.host,
            port=parsed.port,
            bytes_in=len(body),
            content_sha256=digest,
        )
        # Links in the page become provenance for later fetches (capped).
        for link in _extract_links(body)[:40]:
            with contextlib.suppress(UrlPolicyError, GatewayError):
                link_parsed = parse_http_url(link)
                if not self._host_denied(link_parsed.host):
                    state.allowed.add(link_parsed.url)
        return FetchResult(url=parsed.url, status=status, content_sha256=digest, body=body)

    # PLAN T10: the card is unencrypted, so plain-text research queries are kept for a short time only. One file
    # per UTC day (``research-queries.jsonl.YYYY-MM-DD`` once the day is over); files older than
    # ``QUERY_LOG_RETENTION_DAYS`` are deleted at the first write of a new day and at start-up. A day that passes
    # ``_MAX_QUERY_LOG_BYTES`` starts again (the earlier part of that day is dropped), so the total stays bounded.
    _MAX_QUERY_LOG_BYTES: Final = 4 * 1024 * 1024
    QUERY_LOG_RETENTION_DAYS: Final = 30
    _QUERY_LOG_DAY: Final = re.compile(r"\.(\d{4}-\d{2}-\d{2})$")

    @staticmethod
    def _utc_day(ts: float) -> str:
        return time.strftime("%Y-%m-%d", time.gmtime(ts))

    def _rotate_query_log(self, path: Path) -> None:
        """Close out a previous day's file (or a full one), then delete days past retention. Caller holds the lock."""
        now = self._wall_clock()
        today = self._utc_day(now)
        if path.is_file():
            st = path.stat()
            day = self._utc_day(st.st_mtime)
            if day != today or st.st_size >= self._MAX_QUERY_LOG_BYTES:
                path.replace(path.with_name(f"{path.name}.{day}"))
        if not path.parent.is_dir():
            return
        cutoff = self._utc_day(now - self.QUERY_LOG_RETENTION_DAYS * 86400)
        for old in path.parent.glob(path.name + ".*"):
            m = self._QUERY_LOG_DAY.search(old.name)
            if m is None or old.name != f"{path.name}.{m.group(1)}":
                continue
            if m.group(1) < cutoff:
                with contextlib.suppress(FileNotFoundError):
                    old.unlink()

    def _append_query_log(self, task_id: str, query: str) -> None:
        path = self._query_log_path
        if path is None:
            return
        line = json.dumps({"ts_ms": int(self._wall_clock() * 1000), "task_id": task_id, "query": query}) + "\n"
        with self._query_log_lock:
            path.parent.mkdir(parents=True, exist_ok=True)
            self._rotate_query_log(path)
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
            try:
                os.write(fd, line.encode("utf-8"))
            finally:
                os.close(fd)

    async def _audit_search(
        self,
        state: _TaskState,
        query: str,
        *,
        decision: str,
        reason: str | None = None,
        code: str | None = None,
        host: str = "127.0.0.1",
    ) -> None:
        egress: dict[str, Any] = {
            "caller": "atlas-research",
            "mode": "search",
            "host": audit_host(host),
            "decision": decision,
            "query_sha256": hashlib.sha256(query.encode()).hexdigest(),
            "task_id": state.task_id,
        }
        if reason:
            egress["block_reason"] = reason
        result: dict[str, Any] = {"status": "ok" if decision == "allowed" else "denied"}
        if code:
            result["code"] = code
        await self._audit.append({"kind": "egress", "context": "system", "egress": egress, "result": result})

    async def _audit_fetch(
        self,
        state: _TaskState,
        url: str,
        *,
        decision: str,
        reason: str | None = None,
        code: str | None = None,
        host: str | None = None,
        port: int | None = None,
        bytes_in: int | None = None,
        content_sha256: str | None = None,
    ) -> None:
        egress: dict[str, Any] = {
            "caller": "atlas-research",
            "mode": "fetch",
            "host": audit_host(host or _host_of(url)),
            "decision": decision,
            "url": url[:2048],
            "task_id": state.task_id,
        }
        if port is not None:
            egress["port"] = port
        if reason:
            egress["block_reason"] = reason
        if bytes_in is not None:
            egress["bytes_in"] = bytes_in
        if content_sha256 is not None:
            egress["content_sha256"] = content_sha256
        result: dict[str, Any] = {"status": "ok" if decision == "allowed" else "denied"}
        if code:
            result["code"] = code
        await self._audit.append({"kind": "egress", "context": "system", "egress": egress, "result": result})


def _host_of(url: str) -> str | None:
    try:
        return parse_http_url(url).host
    except UrlPolicyError:
        return None


_HREF: Final = re.compile(rb"""href\s*=\s*["'](https?://[^"'>\s]+)["']""", re.I)


def _extract_links(body: bytes) -> list[str]:
    return [m.group(1).decode("ascii", errors="ignore") for m in _HREF.finditer(body[:MAX_BODY_BYTES])]
