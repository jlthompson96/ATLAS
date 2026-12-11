"""atlas-core voice turns (tap-to-talk, ADR 0003): voice.start / voice.input / voice.cancel / voice.spoken.

Every state sequence is checked against events.v1's transition table, so a voice turn can never put the orb
through an illegal transition.
"""

from __future__ import annotations

import asyncio
import itertools
import json
import shutil
import tempfile
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from atlas.core.control import UI_OPS, SameUserPeers
from atlas.core.control_client import ControlClient
from atlas.ui_server.dev import CoreStack, build_core
from tests.ui_support import InstantExecutor

Json = dict[str, Any]
REPO = Path(__file__).resolve().parents[2]
TRANSITIONS: dict[str, list[str]] = json.loads((REPO / "contracts" / "events.v1.schema.json").read_text())["$defs"][
    "State"
]["x-atlas-state-transitions"]


class Rig:
    def __init__(self, core: CoreStack, client: ControlClient, events: list[tuple[str, Json]]) -> None:
        self.core, self.client, self.events = core, client, events

    async def call(self, op: str, **fields: Any) -> Json:
        return await self.client.call(op, **fields)

    async def settle(self) -> None:
        await self.core.control.drain()
        await asyncio.sleep(0.05)

    def states(self) -> list[str]:
        return [p["state"] for t, p in self.events if t == "state.changed"]

    def finals(self) -> list[Json]:
        return [p for t, p in self.events if t == "transcript.final"]


def with_rig(body: Callable[[Rig], Awaitable[None]]) -> None:
    async def go() -> None:
        base = Path(tempfile.mkdtemp(prefix="atlas-voice-", dir="/tmp"))
        core = build_core(peers=SameUserPeers(), executor=InstantExecutor())
        await core.control.start(base / "core.sock")
        events: list[tuple[str, Json]] = []
        client = ControlClient(base / "core.sock", lambda t, p: events.append((t, p)))
        await client.connect()
        await client.call("subscribe")
        try:
            await body(Rig(core, client, events))
            states = ["idle", *(p["state"] for t, p in events if t == "state.changed")]
            for a, b in itertools.pairwise(states):
                assert b in TRANSITIONS[a], f"illegal transition {a} -> {b} in {states}"
        finally:
            await client.close()
            await core.control.stop()
            shutil.rmtree(base, ignore_errors=True)

    asyncio.run(go())


def test_voice_ops_are_atlas_ui_only() -> None:
    assert {"voice.start", "voice.input", "voice.cancel", "voice.spoken"} <= UI_OPS


def test_a_voice_turn_runs_listening_thinking_speaking_idle() -> None:
    async def body(r: Rig) -> None:
        assert (await r.call("voice.start", device_id="dev-a"))["ok"]
        assert r.core.hub.model.state == {"state": "listening"}
        assert (await r.call("voice.input", device_id="dev-a", text="check my email"))["ok"]
        await r.settle()
        assert r.states() == ["listening", "thinking", "speaking"]
        user, assistant = r.finals()
        assert user["role"] == "user" and user["source"] == "voice" and user["text"] == "check my email"
        assert assistant["role"] == "assistant" and assistant["source"] == "voice"
        assert (await r.call("voice.spoken"))["ok"]
        await r.settle()
        assert r.states()[-1] == "idle"

    with_rig(body)


def test_typed_turns_stay_source_text_and_never_speak() -> None:
    async def body(r: Rig) -> None:
        assert (await r.call("text.input", device_id="dev-a", text="check my email"))["ok"]
        await r.settle()
        assert {f["source"] for f in r.finals()} == {"text"}
        assert "speaking" not in r.states()

    with_rig(body)


def test_one_recording_at_a_time_and_only_the_recorder_can_finish_it() -> None:
    async def body(r: Rig) -> None:
        assert (await r.call("voice.start", device_id="dev-a"))["ok"]
        assert (await r.call("voice.start", device_id="dev-b"))["code"] == "BUSY"
        assert (await r.call("voice.input", device_id="dev-b", text="hi"))["code"] == "NOT_LISTENING"
        assert (await r.call("voice.cancel", device_id="dev-b"))["code"] == "NOT_LISTENING"
        assert (await r.call("text.input", device_id="dev-b", text="hi"))["code"] == "BUSY"
        assert (await r.call("voice.cancel", device_id="dev-a"))["ok"]
        assert r.states() == ["listening", "idle"]
        assert (await r.call("voice.input", device_id="dev-a", text="hi"))["code"] == "NOT_LISTENING"

    with_rig(body)


def test_voice_input_is_validated() -> None:
    async def body(r: Rig) -> None:
        await r.call("voice.start", device_id="dev-a")
        assert (await r.call("voice.input", device_id="dev-a", text=""))["code"] == "INVALID_MESSAGE"
        assert (await r.call("voice.input", device_id="dev-a", text="x" * 2001))["code"] == "INVALID_MESSAGE"
        assert (await r.call("voice.input", device_id="dev-a", text=5))["code"] == "INVALID_MESSAGE"
        assert (await r.call("voice.start", device_id=""))["code"] == "INVALID_MESSAGE"

    with_rig(body)


def test_barge_in_while_speaking_starts_a_new_recording() -> None:
    async def body(r: Rig) -> None:
        await r.call("voice.start", device_id="dev-a")
        await r.call("voice.input", device_id="dev-a", text="what time is it")
        await r.settle()
        assert r.core.hub.model.state == {"state": "speaking"}
        assert (await r.call("voice.start", device_id="dev-b"))["ok"]
        assert r.core.hub.model.state == {"state": "listening"}
        await r.call("voice.spoken")  # the old reply's late "done" must not end the new recording
        await r.settle()
        assert r.core.hub.model.state == {"state": "listening"}
        await r.call("voice.cancel", device_id="dev-b")
        assert r.core.hub.model.state == {"state": "idle"}

    with_rig(body)


def test_typing_while_atlas_speaks_moves_on() -> None:
    async def body(r: Rig) -> None:
        await r.call("voice.start", device_id="dev-a")
        await r.call("voice.input", device_id="dev-a", text="what time is it")
        await r.settle()
        assert (await r.call("text.input", device_id="dev-a", text="check my email"))["ok"]
        await r.settle()
        assert r.states()[-1] == "idle" and r.states().count("speaking") == 1

    with_rig(body)


def test_thinking_refuses_a_new_recording() -> None:
    async def body(r: Rig) -> None:
        r.core.control._busy = True
        assert (await r.call("voice.start", device_id="dev-a"))["code"] == "BUSY"
        r.core.control._busy = False

    with_rig(body)


def test_speaking_ends_by_itself_if_voice_spoken_never_comes(monkeypatch: Any) -> None:
    import atlas.core.control as control

    monkeypatch.setattr(control, "SPEAKING_MIN_S", 0.05)
    monkeypatch.setattr(control, "CHARS_PER_S", 1e9)

    async def body(r: Rig) -> None:
        await r.call("voice.start", device_id="dev-a")
        await r.call("voice.input", device_id="dev-a", text="what time is it")
        await r.settle()
        await asyncio.sleep(0.2)
        assert r.states()[-2:] == ["speaking", "idle"]

    with_rig(body)


def test_voice_spoken_outside_speaking_is_harmless() -> None:
    async def body(r: Rig) -> None:
        assert (await r.call("voice.spoken"))["ok"]
        assert r.states() == []

    with_rig(body)


# --- typed replies that atlas-ui will speak (speak-text): the orb animates the speech (2026-12-11) ----------------


def test_a_spoken_typed_turn_holds_speaking_until_voice_spoken() -> None:
    async def body(r: Rig) -> None:
        assert (await r.call("text.input", device_id="dev-a", text="check my email", speak=True))["ok"]
        await r.settle()
        assert r.states() == ["thinking", "speaking"]
        assert {f["source"] for f in r.finals()} == {"text"}
        assert (await r.call("voice.spoken"))["ok"]
        await r.settle()
        assert r.states()[-1] == "idle"

    with_rig(body)


def test_a_spoken_typed_local_answer_also_speaks() -> None:
    async def body(r: Rig) -> None:
        # Answered in code (no model): before, a typed turn never left idle for these.
        assert (await r.call("text.input", device_id="dev-a", text="what do you remember", speak=True))["ok"]
        await r.settle()
        assert r.states() == ["thinking", "speaking"]
        await r.call("voice.spoken")
        await r.settle()
        assert r.states()[-1] == "idle"

    with_rig(body)


def test_speak_must_be_true_not_truthy() -> None:
    async def body(r: Rig) -> None:
        assert (await r.call("text.input", device_id="dev-a", text="check my email", speak="yes"))["ok"]
        await r.settle()
        assert "speaking" not in r.states()

    with_rig(body)
