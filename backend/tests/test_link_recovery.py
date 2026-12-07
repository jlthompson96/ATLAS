"""When the model is reachable again, the HUD stops saying the link is down (2026-12-07).

The Pi's HUD showed "LINK DOWN" while LM Studio had no model loaded. After the model was loaded, the host.status
badges recovered on their next 30 s round, but the orb kept ``llm_unreachable`` until a request succeeded.
"""

from __future__ import annotations

import asyncio
from typing import Any

from atlas.core.control import SameUserPeers
from atlas.core.hoststatus import llm_ready
from atlas.ui_server.dev import build_core
from tests.ui_support import InstantExecutor

GEMMA = "google/gemma-4-e4b"


def test_ready_means_answered_authenticated_and_a_model_loaded() -> None:
    assert llm_ready({"service": "ready", "model_loaded": GEMMA})
    assert not llm_ready({"service": "ready"})  # LM Studio up with nothing loaded: requests still fail
    assert not llm_ready({"service": "down", "model_loaded": GEMMA})
    assert not llm_ready({"service": "unknown"})


def _core() -> Any:
    return build_core(peers=SameUserPeers(), executor=InstantExecutor(), demo_mail=False)


def test_the_orb_leaves_link_down_when_the_model_is_back() -> None:
    async def go() -> None:
        for code in ("LINK_DOWN", "WAKE_FAILED", "SIGNED_OUT", "CORE_UNREACHABLE"):
            core = _core()
            await core.hub.emit("state.changed", {"state": "llm_unreachable", "code": code})
            assert await core.control.link_recovered()
            assert core.hub.model.state["state"] == "idle"
            assert not await core.control.link_recovered()  # already idle: nothing to do

    asyncio.run(go())


def test_a_request_in_flight_settles_the_orb_itself() -> None:
    async def go() -> None:
        core = _core()
        await core.hub.emit("state.changed", {"state": "llm_unreachable", "code": "LINK_DOWN"})
        core.control._busy = True
        assert not await core.control.link_recovered()
        assert core.hub.model.state["state"] == "llm_unreachable"
        core.control._busy = False
        core.control._listening = "dev-1"
        assert not await core.control.link_recovered()
        assert core.hub.model.state["state"] == "llm_unreachable"

    asyncio.run(go())
