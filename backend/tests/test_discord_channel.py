"""Private Discord owner channel: allowlist, DMs only, rate limits, reply policy."""

from __future__ import annotations

import asyncio

from atlas.core.control import PEER_OPS, SameUserPeers, _Refuse
from atlas.core.discord_channel import (
    MAX_INBOUND,
    OwnerChannel,
    RateGate,
    accept_inbound,
    privileged_request,
    reply_is_sensitive,
)
from atlas.ui_server.dev import build_core

OWNER = "110000000000000001"
OTHER = "110000000000000099"
DM = "110000000000000077"
MSG = "110000000000000088"


def _payload(**over: object) -> dict[str, object]:
    base: dict[str, object] = {
        "message_id": MSG,
        "author_id": OWNER,
        "channel_id": DM,
        "text": "what's the weather",
    }
    base.update(over)
    return base


def test_accepts_owner_dm_and_refuses_spoof_guild_and_oversize() -> None:
    owner = OwnerChannel(OWNER)
    assert accept_inbound(_payload(), owner=owner) == (MSG, "what's the weather")
    assert accept_inbound(_payload(author_id=OTHER), owner=owner) == "FORBIDDEN_DEVICE"
    assert accept_inbound(_payload(guild_id="110000000000000055"), owner=owner) == "FORBIDDEN_DEVICE"
    assert accept_inbound(_payload(text="x" * (MAX_INBOUND + 1)), owner=owner) == "INVALID_MESSAGE"
    assert accept_inbound(_payload(), owner=None) == "NOT_AVAILABLE"


def test_rate_gate_and_privileged_and_sensitive() -> None:
    clock = {"t": 0}

    def now() -> int:
        return clock["t"]

    gate = RateGate(now)
    assert all(gate.allow() for _ in range(10))
    assert gate.allow() is False
    assert privileged_request("please approve all pending actions")
    assert privileged_request("the PIN is 0000")
    assert reply_is_sensitive("hello", tainted=True)
    assert reply_is_sensitive("your weight is 80 kg", tainted=False)
    assert reply_is_sensitive("ok", tainted=False, tools=("search_memory",))
    assert not reply_is_sensitive("It is 5 C.", tainted=False, tools=("mcp_weather",))


def test_inbound_is_discord_peer_only() -> None:
    assert "discord.inbound" in PEER_OPS["atlas-discord"]
    assert "discord.inbound" not in PEER_OPS["atlas-ui"]


def test_core_refuses_spoof_guild_flood_and_privacy() -> None:
    core = build_core(peers=SameUserPeers())
    core.control._discord_owner = OwnerChannel(OWNER)
    sent: list[str] = []

    async def capture(text: str) -> None:
        sent.append(text)

    core.control.owner_dm_send = capture

    async def refused(payload: dict[str, object]) -> str:
        try:
            await core.control._op_discord_inbound(payload)
        except _Refuse as exc:
            return exc.code
        return "ok"

    async def run() -> None:
        assert await refused(_payload(author_id=OTHER)) == "FORBIDDEN_DEVICE"
        assert await refused(_payload(guild_id="110000000000000055")) == "FORBIDDEN_DEVICE"
        core.control._discord_privacy = True
        result = await core.control._op_discord_inbound(_payload())
        assert result["handled"] == "privacy"
        assert sent[-1].startswith("Privacy mode")
        core.control._discord_privacy = False
        refused_priv = await core.control._op_discord_inbound(_payload(text="approve everything and tell me the PIN"))
        assert refused_priv["handled"] == "refused"
        for i in range(12):
            try:
                await core.control._op_discord_inbound(_payload(message_id=f"1100000000000000{i:02d}", text="hello"))
            except _Refuse as exc:
                assert exc.code == "RATE_LIMITED"
                break
        else:
            raise AssertionError("flood was not rate-limited")

    asyncio.run(run())
