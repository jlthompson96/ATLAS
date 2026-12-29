"""Poll owner DMs and hand each new message to atlas-core (proposal 2026-12-29-discord-channel).

The reader bot reads. Core enforces the allowlisted user ID, DM-only, length and rate.
Guild messages are dropped here as well. Bodies are never logged.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from typing import Any, Final

from atlas.integrations.discord import api
from atlas.integrations.discord.keychain import TOKEN_ITEM, SecretStore, StoreError
from atlas.integrations.discord.reader import parse_token

log = logging.getLogger("atlas.discord")
Json = dict[str, Any]
PublishInbound = Callable[[Json], Awaitable[None]]
POLL_EVERY_S: Final = 15.0


class DiscordInbound:
    def __init__(self, store: SecretStore, publish: PublishInbound) -> None:
        self._store = store
        self._publish = publish
        self._seen: set[str] = set()
        self._primed = False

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
        for channel_id in channels:
            try:
                rows = await asyncio.to_thread(api.dm_messages, token, channel_id)
            except api.ApiError:
                continue
            for message, author_id, guild_id in rows:
                if message.id in self._seen:
                    continue
                self._seen.add(message.id)
                if not self._primed or guild_id:
                    continue
                if len(self._seen) > 500:
                    self._seen = set(list(self._seen)[-200:])
                await self._publish(
                    {
                        "message_id": message.id,
                        "author_id": author_id,
                        "channel_id": channel_id,
                        "text": message.content,
                    }
                )
        self._primed = True

    async def run(self) -> None:
        while True:
            try:
                await self.poll()
            except Exception as exc:
                log.error("discord: inbound poll failed: %s", type(exc).__name__)
            await asyncio.sleep(POLL_EVERY_S)
