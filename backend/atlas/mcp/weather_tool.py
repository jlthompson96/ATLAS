"""ATLAS-owned weather tool for atlas-mcp (Open-Meteo via egress; home lat/lon only)."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Final

from atlas.integrations.panels.weather import Location, WeatherError, fetch_forecast, parse_forecast

log = logging.getLogger("atlas.mcp.weather")

TOOL_NAME: Final = "weather.get"
MAX_RESULT_BYTES: Final = 4_096


def load_home(path: Path) -> Location:
    """``weather.json`` shape matches atlas-panels: ``{"lat","lon","label?"}``."""
    import json

    doc = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(doc, dict):
        raise WeatherError("weather.json: not an object")
    try:
        lat, lon = float(doc["lat"]), float(doc["lon"])
    except (KeyError, TypeError, ValueError) as exc:
        raise WeatherError("weather.json: lat/lon required") from exc
    label = doc.get("label") or ""
    if not isinstance(label, str):
        label = ""
    return Location(lat, lon, label)


def weather_summary(data: dict[str, Any]) -> dict[str, Any]:
    """Planner-facing fields only (ATLAS-owned strings; no hourly dump)."""
    out: dict[str, Any] = {
        "temp_c": data["temp_c"],
        "feels_like_c": data["feels_like_c"],
        "condition": data["condition"],
        "condition_code": data["condition_code"],
        "high_c": data["high_c"],
        "low_c": data["low_c"],
        "wind_kph": data["wind_kph"],
        "attribution": data["attribution"],
    }
    if "location_label" in data:
        out["location_label"] = data["location_label"]
    if "precip_prob_pct" in data:
        out["precip_prob_pct"] = data["precip_prob_pct"]
    return out


async def call_weather(home: Path) -> dict[str, Any]:
    location = load_home(home)
    body = await fetch_forecast(location)
    data = parse_forecast(body, location)
    return weather_summary(data)
