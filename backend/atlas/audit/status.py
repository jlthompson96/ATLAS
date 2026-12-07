"""What the HUD's Egress / audit panel shows (events.v1 ``EgressAuditData``), counted from audit records.

Counts and timestamps only, never record content. The Mac dev server counts its JSONL files with this
(``atlas.core.auditing.jsonl_status``). On the Pi, atlas-audit answers ``status`` on ``audit.sock`` from
``StatusStore`` (services.md 1.11.0); atlas-core turns that reply into an ``AuditStatus`` here.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any, Final, Literal

DAY_MS: Final = 24 * 60 * 60 * 1000
# atlas-core: proxy is up when atlas-audit's last egress heartbeat is this fresh (proposal 2026-12-07).
EGRESS_UP_MS: Final = 90_000

ChainState = Literal["ok", "broken", "unverified"]
ProxyState = Literal["up", "down"]

# atlas-egress writes rate-limited denials as one aggregate record per caller and reason, with the number in
# ``task_id`` (audit-record.v1 has no count field yet; contracts/proposals/2026-11-17-…-egress-count.md §2).
_SUPPRESSED: Final = re.compile(r"suppressed-([1-9][0-9]{0,8})")


@dataclass(frozen=True, slots=True)
class Tally:
    """Records in a window, and the egress decisions they stand for."""

    records: int = 0
    allowed: int = 0
    blocked: int = 0

    def __add__(self, other: Tally) -> Tally:
        return Tally(self.records + other.records, self.allowed + other.allowed, self.blocked + other.blocked)


@dataclass(frozen=True, slots=True)
class AuditStatus:
    """One answer for the panel. ``last_verified_at`` is when ``chain`` was last decided by a full check."""

    chain: ChainState
    proxy: ProxyState
    tally: Tally
    last_verified_at: int | None = None
    last_checkpoint_at: int | None = None


def egress_events(record: Mapping[str, Any]) -> int:
    """How many egress decisions one ``egress`` record stands for (1, or N for a ``suppressed-N`` aggregate)."""
    egress = record.get("egress")
    task_id = egress.get("task_id") if isinstance(egress, Mapping) else None
    if isinstance(task_id, str) and (match := _SUPPRESSED.fullmatch(task_id)):
        return int(match.group(1))
    return 1


def tally_one(record: Mapping[str, Any], since_ms: int) -> Tally:
    """This record's share of the window that starts at ``since_ms`` (inclusive)."""
    ts = record.get("ts")
    if isinstance(ts, bool) or not isinstance(ts, int) or ts < since_ms:
        return Tally()
    egress = record.get("egress") if record.get("kind") == "egress" else None
    decision = egress.get("decision") if isinstance(egress, Mapping) else None
    if decision == "allowed":
        return Tally(1, egress_events(record), 0)
    if decision == "blocked":
        return Tally(1, 0, egress_events(record))
    return Tally(1, 0, 0)


def tally(records: Iterable[Mapping[str, Any]], since_ms: int) -> Tally:
    total = Tally()
    for record in records:
        total += tally_one(record, since_ms)
    return total


def status_from_reply(reply: Mapping[str, Any], now_ms: int) -> AuditStatus:
    """Build an ``AuditStatus`` from atlas-audit's ``status`` reply (proxy from ``egress_seen_at``)."""
    chain_raw = reply.get("chain")
    chain: ChainState = chain_raw if chain_raw in ("ok", "broken", "unverified") else "unverified"
    seen = reply.get("egress_seen_at")
    proxy: ProxyState = (
        "up" if isinstance(seen, int) and not isinstance(seen, bool) and now_ms - seen <= EGRESS_UP_MS else "down"
    )

    def _count(key: str) -> int:
        value = reply.get(key, 0)
        return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else 0

    def _ts(key: str) -> int | None:
        value = reply.get(key)
        return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else None

    return AuditStatus(
        chain,
        proxy,
        Tally(_count("records_24h"), _count("egress_allowed_24h"), _count("egress_blocked_24h")),
        last_verified_at=_ts("last_verified_at"),
        last_checkpoint_at=_ts("last_checkpoint_at"),
    )


def panel_payload(status: AuditStatus, now_ms: int, *, stale_since: int | None = None) -> dict[str, Any]:
    """The ``panel.update`` payload for ``egress_audit`` (public, never redacted: events.v1)."""
    audit: dict[str, Any] = {"chain": status.chain, "records_24h": status.tally.records}
    if status.last_verified_at is not None:
        audit["last_verified_at"] = status.last_verified_at
    if status.last_checkpoint_at is not None:
        audit["last_checkpoint_at"] = status.last_checkpoint_at
    payload: dict[str, Any] = {
        "panel_id": "egress_audit",
        "sensitivity": "public",
        "redacted": False,
        "updated_at": now_ms,
        "data": {
            "egress": {
                "proxy": status.proxy,
                "allowed_24h": status.tally.allowed,
                "blocked_24h": status.tally.blocked,
            },
            "audit": audit,
        },
    }
    if stale_since is not None:
        payload["stale_since"] = stale_since
    return payload
