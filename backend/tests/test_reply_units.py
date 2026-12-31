"""Reply units (events.v1 1.17.0, proposal 2026-12-11-reply-units).

The HUD sends ``units`` with ``text.input`` and ``ptt.start``; atlas-ui forwards it to atlas-core with that request;
``mcp_weather`` gives the planner °F and mph for ``imperial`` so the model never converts.
"""

from __future__ import annotations

import asyncio
import shutil
import tempfile
import time
from base64 import b64encode
from pathlib import Path
from typing import Any

import pytest

from atlas.core.control import EventHub, Readiness, SameUserPeers, _units
from atlas.core.control_client import ControlClient
from atlas.core.orchestrator import Orchestrator
from atlas.core.taint import VariableStore
from atlas.core.tools import McpWeather, RequestCtx, c_to_f, kph_to_mph
from atlas.policy.types import Context
from atlas.ui_server.dev import build_core
from tests.test_core_control_link import StubHooks
from tests.ui_support import InstantExecutor

Json = dict[str, Any]

WEATHER = {
    "location_label": "Home",
    "temp_c": 5.1,
    "feels_like_c": 1.4,
    "condition": "Clear",
    "high_c": 11.3,
    "low_c": 1.9,
    "wind_kph": 12.4,
}


class FakeMcp:
    async def call(self, op: str, **fields: Any) -> Json:
        assert (op, fields) == ("call_tool", {"name": "weather.get", "args": {}})
        return {"ok": True, "result": dict(WEATHER)}


def weather_line(units: str) -> str:
    rc = RequestCtx(VariableStore(lambda: 0), Context.INTERACTIVE, "req-1", time.monotonic() + 30, None, units=units)  # type: ignore[arg-type]
    out = asyncio.run(McpWeather(FakeMcp()).run({}, None, None, rc))  # type: ignore[arg-type]
    assert out.status == "ok"
    return "".join(p.text for p in out.parts())  # type: ignore[union-attr]


# --- the tool ------------------------------------------------------------------------------------------------


def test_metric_weather_is_celsius_and_kph_as_before() -> None:
    assert weather_line("metric") == (
        "weather at Home: 5.1 degrees Celsius (feels 1.4), Clear, high 11.3 / low 1.9, wind 12.4 kph"
    )


def test_imperial_weather_is_converted_in_code() -> None:
    assert weather_line("imperial") == (
        "weather at Home: 41.2 degrees Fahrenheit (feels 34.5), Clear, high 52.3 / low 35.4, wind 7.7 mph"
    )


def test_conversions() -> None:
    assert c_to_f(0) == 32 and c_to_f(100) == 212 and c_to_f(-40) == -40
    assert kph_to_mph(100) == pytest.approx(62.1371)


# --- atlas-core: the field reaches the request ------------------------------------------------------------------


def test_units_from_a_core_sock_body() -> None:
    assert _units({"units": "imperial"}) == "imperial"
    assert _units({"units": "metric"}) == "metric"
    assert _units({}) == "metric"
    assert _units({"units": "kelvin"}) == "metric"  # anything else is metric


@pytest.mark.parametrize(
    ("fields", "expected"), [({"units": "imperial"}, "imperial"), ({}, "metric"), ({"units": "metric"}, "metric")]
)
def test_text_input_units_reach_the_orchestrator(monkeypatch: pytest.MonkeyPatch, fields: Json, expected: str) -> None:
    seen: list[str] = []
    real = Orchestrator.handle

    async def spy(self: Orchestrator, text: str, **kw: Any) -> Any:
        seen.append(kw.get("units", "metric"))
        return await real(self, text, **kw)

    monkeypatch.setattr(Orchestrator, "handle", spy)

    async def go() -> None:
        base = Path(tempfile.mkdtemp(prefix="atlas-core-", dir="/tmp"))
        hub = EventHub()
        hooks = StubHooks(ready=Readiness(None, saved=("how's the weather at home",)))
        core = build_core(peers=SameUserPeers(), executor=InstantExecutor(), hub=hub, text_hooks=hooks)
        sock = base / "core.sock"
        await core.control.start(sock)
        client = ControlClient(sock, lambda t, p: None)
        await client.connect()
        try:
            reply = await client.call("text.input", device_id="hud-1", text="what's my portfolio doing", **fields)
            assert reply["ok"] is True
            await core.control.drain()
        finally:
            await client.close()
            await core.control.stop()
            shutil.rmtree(base, ignore_errors=True)

    asyncio.run(go())
    assert seen == [expected, expected]  # the saved request is answered in the delivering turn's units too


# --- atlas-ui: forwarded with that request only -------------------------------------------------------------------


@pytest.mark.parametrize(("payload", "forwarded"), [({"units": "imperial"}, "imperial"), ({}, None)])
def test_atlas_ui_forwards_text_units(payload: Json, forwarded: str | None) -> None:
    from tests.test_ui_session import Rig

    async def go() -> None:
        s = Rig()
        await s.session.snapshot()
        await s.client(1, "text.input", {"text": "how's the weather", **payload})
        op, fields = s.backend.calls[-1]
        assert op == "text.input"
        assert fields.get("units") == forwarded

    asyncio.run(go())


@pytest.mark.parametrize(("payload", "forwarded"), [({"units": "imperial"}, "imperial"), ({}, None)])
def test_atlas_ui_forwards_ptt_units_with_the_transcript(payload: Json, forwarded: str | None) -> None:
    from tests.test_ui_session import Rig as SessionRig
    from tests.test_ui_voice import Rig as VoiceRig

    async def go() -> None:
        s = SessionRig()
        desk = VoiceRig()
        s.backend.voice = desk.desk
        desk.core_reply = {"ok": True}
        await s.session.snapshot()
        await s.client(1, "ptt.start", payload)
        assert s.frames[-1]["payload"]["ok"] is True
        audio = b64encode(b"\x41\x42" * 1600).decode()
        for i in range(10):
            desk.clock.mono += 0.1
            await s.client(2 + i, "ptt.audio", {"chunk": i, "pcm": audio})
        await s.client(20, "ptt.stop", {})
        sent = [f for op, f in desk.core if op == "voice.input"]
        assert sent and sent[-1].get("units") == forwarded

    asyncio.run(go())


def test_a_bad_units_value_is_a_contract_violation_not_forwarded() -> None:
    from tests.test_ui_session import Rig

    async def go() -> None:
        s = Rig()
        await s.session.snapshot()
        await s.client(1, "text.input", {"text": "hi", "units": "kelvin"})
        assert not any(op == "text.input" for op, _ in s.backend.calls)

    asyncio.run(go())
