"""Weekday portfolio Discord digest: fixed template + schedule propose (no silent send)."""

from __future__ import annotations

import asyncio
from datetime import datetime
from typing import Any

import pytest

from atlas.core.pending import ActionProposer, ListEventSink, PendingActionStore
from atlas.core.taint import EMPTY_PROVENANCE
from atlas.integrations.market.portfolio.digest import (
    BLANKET_PROMPT,
    EASTERN,
    format_portfolio_digest,
    next_weekday_digest_at,
)
from atlas.integrations.market.portfolio.digest_schedule import propose_portfolio_digest
from atlas.policy.engine import Allowlists
from atlas.core.auditing import RecordingAuditSink
from atlas.policy.types import ProposalWarning


class _Figs:
    def __init__(self, latest: dict[str, Any] | None) -> None:
        self.latest = latest


def _figures() -> dict[str, Any]:
    return {
        "as_of": 1_700_000_000_000,
        "summary": {
            "total_value": "10000.00",
            "day_change": "125.50",
            "day_change_pct": 1.27,
            "total_gain": "800.00",
            "total_gain_pct": 8.7,
        },
        "holdings": [
            {"symbol": "AAA", "kind": "equity", "weight_pct": 40.0, "day_change_pct": 2.5, "gain_pct": 10.0},
            {"symbol": "BBB", "kind": "equity", "weight_pct": 35.0, "day_change_pct": -1.1, "gain_pct": 5.0},
            {"symbol": "CCC", "kind": "etf", "weight_pct": 25.0, "day_change_pct": 0.2, "gain_pct": 3.0},
        ],
    }


def test_format_is_short_and_structured() -> None:
    when = datetime(2026, 12, 1, 18, 0, tzinfo=EASTERN)  # Tuesday
    text = format_portfolio_digest(_figures(), when=when)
    assert "Portfolio digest — Tuesday 2026-12-01 ET" in text
    assert "Today: +1.27%" in text
    assert "Overall: +8.70%" in text
    assert "Top movers:" in text
    assert "AAA: +2.50%" in text
    assert "10000.00" not in text  # amounts off by default
    assert len(text) < 800


def test_format_amounts_opt_in() -> None:
    text = format_portfolio_digest(_figures(), include_amounts=True)
    assert "125.50 USD" in text
    assert "10000.00 USD" in text


def test_next_weekday_skips_weekend() -> None:
    friday_after = datetime(2026, 12, 4, 18, 1, tzinfo=EASTERN)  # Fri after 6pm
    nxt = next_weekday_digest_at(friday_after)
    assert nxt.weekday() == 0  # Monday
    assert nxt.hour == 18 and nxt.minute == 0

    saturday = datetime(2026, 12, 5, 12, 0, tzinfo=EASTERN)
    assert next_weekday_digest_at(saturday).date().isoformat() == "2026-12-07"


def test_blanket_prompt_names_structure() -> None:
    assert "get_portfolio" in BLANKET_PROMPT
    assert "discord.post" in BLANKET_PROMPT
    assert "Top movers" in BLANKET_PROMPT
    assert "omit channel_id" in BLANKET_PROMPT or "Do not ask which channel" in BLANKET_PROMPT


def test_propose_creates_pending_unattended() -> None:
    channel = "1577042571551572070"
    store = PendingActionStore()
    events = ListEventSink()
    audit = RecordingAuditSink("atlas-core")
    proposer = ActionProposer(store, audit, events, clock_ms=lambda: 1_700_000_000_000)
    allowlists = Allowlists(discord_channels=frozenset({channel}))

    async def go() -> str | None:
        return await propose_portfolio_digest(
            figures=_Figs(_figures()),
            proposer=proposer,
            allowlists=allowlists,
            channel_labels={channel: "#general"},
            when=datetime(2026, 12, 1, 18, 0, tzinfo=EASTERN),
        )

    action_id = asyncio.run(go())
    assert action_id is not None
    pending = store.get(action_id)
    assert pending is not None
    assert pending.kind == "discord.post"
    assert ProposalWarning.UNATTENDED_ORIGIN in pending.warnings
    assert "Portfolio digest — Tuesday 2026-12-01 ET" in pending.payload_canonical
    assert channel in pending.payload_canonical
    assert events.of_type("action.pending")


def test_propose_skips_when_locked() -> None:
    async def go() -> str | None:
        return await propose_portfolio_digest(
            figures=_Figs(None),
            proposer=ActionProposer(
                PendingActionStore(), RecordingAuditSink("atlas-core"), ListEventSink(), clock_ms=lambda: 1
            ),
            allowlists=Allowlists(discord_channels=frozenset({"1" * 18})),
            channel_labels={"1" * 18: "#x"},
        )

    assert asyncio.run(go()) is None


def test_propose_skips_wrong_channel_allowlist() -> None:
    async def go() -> str | None:
        return await propose_portfolio_digest(
            figures=_Figs(_figures()),
            proposer=ActionProposer(
                PendingActionStore(), RecordingAuditSink("atlas-core"), ListEventSink(), clock_ms=lambda: 1
            ),
            allowlists=Allowlists(discord_channels=frozenset({"9" * 18})),  # not the labeled one
            channel_labels={"1" * 18: "#general"},
        )

    assert asyncio.run(go()) is None
