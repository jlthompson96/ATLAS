"""Job HUD messages through atlas-ui and the mock (events.v1 1.21.0)."""

from __future__ import annotations

import asyncio
import json
from typing import Any

from atlas.ui_server import privacy
from atlas.ui_server.devices import Device
from atlas.ui_server.mock.__main__ import VALIDATION_T0
from atlas.ui_server.mock.session import FakeClock
from atlas.ui_server.mock.session import Session as MockSession
from atlas.ui_server.pin import PinVerifier, hash_pin
from atlas.ui_server.protocol import redact_for_log
from atlas.ui_server.session import Session
from tests.ui_support import FAST_HASHER

Json = dict[str, Any]
T0 = 1_700_000_000_000
_JOB: Json = {
    "id": "job:row/1",
    "kind": "reminder",
    "title": "renew the registration",
    "prompt": "renew the registration",
    "recurrence": "once",
    "hour": 9,
    "minute": 0,
    "weekday": 4,
    "next_run_at": T0,
    "status": "pending",
    "needs_model": False,
    "created_at": T0,
    "updated_at": T0,
}


class _Backend:
    def __init__(self) -> None:
        self.calls: list[tuple[str, Json]] = []

    def device_is_live(self, device_id: str) -> bool:
        return True

    async def core_call(self, op: str, **fields: Any) -> Json | None:
        self.calls.append((op, fields))
        if op == "job.list":
            return {"ok": True, "jobs": [_JOB], "pending_count": 1, "truncated": False}
        if op == "job.approve" and fields.get("row") == "job:row/404":
            return {"ok": False, "code": "UNKNOWN_JOB"}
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


def test_list_reaches_the_asking_device() -> None:
    async def go() -> None:
        rig = _Rig()
        assert (await rig.client("job.list", {}))["ok"] is True
        listed = next(f["payload"] for f in rig.frames if f["type"] == "job.listed")
        assert listed["pending_count"] == 1
        assert rig.backend.calls[0][0] == "job.list"

    asyncio.run(go())


def test_privacy_refuses_list_approve_edit_and_allows_pause_reject_delete() -> None:
    async def go() -> None:
        rig = _Rig()
        token = await rig.pin()
        rig.session.privacy = {"on": True, "reason": "user"}
        refused = await rig.client("job.list", {})
        assert (refused["ok"], refused["code"]) == (False, "PRIVACY_MODE")
        assert privacy.PRIVACY_JOBS in refused["message"]
        assert (await rig.client("job.approve", {"id": "job:row/1", "step_up_token": token}))["code"] == "PRIVACY_MODE"
        token = await rig.pin()
        assert (await rig.client("job.edit", {"id": "job:row/1", "step_up_token": token, "prompt": "Call."}))[
            "code"
        ] == "PRIVACY_MODE"
        assert (await rig.client("job.pause", {"id": "job:row/2", "paused": True}))["ok"] is True
        assert (await rig.client("job.reject", {"id": "job:row/1"}))["ok"] is True
        token = await rig.pin()
        assert (await rig.client("job.delete", {"id": "job:row/3", "step_up_token": token}))["ok"] is True
        assert "job.listed" not in rig.types()
        assert "job.listed" in privacy.WITHHELD_TYPES
        assert "job.notice" in privacy.WITHHELD_TYPES

    asyncio.run(go())


def test_kiosk_is_refused_and_approve_needs_the_pin() -> None:
    async def go() -> None:
        kiosk = _Rig("kiosk")
        for type_, payload in (
            ("job.list", {}),
            ("job.approve", {"id": "job:row/1", "step_up_token": "b" * 32}),
            ("job.edit", {"id": "job:row/1", "step_up_token": "b" * 32, "prompt": "Call."}),
            ("job.pause", {"id": "job:row/2", "paused": True}),
            ("job.reject", {"id": "job:row/1"}),
            ("job.delete", {"id": "job:row/3", "step_up_token": "b" * 32}),
        ):
            refused = await kiosk.client(type_, payload)
            assert (refused["ok"], refused["code"]) == (False, "FORBIDDEN_DEVICE"), type_
        assert kiosk.backend.calls == []

        rig = _Rig()
        refused = await rig.client("job.approve", {"id": "job:row/1", "step_up_token": "b" * 32})
        assert (refused["ok"], refused["code"]) == (False, "STEP_UP_REQUIRED")
        token = await rig.pin()
        assert (await rig.client("job.approve", {"id": "job:row/1", "step_up_token": token}))["ok"] is True
        refused_edit = await rig.client("job.edit", {"id": "job:row/1", "step_up_token": "b" * 32, "prompt": "Call."})
        assert refused_edit["code"] == "STEP_UP_REQUIRED"
        refused_del = await rig.client("job.delete", {"id": "job:row/1", "step_up_token": "b" * 32})
        assert refused_del["code"] == "STEP_UP_REQUIRED"
        assert (await rig.client("job.pause", {"id": "job:row/2", "paused": True}))["ok"] is True

    asyncio.run(go())


def test_job_text_is_redacted_from_logs() -> None:
    frame = {
        "v": 1,
        "type": "job.listed",
        "seq": 2,
        "ts": 1,
        "payload": {"jobs": [_JOB], "pending_count": 1, "truncated": False},
    }
    out = json.dumps(redact_for_log(frame))
    assert "registration" not in out
    assert "job:row/1" in out


def test_the_mock_refuses_the_kiosk_and_privacy_mode() -> None:
    async def go() -> None:
        frames: list[Json] = []

        async def send(raw: str) -> None:
            frames.append(json.loads(raw))

        session = MockSession(send, device_role="remote", clock=FakeClock(VALIDATION_T0))
        await session.handle_raw(json.dumps({"v": 1, "type": "job.list", "seq": 1, "ts": 0, "payload": {}}))
        assert any(f["type"] == "job.listed" for f in frames)
        session.model.privacy = {"on": True, "reason": "user"}
        frames.clear()
        await session.handle_raw(json.dumps({"v": 1, "type": "job.list", "seq": 2, "ts": 0, "payload": {}}))
        result = next(f["payload"] for f in frames if f["type"] == "request.result")
        assert result["code"] == "PRIVACY_MODE"

        kiosk_frames: list[Json] = []

        async def kiosk_send(raw: str) -> None:
            kiosk_frames.append(json.loads(raw))

        kiosk = MockSession(kiosk_send, device_role="kiosk", clock=FakeClock(VALIDATION_T0))
        await kiosk.handle_raw(json.dumps({"v": 1, "type": "job.list", "seq": 1, "ts": 0, "payload": {}}))
        refused = next(f["payload"] for f in kiosk_frames if f["type"] == "request.result")
        assert refused["code"] == "FORBIDDEN_DEVICE"

    asyncio.run(go())
