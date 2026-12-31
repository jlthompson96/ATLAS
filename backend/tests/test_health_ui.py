"""Health HUD messages through atlas-ui and the mock (events.v1 1.24.0)."""

from __future__ import annotations

import asyncio
import json
from typing import Any

from atlas.core.health.mock import mock_health_snapshot
from atlas.ui_server.devices import Device
from atlas.ui_server.mock.session import FakeClock
from atlas.ui_server.mock.session import Session as MockSession
from atlas.ui_server.pin import PinVerifier, hash_pin
from atlas.ui_server.session import Session
from tests.ui_support import FAST_HASHER

Json = dict[str, Any]
T0 = 1_700_000_000_000


class _Backend:
    def __init__(self) -> None:
        self.calls: list[tuple[str, Json]] = []

    def device_is_live(self, device_id: str) -> bool:
        return True

    async def core_call(self, op: str, **fields: Any) -> Json | None:
        self.calls.append((op, fields))
        if op == "health.get":
            return {"ok": True, **mock_health_snapshot(now_ms=T0, reduced=False)}
        if op == "health.settings":
            return {
                "ok": True,
                "settings": {"alerts_enabled": fields.get("alerts_enabled"), "discord_configured": True},
            }
        return {"ok": True}


class _Rig:
    def __init__(self, role: str = "remote") -> None:
        self.frames: list[Json] = []
        self.seq = 0
        self.backend = _Backend()
        self.session = Session(
            self._collect,
            device=Device("dev-1", role, T0),  # type: ignore[arg-type]
            backend=self.backend,  # type: ignore[arg-type]
            pin=PinVerifier(hash_pin("1234", FAST_HASHER), hasher=FAST_HASHER),
            wall_ms=lambda: T0 + 60_000,
            monotonic=lambda: 0.0,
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


def test_remote_get_and_privacy_allowed() -> None:
    async def go() -> None:
        rig = _Rig()
        rig.session.privacy = {"on": True, "reason": "user"}
        assert (await rig.client("health.get", {}))["ok"] is True
        listed = next(f["payload"] for f in rig.frames if f["type"] == "health.listed")
        assert listed["reduced"] is False
        assert listed["settings"]["discord_configured"] is True

    asyncio.run(go())


def test_kiosk_gets_reduced_and_cannot_change_settings() -> None:
    async def go() -> None:
        rig = _Rig("kiosk")
        assert (await rig.client("health.get", {}))["ok"] is True
        listed = next(f["payload"] for f in rig.frames if f["type"] == "health.listed")
        assert listed["reduced"] is True
        assert "settings" not in listed
        assert "stores" not in listed["pi"]
        refused = await rig.client("health.settings", {"alerts_enabled": False, "step_up_token": "b" * 32})
        assert refused["code"] == "FORBIDDEN_DEVICE"

    asyncio.run(go())


def test_settings_need_the_pin() -> None:
    async def go() -> None:
        rig = _Rig()
        refused = await rig.client("health.settings", {"alerts_enabled": False, "step_up_token": "b" * 32})
        assert refused["code"] == "STEP_UP_REQUIRED"
        token = await rig.pin()
        assert (await rig.client("health.settings", {"alerts_enabled": False, "step_up_token": token}))["ok"] is True
        assert rig.backend.calls[-2][0] == "health.settings" or any(
            op == "health.settings" for op, _ in rig.backend.calls
        )

    asyncio.run(go())


def test_mock_kiosk_reduced_and_remote_settings() -> None:
    async def go() -> None:
        frames: list[Json] = []

        async def collect(raw: str) -> None:
            frames.append(json.loads(raw))

        clock = FakeClock(T0)
        kiosk = MockSession(collect, device_role="kiosk", clock=clock)
        await kiosk.handle_raw(json.dumps({"v": 1, "type": "health.get", "seq": 1, "ts": 0, "payload": {}}))
        listed = next(f["payload"] for f in frames if f["type"] == "health.listed")
        assert listed["reduced"] is True
        frames.clear()
        remote = MockSession(collect, device_role="remote", clock=clock)
        await remote.handle_raw(
            json.dumps(
                {
                    "v": 1,
                    "type": "health.settings",
                    "seq": 1,
                    "ts": 0,
                    "payload": {"alerts_enabled": False, "step_up_token": "b" * 32},
                }
            )
        )
        refused = next(f["payload"] for f in frames if f["type"] == "request.result")
        assert refused["code"] == "STEP_UP_REQUIRED"

    asyncio.run(go())
