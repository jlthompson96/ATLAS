"""Plain weather questions are answered from mcp_weather's figures, in the device's units, without the model."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from atlas.core.control import EventHub, SameUserPeers
from atlas.core.fake_llm import ScriptedBackend, text_turn
from atlas.core.weather_route import match_weather_question, weather_reply
from atlas.ui_server.dev import build_core
from tests.test_curation import _active
from tests.ui_support import InstantExecutor

RESULT = {
    "location_label": "Home",
    "temp_c": 10.0,
    "feels_like_c": 8.9,
    "condition": "Clear",
    "high_c": 12.0,
    "low_c": 3.0,
    "wind_kph": 4.0,
}


@pytest.mark.parametrize(
    "text",
    [
        "whats the weather like",
        "What's the weather?",
        "What\u2019s the weather like today?",
        "how is the weather outside right now",
        "hows the weather at home",
        "Hey Atlas, what's the current temperature?",
        "tell me the weather please",
        "how cold is it outside?",
    ],
)
def test_matches_plain_questions(text: str) -> None:
    assert match_weather_question(text)


@pytest.mark.parametrize(
    "text",
    [
        "",
        "what's the weather in Paris",
        "what's the weather tomorrow",
        "what's the weather like this weekend",
        "what's the forecast",
        "what's the temperature of the Pi",
        "do I need a coat today",
        "what's the weather and what's on my calendar",
        "remember that I like cold weather",
        "how hot is it in the sun's core",
        "every morning tell me the weather",
        "what's the weather " + "now " * 60,
    ],
)
def test_leaves_everything_else_to_the_model(text: str) -> None:
    assert not match_weather_question(text)


def test_reply_leaves_out_what_is_missing() -> None:
    figures = {"units": "imperial", "temp": -0.2, "feels_like": None, "condition": "<b>", "high": None, "low": 1.0}
    assert weather_reply(figures, persona="plain") == "It is 0 degrees Fahrenheit at home."
    assert weather_reply({"units": "metric", "temp": None}, persona="plain") is None


class _Mcp:
    def __init__(self, reply: dict[str, Any]) -> None:
        self.reply = reply
        self.calls = 0

    async def call(self, op: str, **fields: Any) -> dict[str, Any]:
        self.calls += 1
        return self.reply


class _Recorder(EventHub):
    def __init__(self) -> None:
        super().__init__()
        self.chat: list[str] = []

    async def emit(self, type_: str, payload: Any) -> None:
        if type_ == "transcript.final" and payload.get("role") == "assistant":
            self.chat.append(payload["text"])
        await super().emit(type_, payload)


class _Asleep:
    """The desktop is asleep: any attempt to use the model is a failure here."""

    async def local_answer(self, text: str) -> str | None:
        return None

    async def ensure_ready(self, text: str) -> Any:
        raise AssertionError("a weather answer must not wake the desktop")


def _core(mcp: _Mcp | None, *, hooks: Any = None) -> tuple[Any, _Recorder, list[int]]:
    model: list[int] = []

    def responder(messages: Any, tools: Any, schema: Any) -> Any:
        model.append(1)
        return text_turn("From the model.")

    hub = _Recorder()
    core = build_core(
        peers=SameUserPeers(),
        executor=InstantExecutor(),
        backend=ScriptedBackend(responder=responder),
        hub=hub,
        demo_mail=False,
        text_hooks=hooks,
    )
    object.__setattr__(core.runtime.orchestrator.deps, "mcp", mcp)
    return core, hub, model


@pytest.mark.parametrize(
    ("units", "line"),
    [
        (
            "imperial",
            "It is 50 degrees Fahrenheit at home, clear, and feels like 48, sir. "
            "Today's high is 54 and the low is 37. The wind is 2 miles per hour.",
        ),
        (
            "metric",
            "It is 10 degrees Celsius at home, clear, and feels like 9, sir. "
            "Today's high is 12 and the low is 3. The wind is 4 kilometres per hour.",
        ),
    ],
)
def test_answer_uses_the_tool_and_the_units_without_the_model(units: str, line: str) -> None:
    mcp = _Mcp({"ok": True, "result": RESULT})
    core, hub, model = _core(mcp, hooks=_Asleep())
    asyncio.run(core.control._run_text("whats the weather like", units=units))
    assert hub.chat == [line]
    assert mcp.calls == 1 and model == []
    calls = [r for r in core.audit.records if r["kind"] == "tool_call"]
    assert [(r["tool"], r["result"]["status"], r["context"]) for r in calls] == [("mcp_weather", "ok", "interactive")]
    assert hub.model.state["state"] == "idle"


def test_a_failed_lookup_says_so_and_invents_nothing() -> None:
    core, hub, model = _core(_Mcp({"ok": False, "code": "NOT_AVAILABLE"}))
    asyncio.run(core.control._run_text("what's the weather", units="imperial"))
    assert hub.chat == ["The weather isn't available right now (NOT_AVAILABLE)."]
    assert model == []


def test_without_the_mcp_bridge_the_model_decides() -> None:
    core, hub, _ = _core(None)
    asyncio.run(core.control._run_text("what's the weather"))
    assert hub.chat == ["From the model."]


def test_an_approved_skill_for_the_same_words_wins(monkeypatch: pytest.MonkeyPatch) -> None:
    mcp = _Mcp({"ok": True, "result": RESULT})
    core, hub, _ = _core(mcp)
    _active(core.runtime.orchestrator.deps.skills, "check-weather", "what's the weather")
    asyncio.run(core.control._run_text("what's the weather"))
    assert hub.chat == ["From the model."]
