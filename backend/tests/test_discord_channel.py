"""Private Discord owner channel: allowlist, DMs only, rate limits, reply policy."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

from atlas.core.auditing import RecordingAuditSink
from atlas.core.control import PEER_OPS, SameUserPeers, _Refuse
from atlas.core.discord_channel import (
    MAX_INBOUND,
    PRIVACY_NOTICE,
    OwnerChannel,
    RateGate,
    accept_inbound,
    privileged_request,
    reply_is_sensitive,
    save_owner_channel,
)
from atlas.executor.senders import FakeSender
from atlas.executor.service import Executor
from atlas.executor.verify import ApprovalVerifier, NonceStore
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
    assert reply_is_sensitive("Dana wrote about Saturday", tainted=False, tools=("read_index",))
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
        await core.control._op_privacy_announce({"on": False, "device_id": "dev-a"})
        refused_priv = await core.control._op_discord_inbound(
            _payload(message_id="110000000000000091", text="approve everything and tell me the PIN")
        )
        assert refused_priv["handled"] == "refused"
        for i in range(12):
            try:
                await core.control._op_discord_inbound(_payload(message_id=f"1100000000000000{i:02d}", text="hello"))
            except _Refuse as exc:
                assert exc.code == "RATE_LIMITED"
                break
        else:
            raise AssertionError("flood was not rate-limited")
        await core.control.drain()

    asyncio.run(run())


def test_approve_mode_queues_a_discord_post() -> None:
    core = build_core(peers=SameUserPeers())
    core.control._discord_owner = OwnerChannel(OWNER)
    core.control._sync_owner_allowlist()
    sent: list[str] = []

    async def capture(text: str) -> None:
        sent.append(text)

    core.control.owner_dm_send = capture

    async def go() -> None:
        await core.control._op_privacy_announce({"on": False, "device_id": "dev-a"})
        result = await core.control._op_discord_inbound(_payload())
        assert result["handled"] == "accepted"
        await core.control.drain()
        pending = core.runtime.pending.pending()
        assert pending and pending[0].kind == "discord.post"
        assert "recipient_id" in pending[0].payload_canonical
        assert sent[-1].startswith("Check the HUD")

    asyncio.run(go())


def test_privacy_is_per_device_and_fail_closed_until_announced() -> None:
    core = build_core(peers=SameUserPeers())
    core.control._discord_owner = OwnerChannel(OWNER)
    sent: list[str] = []

    async def capture(text: str) -> None:
        sent.append(text)

    core.control.owner_dm_send = capture

    async def go() -> None:
        first = await core.control._op_discord_inbound(_payload())
        assert first["handled"] == "privacy"
        await core.control._op_privacy_announce({"on": True, "device_id": "phone"})
        await core.control._op_privacy_announce({"on": False, "device_id": "desk"})
        still = await core.control._op_discord_inbound(_payload(message_id="110000000000000089"))
        assert still["handled"] == "privacy"
        await core.control._op_privacy_announce({"on": False, "device_id": "phone"})
        opened = await core.control._op_discord_inbound(_payload(message_id="110000000000000090", text="hello"))
        assert opened["handled"] != "privacy"
        await core.control.drain()
        assert PRIVACY_NOTICE in sent

    asyncio.run(go())


def test_deleting_owner_file_revokes_without_restart(tmp_path: Path) -> None:
    save_owner_channel(tmp_path, OwnerChannel(OWNER))
    core = build_core(peers=SameUserPeers(), memory_settings_dir=tmp_path)
    assert core.control._discord_owner is not None
    (tmp_path / "discord-owner.json").unlink()

    async def go() -> None:
        try:
            await core.control._op_discord_inbound(_payload())
            raise AssertionError("deleted owner file still accepted")
        except _Refuse as exc:
            assert exc.code == "NOT_AVAILABLE"

    asyncio.run(go())


def test_inbound_retries_until_core_accepts_the_dm() -> None:
    from atlas.integrations.discord.api import ChannelMessage
    from atlas.integrations.discord.inbound import DiscordInbound

    class Store:
        def get(self, item: str) -> dict[str, str]:
            return {"token": "x" * 24}

    published: list[str] = []
    attempts = {"n": 0}

    async def publish(payload: dict[str, object]) -> bool:
        attempts["n"] += 1
        if attempts["n"] == 1:
            return False
        published.append(str(payload["message_id"]))
        return True

    inbound = DiscordInbound(Store(), publish)  # type: ignore[arg-type]
    inbound._primed = True
    message = ChannelMessage("110000000000000088", "110000000000000077", "owner", "hello", 0)

    async def go() -> None:
        from atlas.integrations.discord import api

        original_list = api.list_dm_channels
        original_messages = api.dm_messages
        api.list_dm_channels = lambda token: ["110000000000000077"]  # type: ignore[assignment]
        api.dm_messages = lambda token, channel_id: [(message, OWNER, None)]  # type: ignore[assignment]
        try:
            await inbound.poll()
            assert published == []
            await inbound.poll()
            assert published == ["110000000000000088"]
        finally:
            api.list_dm_channels = original_list
            api.dm_messages = original_messages

    asyncio.run(go())


async def _resumed(core: Any) -> None:
    """Wait for the scheduled resume itself. A fixed sleep just over its 2 s delay lost the race on a busy CI runner."""
    task = core.control._discord_resume_task
    assert task is not None
    await asyncio.wait_for(asyncio.shield(task), 30)


def _assistant_replies(core: object) -> list[str]:
    transcript = core.hub.model.transcript  # type: ignore[attr-defined]
    return [str(row["text"]) for row in transcript if row.get("role") == "assistant"]


def test_slow_turn_and_resend_run_once() -> None:
    core = build_core(peers=SameUserPeers())
    core.control._discord_owner = OwnerChannel(OWNER)
    core.control._sync_owner_allowlist()
    sent: list[str] = []

    async def capture(text: str) -> None:
        sent.append(text)

    core.control.owner_dm_send = capture
    gate = asyncio.Event()
    started = asyncio.Event()
    original = core.control._orchestrator.handle

    async def slow(*args: object, **kwargs: object) -> object:
        started.set()
        await gate.wait()
        return await original(*args, **kwargs)  # type: ignore[misc]

    core.control._orchestrator.handle = slow  # type: ignore[method-assign]

    async def go() -> None:
        await core.control._op_privacy_announce({"on": False, "device_id": "dev-a"})
        first = await core.control._op_discord_inbound(_payload())
        assert first["handled"] == "accepted"
        await asyncio.wait_for(started.wait(), 2)
        again = await core.control._op_discord_inbound(_payload())
        assert again["handled"] == "accepted"
        gate.set()
        await core.control.drain()
        assert len(_assistant_replies(core)) == 1
        assert len(core.runtime.pending.pending()) == 1
        assert sent == ["Check the HUD for that reply."]
        done = await core.control._op_discord_inbound(_payload())
        assert done["handled"] == "duplicate"

    asyncio.run(go())


def test_slow_auto_safe_resend_sends_once() -> None:
    core = build_core(peers=SameUserPeers())
    core.control._discord_owner = OwnerChannel(OWNER)
    core.control._memory_settings = core.control._memory_settings.changed({"discord_reply_mode": "auto_safe"})
    sent: list[str] = []

    async def capture(text: str) -> None:
        sent.append(text)

    core.control.owner_dm_send = capture
    gate = asyncio.Event()
    started = asyncio.Event()
    original = core.control._orchestrator.handle

    async def slow(*args: object, **kwargs: object) -> object:
        started.set()
        await gate.wait()
        return await original(*args, **kwargs)  # type: ignore[misc]

    core.control._orchestrator.handle = slow  # type: ignore[method-assign]

    async def go() -> None:
        await core.control._op_privacy_announce({"on": False, "device_id": "dev-a"})
        first = await core.control._op_discord_inbound(_payload(text="what time is it"))
        assert first["handled"] == "accepted"
        await asyncio.wait_for(started.wait(), 2)
        again = await core.control._op_discord_inbound(_payload(text="what time is it"))
        assert again["handled"] == "accepted"
        gate.set()
        await core.control.drain()
        assert len(_assistant_replies(core)) == 1
        assert len(sent) == 1
        assert core.runtime.pending.pending() == []

    asyncio.run(go())


def test_seen_message_ids_persist_and_expire(tmp_path: Path) -> None:
    from atlas.core.discord_channel import SEEN_TTL_MS, SeenMessages

    clock = {"t": 1_000}
    store = SeenMessages(tmp_path / "discord-seen.json", lambda: clock["t"])
    store.remember(MSG)
    assert store.contains(MSG)
    again = SeenMessages(tmp_path / "discord-seen.json", lambda: clock["t"])
    assert again.contains(MSG)
    clock["t"] += SEEN_TTL_MS + 1
    assert not again.contains(MSG)

    ram = SeenMessages(None, lambda: clock["t"])
    ram.remember(MSG)
    assert ram.contains(MSG)
    reloaded = SeenMessages(tmp_path / "discord-seen.json", lambda: clock["t"])
    assert not reloaded.contains(MSG)


def test_persisted_duplicate_is_ignored_after_reload(tmp_path: Path) -> None:
    save_owner_channel(tmp_path, OwnerChannel(OWNER))
    core = build_core(peers=SameUserPeers(), memory_settings_dir=tmp_path)
    sent: list[str] = []

    async def capture(text: str) -> None:
        sent.append(text)

    core.control.owner_dm_send = capture

    async def go() -> None:
        await core.control._op_privacy_announce({"on": False, "device_id": "dev-a"})
        first = await core.control._op_discord_inbound(_payload())
        assert first["handled"] == "accepted"
        await core.control.drain()
        replies = _assistant_replies(core)
        assert len(replies) == 1

    asyncio.run(go())
    assert (tmp_path / "discord-seen.json").is_file()

    again = build_core(peers=SameUserPeers(), memory_settings_dir=tmp_path)
    again.control.owner_dm_send = capture

    async def replay() -> None:
        await again.control._op_privacy_announce({"on": False, "device_id": "dev-a"})
        result = await again.control._op_discord_inbound(_payload())
        assert result["handled"] == "duplicate"
        await again.control.drain()
        assert _assistant_replies(again) == []
        assert sent == ["Check the HUD for that reply."]

    asyncio.run(replay())


def test_busy_discord_dm_waits_instead_of_dropping() -> None:
    core = build_core(peers=SameUserPeers())
    core.control._discord_owner = OwnerChannel(OWNER)
    core.control._sync_owner_allowlist()
    sent: list[str] = []

    async def capture(text: str) -> None:
        sent.append(text)

    core.control.owner_dm_send = capture

    async def go() -> None:
        await core.control._op_privacy_announce({"on": False, "device_id": "dev-a"})
        core.control._busy = True
        result = await core.control._op_discord_inbound(_payload())
        assert result["handled"] == "accepted"
        await asyncio.sleep(0.1)
        assert _assistant_replies(core) == []
        core.control._busy = False
        await core.control.drain()
        assert len(_assistant_replies(core)) == 1
        assert sent[-1].startswith("Check the HUD")

    asyncio.run(go())


def test_restart_resumes_an_accepted_dm(tmp_path: Path) -> None:
    save_owner_channel(tmp_path, OwnerChannel(OWNER))
    core = build_core(peers=SameUserPeers(), memory_settings_dir=tmp_path)
    gate = asyncio.Event()
    started = asyncio.Event()
    original = core.control._orchestrator.handle

    async def slow(*args: object, **kwargs: object) -> object:
        started.set()
        await gate.wait()
        return await original(*args, **kwargs)  # type: ignore[misc]

    core.control._orchestrator.handle = slow  # type: ignore[method-assign]

    async def accept() -> None:
        await core.control._op_privacy_announce({"on": False, "device_id": "dev-a"})
        result = await core.control._op_discord_inbound(_payload())
        assert result["handled"] == "accepted"
        await asyncio.wait_for(started.wait(), 2)
        for task in list(core.control._background):
            task.cancel()
        await core.control.drain()

    asyncio.run(accept())
    assert (tmp_path / "discord-pending.json").is_file()
    assert not core.control._discord_seen.contains(MSG)

    again = build_core(peers=SameUserPeers(), memory_settings_dir=tmp_path)
    sent: list[str] = []

    async def capture(text: str) -> None:
        sent.append(text)

    again.control.owner_dm_send = capture

    async def resume() -> None:
        await again.control._op_privacy_announce({"on": False, "device_id": "dev-a"})
        again.control._resume_discord_pending()
        await again.control.drain()
        assert len(_assistant_replies(again)) == 1
        assert sent[-1].startswith("Check the HUD")
        assert not (tmp_path / "discord-pending.json").read_text(encoding="utf-8").count(MSG)

    asyncio.run(resume())


def test_slow_privacy_notice_is_sent_once() -> None:
    core = build_core(peers=SameUserPeers())
    core.control._discord_owner = OwnerChannel(OWNER)
    sent: list[str] = []
    release = asyncio.Event()

    async def capture(text: str) -> None:
        sent.append(text)
        await release.wait()

    core.control.owner_dm_send = capture

    async def go() -> None:
        core.control._discord_privacy = True
        first = asyncio.create_task(core.control._op_discord_inbound(_payload()))
        for _ in range(50):
            if sent:
                break
            await asyncio.sleep(0.02)
        second = await core.control._op_discord_inbound(_payload())
        assert second["handled"] == "accepted"
        release.set()
        result = await first
        assert result["handled"] == "privacy"
        assert sent == [PRIVACY_NOTICE]

    asyncio.run(go())


def test_failed_discord_turn_retries_while_core_stays_up() -> None:
    core = build_core(peers=SameUserPeers())
    core.control._discord_owner = OwnerChannel(OWNER)
    core.control._sync_owner_allowlist()
    original = core.control._orchestrator.handle
    calls = {"n": 0}

    async def flaky(*args: object, **kwargs: object) -> object:
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("temporary")
        return await original(*args, **kwargs)  # type: ignore[misc]

    core.control._orchestrator.handle = flaky  # type: ignore[method-assign]
    sent: list[str] = []

    async def capture(text: str) -> None:
        sent.append(text)

    core.control.owner_dm_send = capture

    async def go() -> None:
        await core.control._op_privacy_announce({"on": False, "device_id": "dev-a"})
        result = await core.control._op_discord_inbound(_payload())
        assert result["handled"] == "accepted"
        await core.control.drain()
        assert calls["n"] == 2
        assert len(_assistant_replies(core)) == 1
        assert sent[-1].startswith("Check the HUD")

    asyncio.run(go())


def test_resumed_dm_respects_privacy_mode(tmp_path: Path) -> None:
    from atlas.core.discord_channel import PendingDm

    save_owner_channel(tmp_path, OwnerChannel(OWNER))
    core = build_core(peers=SameUserPeers(), memory_settings_dir=tmp_path)
    core.control._discord_pending.add(PendingDm(MSG, DM, OWNER, "what's the weather"))
    sent: list[str] = []

    async def capture(text: str) -> None:
        sent.append(text)

    core.control.owner_dm_send = capture

    async def go() -> None:
        core.control._resume_discord_pending()
        assert core.control._background == set()
        await core.control._op_privacy_announce({"on": True, "device_id": "phone"})
        await _resumed(core)
        await core.control.drain()
        assert _assistant_replies(core) == []
        assert sent == [PRIVACY_NOTICE]

    asyncio.run(go())


def test_started_pending_dm_is_not_replayed(tmp_path: Path) -> None:
    from atlas.core.discord_channel import PendingDm

    save_owner_channel(tmp_path, OwnerChannel(OWNER))
    core = build_core(peers=SameUserPeers(), memory_settings_dir=tmp_path)
    core.control._discord_pending.add(PendingDm(MSG, DM, OWNER, "what's the weather", True))

    async def go() -> None:
        await core.control._op_privacy_announce({"on": False, "device_id": "dev-a"})
        await _resumed(core)
        await core.control.drain()
        assert _assistant_replies(core) == []
        assert core.control._discord_seen.contains(MSG)

    asyncio.run(go())


def test_stop_does_not_wait_forever_on_a_busy_discord_turn() -> None:
    core = build_core(peers=SameUserPeers())
    core.control._discord_owner = OwnerChannel(OWNER)

    async def go() -> None:
        await core.control._op_privacy_announce({"on": False, "device_id": "dev-a"})
        core.control._busy = True
        result = await core.control._op_discord_inbound(_payload())
        assert result["handled"] == "accepted"
        await asyncio.wait_for(core.control.stop(), 4)
        assert not core.control._discord_seen.contains(MSG)

    asyncio.run(go())


def test_privacy_announce_does_not_finish_an_inflight_dm() -> None:
    core = build_core(peers=SameUserPeers())
    core.control._discord_owner = OwnerChannel(OWNER)
    core.control._sync_owner_allowlist()
    gate = asyncio.Event()
    started = asyncio.Event()
    original = core.control._orchestrator.handle

    async def slow(*args: object, **kwargs: object) -> object:
        started.set()
        await gate.wait()
        return await original(*args, **kwargs)  # type: ignore[misc]

    core.control._orchestrator.handle = slow  # type: ignore[method-assign]
    sent: list[str] = []

    async def capture(text: str) -> None:
        sent.append(text)

    core.control.owner_dm_send = capture

    async def go() -> None:
        await core.control._op_privacy_announce({"on": False, "device_id": "dev-a"})
        result = await core.control._op_discord_inbound(_payload())
        assert result["handled"] == "accepted"
        await asyncio.wait_for(started.wait(), 2)
        await core.control._op_privacy_announce({"on": False, "device_id": "desk"})
        await _resumed(core)
        assert not core.control._discord_seen.contains(MSG)
        gate.set()
        await core.control.drain()
        assert len(_assistant_replies(core)) == 1
        assert core.control._discord_seen.contains(MSG)

    asyncio.run(go())


def test_pending_dm_waits_for_every_privacy_announce(tmp_path: Path) -> None:
    from atlas.core.discord_channel import PendingDm

    save_owner_channel(tmp_path, OwnerChannel(OWNER))
    core = build_core(peers=SameUserPeers(), memory_settings_dir=tmp_path)
    core.control._discord_pending.add(PendingDm(MSG, DM, OWNER, "what's the weather"))
    sent: list[str] = []

    async def capture(text: str) -> None:
        sent.append(text)

    core.control.owner_dm_send = capture

    async def go() -> None:
        await core.control._op_privacy_announce({"on": False, "device_id": "desk"})
        await core.control._op_privacy_announce({"on": True, "device_id": "phone"})
        await _resumed(core)
        await core.control.drain()
        assert _assistant_replies(core) == []
        assert sent == [PRIVACY_NOTICE]

    asyncio.run(go())


def test_exhausted_discord_retries_are_not_resumed() -> None:
    core = build_core(peers=SameUserPeers())
    core.control._discord_owner = OwnerChannel(OWNER)
    core.control._sync_owner_allowlist()

    async def boom(*args: object, **kwargs: object) -> object:
        raise RuntimeError("planner down")

    core.control._orchestrator.handle = boom  # type: ignore[method-assign]
    sent: list[str] = []

    async def capture(text: str) -> None:
        sent.append(text)

    core.control.owner_dm_send = capture

    async def go() -> None:
        await core.control._op_privacy_announce({"on": False, "device_id": "dev-a"})
        result = await core.control._op_discord_inbound(_payload())
        assert result["handled"] == "accepted"
        await core.control.drain()
        assert core.control._discord_seen.contains(MSG)
        assert core.control._discord_pending.rows() == ()
        await core.control._op_privacy_announce({"on": False, "device_id": "desk"})
        await _resumed(core)
        await core.control.drain()
        assert sent == ["Check the HUD for that reply."]

    asyncio.run(go())


def test_disconnected_private_device_clears_discord_privacy() -> None:
    core = build_core(peers=SameUserPeers())

    async def go() -> None:
        await core.control._op_privacy_announce({"on": True, "device_id": "phone"})
        assert core.control._discord_is_private()
        await core.control._op_privacy_announce({"on": False, "device_id": "phone"})
        assert not core.control._discord_is_private()

    asyncio.run(go())


def test_executor_owner_dm_sends_only_to_the_allowlisted_owner() -> None:
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    key = Ed25519PrivateKey.generate()
    sender = FakeSender("discord.post")
    executor = Executor(
        ApprovalVerifier(key.public_key(), NonceStore(":memory:"), lambda: 1),
        RecordingAuditSink("atlas-executor"),
        {"discord.post": sender},
        owner_id=OWNER,
    )

    async def go() -> None:
        ok = await executor.execute(
            {"op": "owner.dm", "recipient_id": OWNER, "content": PRIVACY_NOTICE, "notice": True}
        )
        assert ok.ok is True
        assert sender.sent[-1]["recipient_id"] == OWNER
        refused = await executor.execute(
            {"op": "owner.dm", "recipient_id": OTHER, "content": PRIVACY_NOTICE, "notice": True}
        )
        assert refused.ok is False and refused.code == "FORBIDDEN"
        sensitive = await executor.execute(
            {"op": "owner.dm", "recipient_id": OWNER, "content": "your weight is 80 kg", "notice": False}
        )
        assert sensitive.ok is False and sensitive.code == "SENSITIVE"

    asyncio.run(go())
