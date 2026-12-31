"""Settings -> Health: a real atlas-core reply, envelope included, must become a valid health.listed frame."""

from __future__ import annotations

import asyncio
import shutil
import tempfile
from pathlib import Path
from typing import Any

import pytest

from atlas.core.control import SameUserPeers
from atlas.core.control_client import ControlClient
from atlas.ui_server.dev import build_core
from tests.test_ui_session import Rig
from tests.ui_support import InstantExecutor


@pytest.mark.parametrize(
    ("role", "request_type"), [("remote", "health.get"), ("kiosk", "health.get"), ("remote", "health.settings")]
)
def test_real_core_reply_reaches_the_hud(role: str, request_type: str) -> None:
    async def go() -> None:
        base = Path(tempfile.mkdtemp(prefix="atlas-core-", dir="/tmp"))
        core = build_core(peers=SameUserPeers(), executor=InstantExecutor())
        await core.control.start(base / "core.sock")
        client = ControlClient(base / "core.sock", lambda t, p: None)
        await client.connect()
        try:
            rig = Rig(role)

            async def core_call(op: str, **fields: Any) -> dict[str, Any] | None:
                return await client.call(op, **fields)

            rig.backend.core_call = core_call  # type: ignore[method-assign]
            await rig.session.snapshot()
            payload: dict[str, Any] = {}
            if request_type != "health.get":
                await rig.client(1, "stepup.verify", {"pin": "1234"})
                granted = [f["payload"] for f in rig.frames if f["type"] == "stepup.granted"]
                payload = {"alerts_enabled": False, "step_up_token": granted[-1]["token"]}
            await rig.client(2, request_type, payload)
            frames = [f["payload"] for f in rig.frames if f["type"] == "health.listed"]
            assert len(frames) == 1, [f for f in rig.frames if f["type"] == "request.result"]
            assert "id" not in frames[0] and "ok" not in frames[0]
            assert frames[0]["reduced"] is (role == "kiosk")
        finally:
            await client.close()
            await core.control.stop()
            shutil.rmtree(base, ignore_errors=True)

    asyncio.run(go())
