"""atlas-discord's loop: allowlisted channels every 30 seconds, into the Discord panel and the core index.

* Read-only. Bodies and usernames live in memory only (here and in atlas-core's index), never on disk (§2.7).
* Panels: events.v1 ``DiscordData`` (``secret``; atlas-ui redacts per device). Items: what ``atlas.core.control.check_item``
  accepts for ``kind: "discord"``, delivered only when new or changed.
* The token and allowlist are re-read from the store at every poll, so running ``setup`` again is picked up within
  30 seconds without a restart.
* Nothing a Discord user controls can stop the loop: every poll catches everything, a channel that fails (a server
  admin removed the bot's access) keeps its last rows and marks the panel stale without stopping the other
  channels (review S2), an item the core refuses is skipped (and logged by class), and an item counts as
  delivered only once the core took it.
* Channel labels come from the owner's allowlist only; Discord's channel names are never fetched (review N3).
* Logs carry counts, sizes and error classes only. Channel allowlist is mandatory (threat T2).
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import time
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from typing import Any, Final

from atlas.integrations.discord import api
from atlas.integrations.discord.api import fit
from atlas.integrations.discord.keychain import CHANNELS_ITEM, TOKEN_ITEM, SecretStore, StoreError

log = logging.getLogger("atlas.discord")
Json = dict[str, Any]
PublishPanel = Callable[[Json], Awaitable[None]]
PublishItems = Callable[[list[Json]], Awaitable[None]]
Pending = tuple[str, str, Json]  # (key, fingerprint, item)

POLL_EVERY_S: Final = 30.0  # one GET per channel per poll: <= 20 requests / 30 s, far inside Discord limits
PANEL_ITEMS: Final = 25  # events.v1 DiscordData.items maxItems
BATCH: Final = 60  # core.sock items.publish
MAX_ITEM_BODY: Final = 64 * 1024  # atlas.core.control.check_item
NEW_WINDOW_MS: Final = 24 * 3600 * 1000  # "unread" / new count: messages in the last day
MAX_CHANNELS: Final = 20  # allowlist size: bounds requests per poll and the index's Discord share (review S4)


@dataclass(frozen=True)
class AllowedChannel:
    id: str
    label: str  # configured label (e.g. "#builds"); falls back to Discord's name


def _now_ms() -> int:
    return time.time_ns() // 1_000_000


def panel_message_id(channel_id: str, message_id: str) -> str:
    """events.v1 ``Id``: opaque, no attacker-chosen text (snowflakes are digits). Untruncated, so it is unique
    (at most 43 characters, within ``Id``'s 64; review N2)."""
    return f"d-{channel_id}-{message_id}"


def parse_channels(raw: Json | None) -> list[AllowedChannel]:
    if raw is None:
        return []
    rows = raw.get("channels")
    if not isinstance(rows, list):
        return []
    out: list[AllowedChannel] = []
    seen: set[str] = set()
    for row in rows:
        if not isinstance(row, dict):
            continue
        cid, label = row.get("id"), row.get("label")
        if (
            isinstance(cid, str)
            and api.SNOWFLAKE.fullmatch(cid)
            and cid not in seen
            and isinstance(label, str)
            and 1 <= len(label) <= 80
        ):
            seen.add(cid)
            out.append(AllowedChannel(cid, label))
    return out[:MAX_CHANNELS]


def parse_token(raw: Json | None) -> str | None:
    if raw is None:
        return None
    token = raw.get("token")
    if not isinstance(token, str) or not 20 <= len(token) <= 200:
        return None
    return token


class DiscordReader:
    def __init__(
        self,
        store: SecretStore,
        publish_panel: PublishPanel,
        publish_items: PublishItems,
        *,
        clock: Callable[[], int] = _now_ms,
    ) -> None:
        self._store = store
        self._publish_panel = publish_panel
        self._publish_items = publish_items
        self._clock = clock
        self._token: str | None = None
        self._channels: list[AllowedChannel] = []
        self._revoked = False
        self._delivered: dict[str, str] = {}  # item key -> fingerprint
        self._panel: Json | None = None
        self._failed_since: int | None = None
        self._rows: dict[str, list[api.ChannelMessage]] = {}  # channel_id -> its last good messages

    def _load(self) -> None:
        try:
            token_doc, ch_doc = self._store.get(TOKEN_ITEM), self._store.get(CHANNELS_ITEM)
            new_token, new_channels = parse_token(token_doc), parse_channels(ch_doc)
        except StoreError as exc:
            log.warning("discord: credentials unreadable: %s", type(exc).__name__)
            new_token, new_channels = None, []
        if new_token != self._token or new_channels != self._channels:
            self._revoked = False
        self._token, self._channels = new_token, new_channels

    async def _call(self, fn: Callable[..., Any], *args: Any) -> Any:
        if self._token is None or self._revoked:
            raise api.AccessExpired("no usable token")
        try:
            return await asyncio.to_thread(fn, self._token, *args)
        except api.AccessExpired:
            self._revoked = True
            raise

    async def poll(self) -> None:
        now = self._clock()
        self._load()
        if self._token is None or not self._channels:
            empty = {"unread": 0, "items": []}
            self._panel = empty
            await self._publish(empty, now)
            return
        try:
            failed = 0
            for ch in self._channels:
                try:
                    self._rows[ch.id] = await self._call(api.channel_messages, ch.id)
                except api.AccessExpired:
                    raise
                except api.ApiError:
                    failed += 1  # keep this channel's last rows; the others go on (review S2)
            allowed = {ch.id for ch in self._channels}
            for cid in [c for c in self._rows if c not in allowed]:
                del self._rows[cid]  # off the allowlist: not shown any more
            found = [(ch, m) for ch in self._channels for m in self._rows.get(ch.id, [])]
            found.sort(key=lambda pair: -pair[1].at)
            items: list[Pending] = []
            keys = set()
            for ch, m in found:
                key = f"d:{ch.id}/{m.id}"
                keys.add(key)
                text = fit(m.content, MAX_ITEM_BODY)
                unread = (now - m.at) <= NEW_WINDOW_MS
                # unread is part of it, so a message that ages out of the window is delivered again as read (N4)
                fingerprint = hashlib.sha256(f"{m.author}\0{text}\0{unread}".encode()).hexdigest()
                if self._delivered.get(key) == fingerprint:
                    continue
                item = {
                    "kind": "discord",
                    "id": f"{ch.id}/{m.id}",
                    "observed_at": m.at,
                    "unread": unread,
                    "sender": m.author or None,
                    "subject": ch.label,
                    "media_type": "text/plain",
                    "body": text,
                }
                items.append((key, fingerprint, item))
            for key in [k for k in self._delivered if k.startswith("d:") and k not in keys]:
                del self._delivered[key]
            await self._deliver(items)
            if failed:
                self._failed_since = self._failed_since if self._failed_since is not None else now
                log.warning("discord: %d of %d channels failed this poll", failed, len(self._channels))
            else:
                self._failed_since = None
            panel_rows = found[:PANEL_ITEMS]
            unread_count = sum(1 for _, m in found if (now - m.at) <= NEW_WINDOW_MS)
            self._panel = {
                "unread": unread_count,
                "items": [
                    {
                        "id": panel_message_id(ch.id, m.id),
                        "channel": ch.label,
                        "author_display": m.author or "(unknown)",
                        "at": m.at,
                        **({"excerpt": fit(m.content, api.MAX_TEXT)} if m.content else {}),
                    }
                    for ch, m in panel_rows
                ],
            }
            (log.info if items else log.debug)(  # a line only when something new arrived (every 30 s otherwise)
                "discord: %d channels, %d messages, %d to the index",
                len(self._channels),
                len(found),
                len(items),
            )
            await self._publish(self._panel, now)
        except api.AccessExpired:
            # The token was reset (theft runbook) or is wrong: stop showing what it read (review N5).
            self._rows.clear()
            self._panel = {"unread": 0, "items": []}
            self._failed_since = self._failed_since if self._failed_since is not None else now
            log.warning("discord: the bot token was rejected; run setup again")
            await self._publish(self._panel, now)
        except Exception as exc:  # anything else (a hostile message): the class only, the loop goes on
            self._failed_since = self._failed_since if self._failed_since is not None else now
            log.error("discord: poll failed: %s", type(exc).__name__)
            await self._publish(self._panel or {"unread": 0, "items": []}, now)

    async def _deliver(self, items: list[Pending]) -> None:
        for i in range(0, len(items), BATCH):
            batch = items[i : i + BATCH]
            try:
                await self._publish_items([it for _, _, it in batch])
                done = batch
            except Exception:
                done = []
                for one in batch:
                    try:
                        await self._publish_items([one[2]])
                        done.append(one)
                    except Exception as exc:
                        log.warning("discord: an item was refused: %s", type(exc).__name__)
            for key, fingerprint, _ in done:
                self._delivered[key] = fingerprint

    async def _publish(self, data: Json, now: int) -> None:
        payload: Json = {
            "panel_id": "discord",
            "sensitivity": "secret",
            "redacted": False,
            "updated_at": now,
            "data": data,
        }
        if self._failed_since is not None:
            payload["stale_since"] = self._failed_since
        try:
            await self._publish_panel(payload)
        except Exception as exc:
            log.error("discord: panel not published: %s", type(exc).__name__)

    async def run(self) -> None:
        while True:
            try:
                await self.poll()
            except Exception as exc:
                log.error("discord: poll failed: %s", type(exc).__name__)
            await asyncio.sleep(POLL_EVERY_S)


def channels_payload(channels: Sequence[AllowedChannel]) -> Json:
    return {"channels": [{"id": c.id, "label": c.label} for c in channels]}
