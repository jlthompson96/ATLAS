"""Curation and timeline HUD messages (events.v1 1.22.0)."""

from __future__ import annotations

import asyncio
import json
from typing import Any

from atlas.ui_server.devices import Device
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
        if op == "learning.timeline":
            event: Json = {
                "id": "learning:event/1",
                "at": T0,
                "kind": "skill",
                "action": "archived",
                "resource_id": "skill:row/2",
            }
            if fields.get("hide_text") is not True:
                event["text"] = "unused weather"
            return {"ok": True, "events": [event], "truncated": False}
        return {"ok": True}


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


def test_timeline_kiosk_refused_and_privacy_hides_text() -> None:
    async def go() -> None:
        kiosk = _Rig("kiosk")
        refused = await kiosk.client("learning.timeline", {})
        assert refused["code"] == "FORBIDDEN_DEVICE"

        remote = _Rig()
        remote.session.privacy = {"on": True, "reason": "user"}
        assert (await remote.client("learning.timeline", {}))["ok"] is True
        listed = next(f["payload"] for f in remote.frames if f["type"] == "learning.timeline.listed")
        assert listed["events"][0]["action"] == "archived"
        assert "text" not in listed["events"][0]
        assert remote.backend.calls[-1][1].get("hide_text") is True

        open_rig = _Rig()
        assert (await open_rig.client("learning.timeline", {"kind": "skill"}))["ok"] is True
        shown = next(f["payload"] for f in open_rig.frames if f["type"] == "learning.timeline.listed")
        assert shown["events"][0]["text"] == "unused weather"

        restore = _Rig()
        assert (await restore.client("skill.restore", {"id": "skill:row/2"}))["ok"] is True
        assert restore.backend.calls[-1][0] == "skill.restore"

    asyncio.run(go())
