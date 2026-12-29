"""History HUD messages through atlas-ui and the mock (events.v1 1.18.0)."""

from __future__ import annotations

import asyncio
import json
from typing import Any

from atlas.ui_server import privacy
from atlas.ui_server.devices import Device
from atlas.ui_server.mock.__main__ import VALIDATION_T0
from atlas.ui_server.mock.session import MOCK_PIN, FakeClock
from atlas.ui_server.mock.session import Session as MockSession
from atlas.ui_server.pin import PinVerifier, hash_pin
from atlas.ui_server.protocol import redact_for_log
from atlas.ui_server.session import Session
from tests.ui_support import FAST_HASHER

Json = dict[str, Any]
T0 = 1_700_000_000_000
_TURN: Json = {
    "id": "history:turn/1",
    "user_text": "What about the car?",
    "assistant_text": "You asked about the registration.",
    "tainted": False,
    "created_at": T0,
    "expires_at": T0 + 90 * 86_400_000,
}


class _Backend:
    def __init__(self) -> None:
        self.calls: list[tuple[str, Json]] = []

    def device_is_live(self, device_id: str) -> bool:
        return True

    async def core_call(self, op: str, **fields: Any) -> Json | None:
        self.calls.append((op, fields))
        if op == "history.search":
            return {"ok": True, "turns": [_TURN], "truncated": False}
        if op == "history.forget" and fields.get("row") == "history:turn/404":
            return {"ok": False, "code": "UNKNOWN_HISTORY"}
        return {"ok": True}

    def ops(self) -> list[str]:
        return [op for op, _fields in self.calls]


class _Rig:
    def __init__(self, role: str = "remote") -> None:
        self.frames: list[Json] = []
        self.seq = 0
        self.mono = 0.0
        self.backend = _Backend()
        self.session = Session(
            self._collect,
            device=Device("dev-1", role, T0),  # type: ignore[arg-type]
            backend=self.backend,  # type: ignore[arg-type]
            pin=PinVerifier(hash_pin("1234", FAST_HASHER), hasher=FAST_HASHER),
            wall_ms=lambda: T0 + 60_000,
            monotonic=lambda: self.mono,
        )

    async def _collect(self, raw: str) -> None:
        self.frames.append(json.loads(raw))

    async def client(self, type_: str, payload: Json) -> Json:
        self.seq += 1
        start = len(self.frames)
        await self.session.handle_raw(json.dumps({"v": 1, "type": type_, "seq": self.seq, "ts": 0, "payload": payload}))
        return next(f["payload"] for f in self.frames[start:] if f["type"] == "request.result")

    async def pin(self) -> str:
        self.seq += 1
        verify = {"v": 1, "type": "stepup.verify", "seq": self.seq, "ts": 0, "payload": {"pin": "1234"}}
        await self.session.handle_raw(json.dumps(verify))
        granted = next(frame for frame in reversed(self.frames) if frame["type"] == "stepup.granted")
        return str(granted["payload"]["token"])

    def types(self) -> list[str]:
        return [frame["type"] for frame in self.frames]


def test_search_reaches_the_asking_device() -> None:
    async def go() -> None:
        rig = _Rig()
        assert (await rig.client("history.search", {"query": "car"}))["ok"] is True
        found = next(f["payload"] for f in rig.frames if f["type"] == "history.found")
        assert found["turns"][0]["id"] == "history:turn/1"
        assert rig.backend.calls[0][0] == "history.search"

    asyncio.run(go())


def test_privacy_refuses_search_and_allows_forget_and_wipe() -> None:
    async def go() -> None:
        rig = _Rig()
        token = await rig.pin()
        rig.session.privacy = {"on": True, "reason": "user"}
        refused = await rig.client("history.search", {})
        assert (refused["ok"], refused["code"]) == (False, "PRIVACY_MODE")
        assert privacy.PRIVACY_HISTORY in refused["message"]
        assert (await rig.client("history.forget", {"id": "history:turn/1"}))["ok"] is True
        assert (await rig.client("history.wipe", {"step_up_token": token}))["ok"] is True
        assert "history.found" not in rig.types()
        assert "history.found" in privacy.WITHHELD_TYPES

    asyncio.run(go())


def test_kiosk_is_refused_and_wipe_needs_the_pin() -> None:
    async def go() -> None:
        kiosk = _Rig("kiosk")
        for type_, payload in (
            ("history.search", {}),
            ("history.forget", {"id": "history:turn/1"}),
            ("history.wipe", {"step_up_token": "b" * 32}),
        ):
            refused = await kiosk.client(type_, payload)
            assert (refused["ok"], refused["code"]) == (False, "FORBIDDEN_DEVICE"), type_
        assert kiosk.backend.calls == []

        rig = _Rig()
        refused = await rig.client("history.wipe", {"step_up_token": "b" * 32})
        assert (refused["ok"], refused["code"]) == (False, "STEP_UP_REQUIRED")
        token = await rig.pin()
        assert (await rig.client("history.wipe", {"step_up_token": token}))["ok"] is True

    asyncio.run(go())


def test_history_text_is_redacted_from_logs() -> None:
    frame = {"v": 1, "type": "history.found", "seq": 2, "ts": 1, "payload": {"turns": [_TURN], "truncated": False}}
    out = json.dumps(redact_for_log(frame))
    assert "car" not in out and "registration" not in out
    assert "history:turn/1" in out


def test_the_mock_refuses_the_kiosk_and_privacy_mode() -> None:
    async def go() -> None:
        frames: list[Json] = []

        async def send(raw: str) -> None:
            frames.append(json.loads(raw))

        session = MockSession(send, device_role="remote", clock=FakeClock(VALIDATION_T0))
        await session.handle_raw(
            json.dumps({"v": 1, "type": "history.search", "seq": 1, "ts": 0, "payload": {"query": "car"}})
        )
        assert any(f["type"] == "history.found" for f in frames)
        session.model.privacy = {"on": True, "reason": "user"}
        frames.clear()
        await session.handle_raw(json.dumps({"v": 1, "type": "history.search", "seq": 2, "ts": 0, "payload": {}}))
        result = next(f["payload"] for f in frames if f["type"] == "request.result")
        assert result["code"] == "PRIVACY_MODE"

        kiosk_frames: list[Json] = []

        async def kiosk_send(raw: str) -> None:
            kiosk_frames.append(json.loads(raw))

        kiosk = MockSession(kiosk_send, device_role="kiosk", clock=FakeClock(VALIDATION_T0))
        await kiosk.handle_raw(json.dumps({"v": 1, "type": "history.search", "seq": 1, "ts": 0, "payload": {}}))
        refused = next(f["payload"] for f in kiosk_frames if f["type"] == "request.result")
        assert refused["code"] == "FORBIDDEN_DEVICE"
        assert MOCK_PIN == "0000"

    asyncio.run(go())
