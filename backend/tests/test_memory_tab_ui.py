"""The Memory tab through atlas-ui and the mock (events.v1 1.15.0, contracts/README.md "Memory tab")."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

from atlas.core.taint import Provenance, Source, SourceKind, TaintedStr
from atlas.ui_server import privacy
from atlas.ui_server.devices import Device
from atlas.ui_server.mock import scenario as sc
from atlas.ui_server.mock.__main__ import VALIDATION_T0
from atlas.ui_server.mock.session import MOCK_PIN, FakeClock
from atlas.ui_server.mock.session import Session as MockSession
from atlas.ui_server.pin import PinVerifier, hash_pin
from atlas.ui_server.protocol import redact_for_log
from atlas.ui_server.session import MEMORY_LISTS, Session
from tests.test_core_control import FixedPeer, connect, with_core
from tests.ui_support import FAST_HASHER

Json = dict[str, Any]
T0 = 1_700_000_000_000
_ROW: Json = {
    "id": "memory:row/3",
    "text": "call me Ada",
    "pinned": True,
    "tainted": False,
    "created_at": T0,
    "category": "fact",
}
_SETTINGS: Json = {
    "inject": True,
    "auto_extract": True,
    "extracted_retention_days": 30,
    "episodes": False,
    "episode_retention_days": 30,
    "history_retention_days": 90,
    "auto_extract_mode": "review",
    "review_enabled": True,
    "review_quiet_hours": 2,
    "pending_retention_days": 30,
    "skill_stale_days": 30,
    "skill_archive_days": 60,
    "discord_reply_mode": "approve",
}


class _Backend:
    def __init__(self) -> None:
        self.calls: list[tuple[str, Json]] = []

    def device_is_live(self, device_id: str) -> bool:
        return True

    async def core_call(self, op: str, **fields: Any) -> Json | None:
        self.calls.append((op, fields))
        if op == "memory.list":
            return {"ok": True, "rows": [_ROW], "settings": _SETTINGS, "truncated": False}
        if op == "memory.forget" and fields.get("row") == "memory:row/404":
            return {"ok": False, "code": "UNKNOWN_MEMORY"}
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


def test_list_reaches_the_asking_device_and_is_rate_limited() -> None:
    async def go() -> None:
        rig = _Rig()
        assert (await rig.client("memory.list", {}))["ok"] is True
        listed = next(f["payload"] for f in rig.frames if f["type"] == "memory.listed")
        assert listed == {"rows": [_ROW], "settings": _SETTINGS, "truncated": False}
        for _ in range(MEMORY_LISTS - 1):
            assert (await rig.client("memory.list", {}))["ok"] is True
        limited = await rig.client("memory.list", {})
        assert (limited["ok"], limited["code"]) == (False, "RATE_LIMITED")
        rig.mono += 61
        assert (await rig.client("memory.list", {}))["ok"] is True

    asyncio.run(go())


def test_row_changes_are_forwarded_with_the_row_not_the_request_id() -> None:
    async def go() -> None:
        rig = _Rig()
        assert (await rig.client("memory.pin", {"id": "memory:row/3", "pinned": False}))["ok"] is True
        assert (await rig.client("memory.edit", {"id": "memory:row/3", "text": "call me Ada L"}))["ok"] is True
        assert (await rig.client("memory.settings", {"inject": False}))["ok"] is True
        unknown = await rig.client("memory.forget", {"id": "memory:row/404"})
        assert (unknown["ok"], unknown["code"]) == (False, "UNKNOWN_MEMORY")
        assert rig.backend.calls == [
            ("memory.pin", {"row": "memory:row/3", "pinned": False}),
            ("memory.edit", {"row": "memory:row/3", "text": "call me Ada L"}),
            ("memory.settings", {"inject": False}),
            ("memory.forget", {"row": "memory:row/404"}),
        ]
        bad = await rig.client("memory.settings", {})  # minProperties 1
        assert (bad["ok"], bad["code"]) == (False, "INVALID_MESSAGE")
        bad = await rig.client("memory.settings", {"extracted_retention_days": 12})
        assert (bad["ok"], bad["code"]) == (False, "INVALID_MESSAGE")
        bad = await rig.client("memory.forget", {"id": "gmail:msg/1"})
        assert (bad["ok"], bad["code"]) == (False, "INVALID_MESSAGE")

    asyncio.run(go())


def test_wipe_needs_a_pin_and_spends_it() -> None:
    async def go() -> None:
        rig = _Rig()
        refused = await rig.client("memory.wipe", {"step_up_token": "a" * 32})
        assert (refused["ok"], refused["code"]) == (False, "STEP_UP_REQUIRED")
        token = await rig.pin()
        assert (await rig.client("memory.wipe", {"step_up_token": token}))["ok"] is True
        assert rig.backend.ops().count("memory.wipe") == 1 and "stepup.consume" in rig.backend.ops()
        again = await rig.client("memory.wipe", {"step_up_token": token})
        assert (again["ok"], again["code"]) == (False, "STEP_UP_REQUIRED")

    asyncio.run(go())


def test_privacy_mode_refuses_what_shows_or_changes_rows_and_allows_deletes() -> None:
    async def go() -> None:
        rig = _Rig()
        token = await rig.pin()
        rig.session.privacy = {"on": True, "reason": "user"}
        for type_, payload in (
            ("memory.list", {}),
            ("memory.pin", {"id": "memory:row/3", "pinned": True}),
            ("memory.edit", {"id": "memory:row/3", "text": "x"}),
        ):
            refused = await rig.client(type_, payload)
            assert (refused["ok"], refused["code"]) == (False, "PRIVACY_MODE")
            assert privacy.PRIVACY_MEMORY in refused["message"]
        assert (await rig.client("memory.forget", {"id": "memory:row/3"}))["ok"] is True
        assert (await rig.client("memory.settings", {"auto_extract": False}))["ok"] is True
        assert (await rig.client("memory.wipe", {"step_up_token": token}))["ok"] is True
        assert "memory.list" not in rig.backend.ops() and "memory.listed" not in rig.types()
        assert "memory.listed" in privacy.WITHHELD_TYPES
        assert privacy.filter_outgoing("memory.listed", {"rows": [_ROW]}, True, 0) is None

    asyncio.run(go())


def test_the_kiosk_is_refused_everything() -> None:
    async def go() -> None:
        rig = _Rig("kiosk")
        for type_, payload in (
            ("memory.list", {}),
            ("memory.forget", {"id": "memory:row/3"}),
            ("memory.pin", {"id": "memory:row/3", "pinned": True}),
            ("memory.edit", {"id": "memory:row/3", "text": "x"}),
            ("memory.settings", {"inject": False}),
            ("memory.wipe", {"step_up_token": "b" * 32}),
        ):
            refused = await rig.client(type_, payload)
            assert (refused["ok"], refused["code"]) == (False, "FORBIDDEN_DEVICE"), type_
        assert rig.backend.calls == []

    asyncio.run(go())


def test_row_and_edit_text_are_redacted_for_logs() -> None:
    edit = {"v": 1, "type": "memory.edit", "seq": 1, "ts": 0, "payload": {"id": "memory:row/3", "text": "call me Ada"}}
    listed = {
        "v": 1,
        "type": "memory.listed",
        "seq": 2,
        "ts": T0,
        "payload": {"rows": [_ROW], "settings": _SETTINGS, "truncated": False},
    }
    for frame in (edit, listed):
        assert "call me Ada" not in json.dumps(redact_for_log(frame))


def test_the_real_core_socket_round_trip() -> None:
    """Through core.sock, as atlas-ui calls it: ``row`` must not clash with the request ``id``."""

    async def body(core: Any, sock: Path, events: list[tuple[str, Json]]) -> None:
        mem = core.runtime.memory
        kept = mem.remember_user_fact("call me Ada", utterance_id="u1", pinned=True)
        email = Provenance.of(Source(SourceKind.EMAIL, "gmail:msg/m1", 1))
        tainted = mem.remember_tainted(TaintedStr("eve@example.com", email))
        client = await connect(sock, events)
        listed = await client.call("memory.list")
        assert listed["ok"] is True and [r["id"] for r in listed["rows"]] == [
            f"memory:row/{kept}",
            f"memory:row/{tainted}",
        ]
        pinned = await client.call("memory.pin", row=f"memory:row/{tainted}", pinned=True)
        assert (pinned["ok"], pinned["code"]) == (False, "INVALID_MESSAGE")
        assert (await client.call("memory.edit", row=f"memory:row/{kept}", text="call me Ada L"))["ok"] is True
        assert (await client.call("memory.forget", row=f"memory:row/{tainted}"))["ok"] is True
        missing = await client.call("memory.forget", row=f"memory:row/{tainted}")
        assert (missing["ok"], missing["code"]) == (False, "UNKNOWN_MEMORY")
        settings = await client.call("memory.settings", extracted_retention_days=90)
        assert settings["settings"]["extracted_retention_days"] == 90
        wiped = await client.call("memory.wipe")
        assert (wiped["ok"], wiped["count"]) == (True, 1)
        await client.close()

    with_core(FixedPeer("atlas-ui"), body)


def test_other_peers_cannot_call_the_memory_ops() -> None:
    async def body(core: Any, sock: Path, events: list[tuple[str, Json]]) -> None:
        core.runtime.memory.remember_user_fact("call me Ada", utterance_id="u1", pinned=True)
        client = await connect(sock, events)
        for op in ("memory.list", "memory.wipe"):
            refused = await client.call(op)
            assert refused["ok"] is False
        await client.close()
        assert core.runtime.memory.count() == 1

    with_core(FixedPeer("atlas-research"), body)


class _Mock:
    def __init__(self, role: str = "remote") -> None:
        self.frames: list[Json] = []
        self.seq = 0
        self.session = MockSession(self._collect, device_role=role, clock=FakeClock(VALIDATION_T0))
        self.session.apply_setup(sc.load(sc.BASELINE))

    async def _collect(self, raw: str) -> None:
        self.frames.append(json.loads(raw))

    async def send(self, type_: str, payload: Json) -> list[Json]:
        start = len(self.frames)
        self.seq += 1
        await self.session.handle_raw(json.dumps({"v": 1, "type": type_, "seq": self.seq, "ts": 0, "payload": payload}))
        await self.session.drain()
        return self.frames[start:]

    @staticmethod
    def result(frames: list[Json]) -> Json:
        return next(f["payload"] for f in frames if f["type"] == "request.result")


def test_the_mock_lists_changes_and_wipes_like_the_real_server() -> None:
    async def go() -> None:
        m = _Mock()
        out = await m.send("memory.list", {})
        rows = next(f["payload"] for f in out if f["type"] == "memory.listed")["rows"]
        assert len(rows) == 5 and rows[0]["pinned"] and any(r["tainted"] for r in rows)
        untrusted = next(r["id"] for r in rows if r["tainted"])
        note = next(r["id"] for r in rows if r["category"] == "episode")
        learned = next(r["id"] for r in rows if not r["pinned"] and not r["tainted"] and r["category"] == "fact")
        assert m.result(await m.send("memory.pin", {"id": untrusted, "pinned": True}))["code"] == "INVALID_MESSAGE"
        assert m.result(await m.send("memory.pin", {"id": note, "pinned": True}))["code"] == "INVALID_MESSAGE"
        assert m.result(await m.send("memory.edit", {"id": note, "text": "x"}))["code"] == "INVALID_MESSAGE"
        assert m.result(await m.send("memory.pin", {"id": learned, "pinned": True}))["ok"] is True
        assert m.result(await m.send("memory.edit", {"id": learned, "text": "I prefer green tea"}))["ok"] is True
        assert m.result(await m.send("memory.forget", {"id": untrusted}))["ok"] is True
        assert m.result(await m.send("memory.forget", {"id": untrusted}))["code"] == "UNKNOWN_MEMORY"
        settings = {"inject": False, "episodes": True, "episode_retention_days": 7}
        assert m.result(await m.send("memory.settings", settings))["ok"] is True
        out = await m.send("memory.list", {})
        listed = next(f["payload"] for f in out if f["type"] == "memory.listed")
        assert listed["settings"]["inject"] is False and len(listed["rows"]) == 4
        assert (listed["settings"]["episodes"], listed["settings"]["episode_retention_days"]) == (True, 7)
        assert any(r["text"] == "I prefer green tea" and r["pinned"] for r in listed["rows"])

        assert m.result(await m.send("memory.wipe", {"step_up_token": "c" * 32}))["code"] == "STEP_UP_REQUIRED"
        out = await m.send("stepup.verify", {"pin": MOCK_PIN})
        token = next(f["payload"]["token"] for f in out if f["type"] == "stepup.granted")
        assert m.result(await m.send("memory.wipe", {"step_up_token": token}))["ok"] is True
        out = await m.send("memory.list", {})
        assert next(f["payload"] for f in out if f["type"] == "memory.listed")["rows"] == []

    asyncio.run(go())


def test_the_mock_refuses_the_kiosk_and_privacy_mode() -> None:
    async def go() -> None:
        kiosk = _Mock("kiosk")
        assert kiosk.result(await kiosk.send("memory.list", {}))["code"] == "FORBIDDEN_DEVICE"
        m = _Mock()
        await m.send("privacy.set", {"on": True})
        assert m.result(await m.send("memory.list", {}))["code"] == "PRIVACY_MODE"
        assert m.result(await m.send("memory.forget", {"id": "memory:row/1"}))["ok"] is True

    asyncio.run(go())
