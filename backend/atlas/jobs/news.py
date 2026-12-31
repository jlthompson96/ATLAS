"""A stock news job: read headlines, fill a fixed template, propose one Discord post (proposal 2026-12-31).

No model, no wake, no portfolio read. Headlines are untrusted text: they go into the approval card's payload and
nowhere else. They never reach the planner, memory, history, the job's stored result or a log.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Final, Protocol

from atlas.audit.client import AuditError
from atlas.core.pending import ActionProposer, Draft, DraftError, ProposalFailed, resolve_channel_id
from atlas.core.taint import Provenance, Source, SourceKind
from atlas.jobs.store import Job
from atlas.mcp.news_tool import MAX_ITEMS, clean_title, link_host
from atlas.policy.engine import Allowlists, ArgTaint, PolicyInput, ProposedAction, Verdict, decide
from atlas.policy.payloads import MAX_DISCORD_CONTENT, display_clean
from atlas.policy.types import ActionKind, Context, ToolTag
from atlas.tickers import valid_ticker

log = logging.getLogger("atlas.jobs.news")

HOUR_MS: Final = 60 * 60 * 1000
CARD_TTL_MS: Final = 4 * HOUR_MS  # other cards last one hour
PER_TICKER: Final = 3
MAX_FUTURE_MS: Final = HOUR_MS  # a slightly fast clock at the publisher; anything later is not a date to trust
ATTRIBUTION: Final = "Headlines from Yahoo Finance."
NONE_RECENT: Final = "No recent headlines"
UNREADABLE: Final = "Couldn't read the feed"
SHARED: Final = "Same headlines as another ticker here"
TOO_LONG: Final = "The headlines are too long to fit"
_MARKDOWN: Final = re.compile(r"([\\*_~`|<>\[\]])")
_LINE_MARK: Final = re.compile(r"^([#+-])")
_NUMBERED: Final = re.compile(r"^(\d+)([.)])")
_LINKS_ITSELF: Final = re.compile(r"://|discord\.gg|discord(?:app)?\.com/invite", re.IGNORECASE)


class NewsLink(Protocol):
    async def call(self, op: str, **fields: Any) -> dict[str, Any]: ...


@dataclass(frozen=True, slots=True)
class Headline:
    title: str
    link: str
    source: str
    published_ms: int


@dataclass(frozen=True, slots=True)
class NewsOutcome:
    ok: bool
    text: str  # ATLAS's own words and the job's tickers, never a headline


def window_ms(job: Job, now: datetime) -> int:
    """The last 24 hours. A weekday job on a Monday goes back to Friday's run."""
    days = 3 if job.recurrence == "weekdays" and now.weekday() == 0 else 1
    return days * 24 * HOUR_MS


def pick(reply: Mapping[str, Any], ticker: str, *, now_ms: int, since_ms: int) -> list[Headline] | None:
    """Recent headlines, the ones naming the ticker first. None if the feed could not be read."""
    result = reply.get("result")
    if reply.get("ok") is not True or not isinstance(result, dict) or result.get("ticker") != ticker:
        return None
    raw = result.get("items")
    if not isinstance(raw, list):
        return None
    found: list[Headline] = []
    for item in raw[:MAX_ITEMS]:
        if not isinstance(item, dict):
            continue
        title, link, stamp = clean_title(item.get("title")), item.get("link"), item.get("published_at")
        host = link_host(link)
        if title is None or host is None or not isinstance(link, str) or _LINKS_ITSELF.search(title):
            continue
        if not isinstance(stamp, int) or isinstance(stamp, bool) or not since_ms <= stamp <= now_ms + MAX_FUTURE_MS:
            continue
        found.append(Headline(title, link, host, stamp))
    named = re.compile(rf"(?<![A-Za-z0-9]){re.escape(ticker)}(?![A-Za-z0-9])")
    found.sort(key=lambda h: (named.search(h.title) is None, -h.published_ms))
    return found


def inert(title: str) -> str:
    """Escape Markdown so the title reads exactly as written. Mentions are off for every post (``allowed_mentions``)."""
    text = _MARKDOWN.sub(r"\\\1", title)
    return _NUMBERED.sub(r"\1\\\2", _LINE_MARK.sub(r"\\\1", text))


def _age(published_ms: int, now_ms: int) -> str:
    minutes = max(0, now_ms - published_ms) // 60_000
    if minutes < 60:
        return f"{minutes} min ago"
    hours = minutes // 60
    return f"{hours} h ago" if hours < 48 else f"{hours // 24} days ago"


def format_post(found: Mapping[str, Sequence[Headline] | None], *, now: datetime) -> str:
    """The fixed template. One headline for every ticker comes before a second for any, and all within Discord's limit."""
    now_ms = int(now.timestamp() * 1000)
    lines: dict[str, list[str]] = {ticker: [] for ticker in found}
    used: set[str] = set()

    def render() -> str:
        parts = [f"**Stock news: {now:%A %Y-%m-%d}**"]
        for ticker, items in found.items():
            if items is None:
                empty = UNREADABLE
            elif not items:
                empty = NONE_RECENT
            else:
                empty = SHARED if all(item.link in used for item in items) else TOO_LONG
            parts += ["", f"**{ticker}**", *(lines[ticker] or [f"- {empty}"])]
        return "\n".join([*parts, "", ATTRIBUTION])

    for _ in range(PER_TICKER):
        for ticker, items in found.items():
            for item in items or ():
                if item.link in used:
                    continue
                line = f"- {inert(item.title)} ({item.source}, {_age(item.published_ms, now_ms)}) <{item.link}>"
                lines[ticker].append(line)
                if len(render()) <= MAX_DISCORD_CONTENT:
                    used.add(item.link)
                    break
                lines[ticker].pop()
    return render()


class NewsPoster:
    """Runs one news job. ``still_wanted`` is asked again after the feeds, because the owner may have paused the job."""

    def __init__(
        self,
        link: NewsLink,
        proposer: ActionProposer,
        *,
        allowlists: Callable[[], Allowlists],
        channel_labels: Mapping[str, str],
    ) -> None:
        self._link = link
        self._proposer = proposer
        self._allowlists = allowlists
        self._labels = channel_labels

    def has_channel(self) -> bool:
        return len(self._labels) == 1

    async def run(self, job: Job, *, now: datetime, still_wanted: Callable[[], bool]) -> NewsOutcome | None:
        """None if the job was changed meanwhile and nothing was proposed."""
        names = ", ".join(job.tickers)
        if not job.tickers or not all(valid_ticker(t) for t in job.tickers):
            return NewsOutcome(False, "The job has no valid tickers.")
        now_ms = int(now.timestamp() * 1000)
        since = now_ms - window_ms(job, now)
        found: dict[str, list[Headline] | None] = {}
        for ticker in job.tickers:
            reply = await self._link.call("call_tool", name="news.headlines", args={"ticker": ticker})
            found[ticker] = pick(reply, ticker, now_ms=now_ms, since_ms=since)
        if not still_wanted():
            return None
        if all(items is None for items in found.values()):
            return NewsOutcome(False, f"Couldn't read the news feed for {names}.")
        if not any(found.values()):
            return NewsOutcome(True, f"No recent headlines for {names}. Nothing to post.")
        code = await self._propose(job, format_post(found, now=now), [t for t in found if found[t]], now_ms)
        if code is not None:
            log.warning("news job not proposed: %s", code)
            return NewsOutcome(False, "Couldn't prepare the news post.")
        until = datetime.fromtimestamp((now_ms + CARD_TTL_MS) / 1000, tz=now.tzinfo)
        return NewsOutcome(True, f"The news post for {names} needs your approval by {until:%H:%M}.")

    async def _propose(self, job: Job, content: str, tickers: Sequence[str], now_ms: int) -> str | None:
        """One ``discord.post`` card marked as untrusted and unattended. Returns a code if there is no card."""
        kind = ActionKind.DISCORD_POST.value
        try:
            channel_id = resolve_channel_id(None, self._labels)
        except DraftError as exc:
            return exc.code
        label = display_clean(self._labels[channel_id])
        args = ArgTaint(
            has_refs=True,
            provenance=Provenance.of(
                *(Source(SourceKind.WEB, f"web:news/{t.replace('.', '-')}", now_ms) for t in tickers)
            ),
        )
        action = ProposedAction(kind, channel_id=channel_id)
        payload = {
            "kind": kind,
            "channel_id": channel_id,
            "channel_label": label,
            "content": display_clean(content),
        }
        decision = decide(
            PolicyInput(
                context=Context.UNATTENDED,
                tool_name="propose_action",
                tool_tag=ToolTag.PROPOSE,
                registered=True,
                args=args,
                action=action,
                allowlists=self._allowlists(),
            )
        )
        if decision.verdict is not Verdict.PROPOSE:
            return decision.reasons[0]
        try:
            await self._proposer.propose(
                Draft(kind, payload, args, action),
                decision,
                f"Stock news for {', '.join(job.tickers)} to Discord {label}",
                context=Context.UNATTENDED,
                correlation_id=f"news-job-{job.job_id}-{now_ms}",
                ttl_ms=CARD_TTL_MS,
            )
        except ProposalFailed as exc:
            return exc.code
        except AuditError:
            return "AUDIT_FAILED"
        return None
