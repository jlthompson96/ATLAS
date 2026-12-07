"""atlas-mcp weather tool and search enqueue ack (services.md 1.12.0)."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Coroutine
from pathlib import Path
from typing import Any

from atlas.mcp.service import SEARCH_TOOL, WEATHER_PER_HOUR, McpService
from atlas.mcp.weather_tool import weather_summary


def _run(coro: Coroutine[Any, Any, Any]) -> Any:
    return asyncio.run(coro)


def test_weather_summary_keeps_atlas_fields_only() -> None:
    data = {
        "temp_c": 12.3,
        "feels_like_c": 11.0,
        "condition": "Clear",
        "condition_code": 0,
        "high_c": 15.0,
        "low_c": 8.0,
        "wind_kph": 10.0,
        "attribution": "Weather data by Open-Meteo.com (CC BY 4.0)",
        "hourly": [{"t": 1, "temp_c": 1.0, "condition_code": 0}],
        "location_label": "Home",
    }
    out = weather_summary(data)
    assert "hourly" not in out
    assert out["temp_c"] == 12.3
    assert out["location_label"] == "Home"


def test_search_queue_never_returns_page_body(tmp_path: Path) -> None:
    weather = tmp_path / "weather.json"
    weather.write_text(json.dumps({"lat": 40.7, "lon": -74.0}), encoding="utf-8")
    svc = McpService(weather_json=weather)

    async def go() -> None:
        reply = await svc.call_tool(SEARCH_TOOL, {"question": "who won the game yesterday"})
        assert reply["ok"] is True
        result = reply["result"]
        assert result["action"] == "queue_research"
        assert result["form"] == "summary"
        assert "http" not in json.dumps(result).lower()
        assert "snippet" not in result

    _run(go())


def test_unknown_tool_refused(tmp_path: Path) -> None:
    weather = tmp_path / "weather.json"
    weather.write_text("{}", encoding="utf-8")
    svc = McpService(weather_json=weather)

    async def go() -> None:
        assert (await svc.call_tool("evil.tool", {}))["code"] == "UNKNOWN_TOOL"

    _run(go())


def test_weather_rate_limit(tmp_path: Path) -> None:
    weather = tmp_path / "weather.json"
    weather.write_text(json.dumps({"lat": 1.0, "lon": 2.0}), encoding="utf-8")
    svc = McpService(weather_json=weather)

    async def fake_weather(_path: Path) -> dict[str, float | str]:
        return {
            "temp_c": 1.0,
            "feels_like_c": 1.0,
            "condition": "Clear",
            "condition_code": 0,
            "high_c": 2.0,
            "low_c": 0.0,
            "wind_kph": 1.0,
            "attribution": "x",
        }

    import atlas.mcp.service as mod

    orig = mod.call_weather
    mod.call_weather = fake_weather  # type: ignore[assignment]
    try:

        async def go() -> None:
            for _ in range(WEATHER_PER_HOUR):
                assert (await svc.call_tool("weather.get", {}))["ok"] is True
            assert (await svc.call_tool("weather.get", {}))["code"] == "RATE_LIMITED"

        _run(go())
    finally:
        mod.call_weather = orig  # type: ignore[assignment]


def test_tool_types_include_mcp_and_health() -> None:
    from atlas.core.tools import all_tool_types

    names = {cls.name for cls in all_tool_types()}
    assert {"mcp_weather", "mcp_search", "get_withings", "get_oura"} <= names
