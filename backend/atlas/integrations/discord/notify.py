"""Post a short Discord notice when an action needs HUD approval (Mac Phase 6).

Uses the **poster** bot only (``atlas.discord.poster``), never the reader token. The message carries
kind + approval-card summary only — never ``payload_canonical``, recipients, or bodies.
"""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Mapping
from typing import Any

from atlas.integrations.discord import api
from atlas.integrations.discord.keychain import POSTER_ITEM, SecretStore, StoreError

log = logging.getLogger("atlas.discord.notify")

_CTRL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def parse_poster(raw: Mapping[str, Any] | None) -> tuple[str, str, str] | None:
    """``(token, channel_id, label)`` or None if unset/unreadable."""
    if not isinstance(raw, dict):
        return None
    token, cid, label = raw.get("token"), raw.get("notify_channel_id"), raw.get("notify_label")
    if not isinstance(token, str) or not 20 <= len(token) <= 200 or any(c.isspace() for c in token):
        return None
    if not isinstance(cid, str) or not api.SNOWFLAKE.fullmatch(cid):
        return None
    if not isinstance(label, str) or not 1 <= len(label) <= 80:
        label = f"#{cid[-4:]}"
    if not label.startswith("#"):
        label = "#" + label
    return token, cid, label


def format_pending_notice(payload: Mapping[str, Any]) -> str:
    """Human text for Discord. No secrets; summary is the planner's approval-card line only."""
    if payload.get("redacted") is True:
        return "ATLAS: an action needs approval in the HUD (details redacted on this device)."
    kind = str(payload.get("kind") or "action")[:40]
    summary = _CTRL.sub("", str(payload.get("summary") or "")).strip()
    summary = " ".join(summary.split())[:160]
    lines = [
        "**ATLAS — approval needed**",
        f"Kind: `{kind}`",
    ]
    if summary:
        lines.append(summary)
    lines.append("Approve or deny in the HUD (step-up PIN).")
    return "\n".join(lines)


class PendingApprovalNotifier:
    """``EventHub`` subscriber: on ``action.pending``, post once per ``action_id`` to the notify channel."""

    def __init__(self, store: SecretStore) -> None:
        self._store = store
        self._posted: set[str] = set()
        self._lock = asyncio.Lock()
        self._inflight: set[asyncio.Task[None]] = set()

    def subscriber(self) -> Any:
        def deliver(type_: str, payload: Mapping[str, Any]) -> None:
            if type_ != "action.pending":
                return
            try:
                loop = asyncio.get_running_loop()
            except RuntimeError:
                return
            task = loop.create_task(self._notify(dict(payload)))
            self._inflight.add(task)
            task.add_done_callback(self._inflight.discard)

        return deliver

    async def _notify(self, payload: dict[str, Any]) -> None:
        aid = payload.get("action_id")
        if not isinstance(aid, str) or not aid:
            return
        async with self._lock:
            if aid in self._posted:
                return
            self._posted.add(aid)
            if len(self._posted) > 500:
                self._posted = set(list(self._posted)[-200:])
        try:
            cfg = parse_poster(self._store.get(POSTER_ITEM))
        except StoreError:
            log.warning("discord notify: poster credentials unreadable")
            return
        if cfg is None:
            return
        token, channel_id, _label = cfg
        text = format_pending_notice(payload)
        try:
            await asyncio.to_thread(api.create_message, token, channel_id, text)
            log.info("discord notify: posted pending approval notice")
        except api.AccessExpired:
            log.warning("discord notify: poster token rejected; run setup-poster again")
        except api.ApiError as exc:
            log.warning("discord notify: post failed (%s)", type(exc).__name__)
