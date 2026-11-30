"""Research fetch/search API (Phase 5, PLAN §2.13) for ``/run/atlas/egress-research.sock``.

The Mac interactive path uses ``atlas.egress.gateway.LocalResearchGateway`` in-process. On the Pi the
same shapes ride the Unix socket: peer ``atlas-research`` only; budgets, denylist, private-address
block and provenance are enforced here, never by the caller or the LLM.

Every request is audited as ``kind=egress`` with ``mode=fetch`` (``url``) or ``mode=search``
(``query_sha256`` only; the text goes to the research query log). Fetches reuse
``atlas.egress.addresses``; port 80 is allowed for research only (contracts/services.md §3).
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Final


class GatewayError(Exception):
    """A research gateway refusal. ``code`` is UPPER_SNAKE; ``reason`` matches audit ``block_reason``."""

    def __init__(self, code: str, *, reason: str | None = None) -> None:
        super().__init__(code)
        self.code = code
        self.reason = reason


@dataclass(frozen=True)
class FetchRequest:
    task_id: str
    url: str
    token: str = ""  # capability issued by the gateway; empty only in unit tests that skip tokens


@dataclass(frozen=True)
class FetchResult:
    url: str
    status: int
    content_sha256: str
    body: bytes
    tainted: bool = True  # fetched web content is always untrusted (PLAN §2.9)


@dataclass(frozen=True)
class SearchRequest:
    task_id: str
    query: str  # audited as a hash only; the text goes to the research query log
    token: str = ""


@dataclass(frozen=True)
class SearchHit:
    url: str
    title: str
    snippet: str


# Interactive / unattended budgets (PLAN §2.13). Tokens are tracked by the runner, not the gateway.
BUDGET_INTERACTIVE: Final = {"steps": 25, "time_s": 600, "tokens": 200_000, "bytes": 20_000_000, "pages": 30}
BUDGET_UNATTENDED: Final = {"steps": 40, "time_s": 1800, "tokens": 400_000, "bytes": 50_000_000, "pages": 60}


class ResearchGateway(ABC):
    """What ``atlas-egress`` offers ``atlas-research`` (and the Mac in-process stand-in)."""

    @abstractmethod
    def issue(self, task_id: str, *, unattended: bool = False) -> str:
        """Mint a capability token for ``task_id``. Revoked by ``revoke`` / kill switch."""

    @abstractmethod
    def revoke(self, token: str) -> None:
        """Invalidate a token; further search/fetch with it fails with ``kill_switch``."""

    @abstractmethod
    def allow_url(self, task_id: str, url: str) -> None:
        """Mark a URL as provenance-ok for this task (search hit or link from a fetched page)."""

    @abstractmethod
    async def fetch(self, request: FetchRequest) -> FetchResult: ...

    @abstractmethod
    async def search(self, request: SearchRequest) -> list[SearchHit]: ...
