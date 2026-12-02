"""Weekday 18:00 America/New_York portfolio digest → pending ``discord.post`` (approval still required)."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Mapping
from datetime import datetime
from typing import Any, Final, Protocol

from atlas.core.pending import ActionProposer, Draft, ProposalFailed, resolve_channel_id
from atlas.core.taint import EMPTY_PROVENANCE
from atlas.integrations.market.portfolio.digest import EASTERN, format_portfolio_digest, next_weekday_digest_at
from atlas.policy.engine import ArgTaint, Decision, PolicyInput, ProposedAction, Verdict, decide
from atlas.policy.payloads import display_clean
from atlas.policy.types import ActionKind, Context, ProposalWarning, ToolTag

log = logging.getLogger("atlas.market.digest")

DIGEST_HOUR_ET: Final = 18
DIGEST_MINUTE_ET: Final = 0


class _FiguresSource(Protocol):
    @property
    def latest(self) -> Mapping[str, Any] | None: ...


async def run_portfolio_digest_loop(
    *,
    figures: _FiguresSource,
    proposer: ActionProposer,
    allowlists: Any,
    channel_labels: Mapping[str, str],
    clock: Callable[[], datetime] | None = None,
    sleep: Callable[[float], Any] | None = None,
    include_amounts: bool = False,
    stop: asyncio.Event | None = None,
) -> None:
    """Sleep until each weekday 18:00 ET, then propose one Discord digest if the portfolio is unlocked.

    Never sends; only ``action.pending``. Skips when locked or no channel is configured.
    """
    now_fn = clock or (lambda: datetime.now(EASTERN))
    sleep_fn = sleep or asyncio.sleep
    halt = stop or asyncio.Event()
    last_key: str | None = None

    while not halt.is_set():
        now = now_fn()
        target = next_weekday_digest_at(now, hour=DIGEST_HOUR_ET, minute=DIGEST_MINUTE_ET)
        delay = max(1.0, (target - now.astimezone(EASTERN)).total_seconds())
        log.info("portfolio digest next at %s ET (sleep %.0fs)", target.isoformat(), delay)
        try:
            await asyncio.wait_for(halt.wait(), timeout=delay)
            return
        except TimeoutError:
            pass
        key = target.date().isoformat()
        if key == last_key:
            # Clock jumped backward or we woke early; wait a minute before re-arming.
            await sleep_fn(60.0)
            continue
        try:
            await propose_portfolio_digest(
                figures=figures,
                proposer=proposer,
                allowlists=allowlists,
                channel_labels=channel_labels,
                include_amounts=include_amounts,
                when=target,
            )
            last_key = key
        except Exception:
            log.exception("portfolio digest propose failed for %s", key)
            last_key = key  # don't spin-retry the same slot


async def propose_portfolio_digest(
    *,
    figures: _FiguresSource,
    proposer: ActionProposer,
    allowlists: Any,
    channel_labels: Mapping[str, str],
    include_amounts: bool = False,
    when: datetime | None = None,
) -> str | None:
    """Build the fixed digest and propose ``discord.post``. Returns action_id or None if skipped."""
    fig = figures.latest
    if fig is None:
        log.info("portfolio digest skipped: locked or unset")
        return None
    moment = when or datetime.now(EASTERN)
    content = format_portfolio_digest(fig, when=moment, include_amounts=include_amounts)
    try:
        channel_id = resolve_channel_id(None, channel_labels)
    except Exception as exc:
        log.warning("portfolio digest skipped: %s", exc)
        return None
    label = display_clean(channel_labels.get(channel_id, channel_id))
    payload: dict[str, Any] = {
        "kind": ActionKind.DISCORD_POST.value,
        "channel_id": channel_id,
        "channel_label": label,
        "content": display_clean(content),
    }
    draft = Draft(
        kind=ActionKind.DISCORD_POST.value,
        payload=payload,
        args=ArgTaint(),
        action=ProposedAction(ActionKind.DISCORD_POST.value, channel_id=channel_id),
    )
    decision = decide(
        PolicyInput(
            context=Context.UNATTENDED,
            tool_name="propose_action",
            tool_tag=ToolTag.PROPOSE,
            registered=True,
            args=ArgTaint(),
            action=draft.action,
            allowlists=allowlists,
            influence=EMPTY_PROVENANCE,
        )
    )
    if decision.verdict is not Verdict.PROPOSE:
        log.warning("portfolio digest refused by policy: %s", decision.reasons)
        return None
    # Ensure the HUD card shows unattended origin even if decide ever drops the warning.
    if ProposalWarning.UNATTENDED_ORIGIN not in decision.warnings:
        decision = Decision(
            decision.verdict,
            decision.reasons,
            decision.warnings + (ProposalWarning.UNATTENDED_ORIGIN,),
            decision.provenance,
        )
    summary = f"Weekday portfolio digest → Discord {_label(channel_id, channel_labels)}"
    try:
        action = await proposer.propose(
            draft,
            decision,
            summary,
            context=Context.UNATTENDED,
            correlation_id=f"portfolio-digest-{moment.astimezone(EASTERN).date().isoformat()}",
        )
    except ProposalFailed as exc:
        log.warning("portfolio digest not proposed: %s", exc.code)
        return None
    log.info("portfolio digest proposed %s for %s", action.action_id, moment.date().isoformat())
    return action.action_id


def _label(channel_id: str, labels: Mapping[str, str]) -> str:
    name = labels.get(channel_id, channel_id)
    return name if name.startswith("#") else f"#{name}" if name else channel_id[:8]


def seconds_until_next_digest(now: datetime | None = None) -> float:
    """Test helper: seconds from ``now`` until the next weekday 18:00 ET slot."""
    moment = now or datetime.now(EASTERN)
    return (next_weekday_digest_at(moment) - moment.astimezone(EASTERN)).total_seconds()
