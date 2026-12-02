"""Phase 6: DiscordPoster for approved discord.post (poster bot only)."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from atlas.executor.senders import DiscordPoster, SendOutcome
from atlas.integrations.discord import api
from atlas.integrations.discord.keychain import POSTER_ITEM, MemoryStore
from atlas.integrations.discord.notify import parse_poster

CHANNEL = "110000000000000055"
OTHER = "110000000000000066"
FAKE_POSTER = "fake-discord-poster-token-00000000000"
PAYLOAD = {
    "kind": "discord.post",
    "channel_id": CHANNEL,
    "channel_label": "#approvals",
    "content": "Firmware flashed; build looks green.",
}


def run(coro: Any) -> Any:
    return asyncio.run(coro)


def _store() -> MemoryStore:
    store = MemoryStore()
    store.put(
        POSTER_ITEM,
        {"token": FAKE_POSTER, "notify_channel_id": CHANNEL, "notify_label": "#approvals"},
    )
    return store


def test_parse_poster_feeds_discord_poster_allowlist() -> None:
    cfg = parse_poster(_store().get(POSTER_ITEM))
    assert cfg is not None
    assert cfg[1] == CHANNEL and cfg[2] == "#approvals"


def test_discord_poster_posts_and_refuses_wrong_channel(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, str]] = []

    def fake_create(token: str, channel_id: str, content: str) -> str:
        calls.append((channel_id, content))
        assert token == FAKE_POSTER
        assert "Firmware" in content
        return "330000000000000099"

    monkeypatch.setattr(api, "create_message", fake_create)
    sender = DiscordPoster(_store())
    out = run(sender.send(PAYLOAD))
    assert out == SendOutcome(True, None, "330000000000000099")
    assert sender.sent_ids == ["330000000000000099"]
    assert calls == [(CHANNEL, PAYLOAD["content"])]

    bad = {**PAYLOAD, "channel_id": OTHER}
    assert run(sender.send(bad)).code == "CHANNEL_NOT_ALLOWLISTED"
    assert len(calls) == 1


def test_discord_poster_missing_grant_and_api_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    sender = DiscordPoster(MemoryStore())
    assert run(sender.send(PAYLOAD)).code == "GRANT_MISSING"

    def boom(*_a: Any, **_k: Any) -> str:
        raise api.AccessExpired("nope")

    monkeypatch.setattr(api, "create_message", boom)
    assert run(DiscordPoster(_store()).send(PAYLOAD)).code == "GRANT_EXPIRED"

    monkeypatch.setattr(api, "create_message", lambda *_a, **_k: (_ for _ in ()).throw(api.Forbidden("no")))
    assert run(DiscordPoster(_store()).send(PAYLOAD)).code == "SEND_FORBIDDEN"

    assert run(DiscordPoster(_store()).send({**PAYLOAD, "content": "   "})).code == "INVALID_PAYLOAD"
