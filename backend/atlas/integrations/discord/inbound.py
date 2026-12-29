"""Poll owner DMs and hand each new message to atlas-core (proposal 2026-12-29-discord-channel).

The reader bot reads. Core enforces the allowlisted user ID, DM-only, length and rate.
Guild messages are dropped here as well. Bodies are never logged.
"""

from __future__ import annotations

import asyncio
import logging
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from typing import Any, Final

from atlas.integrations.discord import api
from atlas.integrations.discord.keychain import TOKEN_ITEM, SecretStore, StoreError
from atlas.integrations.discord.reader import parse_token

log = logging.getLogger("atlas.discord")
Json = dict[str, Any]
PublishInbound = Callable[[Json], Awaitable[bool]]
POLL_EVERY_S: Final = 15.0
SEEN_CAP: Final = 500


class DiscordInbound:
    def __init__(self, store: SecretStore, publish: PublishInbound) -> None:
        self._store = store
        self._publish = publish
        self._seen: OrderedDict[str, None] = OrderedDict()
        self._primed = False

    def _remember(self, message_id: str) -> None:
        self._seen[message_id] = None
        self._seen.move_to_end(message_id)
        while len(self._seen) > SEEN_CAP:
            self._seen.popitem(last=False)

    async def poll(self) -> None:
        try:
            token = parse_token(self._store.get(TOKEN_ITEM))
        except StoreError:
            return
        if token is None:
            return
        try:
            channels = await asyncio.to_thread(api.list_dm_channels, token)
        except api.ApiError as exc:
            log.warning("discord: DM list failed: %s", type(exc).__name__)
            return
        complete = True
        for channel_id in channels:
            try:
                rows = await asyncio.to_thread(api.dm_messages, token, channel_id)
            except api.ApiError:
                complete = False
                continue
            for message, author_id, guild_id in rows:
                if message.id in self._seen:
                    continue
                if not self._primed or guild_id:
                    self._remember(message.id)
                    continue
                delivered = await self._publish(
                    {
                        "message_id": message.id,
                        "author_id": author_id,
                        "channel_id": channel_id,
                        "text": message.content,
                    }
                )
                if delivered:
                    self._remember(message.id)
        if complete:
            self._primed = True

    async def run(self) -> None:
        while True:
            try:
                await self.poll()
            except Exception as exc:
                log.error("discord: inbound poll failed: %s", type(exc).__name__)
            await asyncio.sleep(POLL_EVERY_S)
