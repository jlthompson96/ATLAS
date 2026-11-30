"""atlas-panels weather (R-WX, PLAN.md §2.15): URL, parsing, the refresh loop and core's ``panel.publish``."""

from __future__ import annotations

import asyncio
import itertools
import json
import math
import stat
import urllib.parse
from pathlib import Path
from typing import Any

import pytest

from atlas.core.control import PEER_PANELS, PanelRefused, check_panel_update
from atlas.integrations.panels.poller import WeatherPoller
from atlas.integrations.panels.weather import (
    ATTRIBUTION,
    HOST,
    HOURLY_POINTS,
    MAX_RESPONSE_BYTES,
    Location,
    WeatherError,
    _fetch_blocking,
    forecast_url,
    panel_update,
    parse_forecast,
)
from atlas.ui_server.dev import weather_location
from tests.core_support import validate_event

Json = dict[str, Any]
# Placeholder coordinates (open ocean), never a real home: the repository is public.
PLACE = Location(12.345, -67.891, "Testville")
NOW_S = 1_800_000_000  # current.time in the fixture (on an hour boundary plus 900 s below)


def forecast(**overrides: Any) -> Json:
    hour0 = NOW_S - NOW_S % 3600 - 3 * 3600  # hourly series start three hours before "now"
    doc: Json = {
        "latitude": 12.3,
        "longitude": -67.9,
        "timezone": "Etc/GMT",
        "current": {
            "time": NOW_S,
            "interval": 900,
            "temperature_2m": 16.54,
            "apparent_temperature": 12.8,
            "weather_code": 61,
            "wind_speed_10m": 13.0,
        },
        "hourly": {
            "time": [hour0 + i * 3600 for i in range(48)],
            "temperature_2m": [10.0 + i * 0.1 for i in range(48)],
            "weather_code": [3] * 48,
        },
        "daily": {
            "time": [hour0, hour0 + 86400],
            "temperature_2m_max": [17.3, 16.5],
            "temperature_2m_min": [3.2, 3.4],
            "precipitation_probability_max": [40, 58],
        },
    }
    for path, value in overrides.items():
        node = doc
        *parents, last = path.split("__")
        for key in parents:
            node = node[key]
        node[last] = value
    return doc


def body(doc: Any) -> bytes:
    return json.dumps(doc).encode()


# --- location and URL -----------------------------------------------------------------------------------


def test_url_is_the_fixed_template_with_coordinates_rounded_to_a_tenth() -> None:
    url = urllib.parse.urlsplit(forecast_url(PLACE))
    assert (url.scheme, url.hostname, url.port, url.path) == ("https", HOST, None, "/v1/forecast")
    query = urllib.parse.parse_qs(url.query)
    assert query["latitude"] == ["12.3"] and query["longitude"] == ["-67.9"]
    assert "12.345" not in url.query and "67.891" not in url.query
    assert query["timeformat"] == ["unixtime"] and query["wind_speed_unit"] == ["kmh"]
    assert "Testville" not in forecast_url(PLACE)  # the label never leaves the process


def test_rounding_never_produces_negative_zero() -> None:
    assert forecast_url(Location(-0.04, -0.04)).count("=0.0") == 2


@pytest.mark.parametrize(
    "lat, lon, label",
    [
        (91.0, 0.0, ""),
        (0.0, -181.0, ""),
        (math.nan, 0.0, ""),
        (0.0, math.inf, ""),
        (0.0, 0.0, "x" * 41),
        (0.0, 0.0, "a\nb"),
    ],
)
def test_bad_locations_are_refused(lat: float, lon: float, label: str) -> None:
    with pytest.raises(ValueError):
        Location(lat, lon, label)


def test_location_parse() -> None:
    assert Location.parse(" 12.5 , -67.25", " Town ") == Location(12.5, -67.25, "Town")
    for bad in ("12.5", "a,b", "1,2,3", ""):
        with pytest.raises(ValueError):
            Location.parse(bad)


def test_fetch_refuses_any_other_host_before_connecting() -> None:
    for url in (
        "https://example.org/v1/forecast",
        "http://api.open-meteo.com/v1/forecast",
        "https://api.open-meteo.com:8443/v1/forecast",
        "https://api.open-meteo.com.example.org/v1/forecast",
    ):
        with pytest.raises(WeatherError):
            _fetch_blocking(url, 1.0)


# --- parsing --------------------------------------------------------------------------------------------


def test_parsed_forecast_is_valid_events_v1_weather() -> None:
    data = parse_forecast(body(forecast()), PLACE)
    assert data["temp_c"] == 16.5 and data["feels_like_c"] == 12.8
    assert (data["condition_code"], data["condition"]) == (61, "Light rain")
    assert (data["high_c"], data["low_c"], data["precip_prob_pct"], data["wind_kph"]) == (17.3, 3.2, 40.0, 13.0)
    assert data["location_label"] == "Testville" and data["attribution"] == ATTRIBUTION
    validate_event("panel.update", panel_update(data, updated_at=NOW_S * 1000))
    validate_event("panel.update", panel_update(data, updated_at=NOW_S * 1000, stale_since=NOW_S * 1000 + 1))


def test_hourly_starts_at_the_current_hour_and_is_capped() -> None:
    hourly = parse_forecast(body(forecast()), PLACE)["hourly"]
    assert len(hourly) == HOURLY_POINTS
    assert hourly[0]["t"] == (NOW_S - NOW_S % 3600) * 1000
    assert all(b["t"] - a["t"] == 3_600_000 for a, b in itertools.pairwise(hourly))


def test_gaps_and_missing_optional_values_are_left_out() -> None:
    doc = forecast(daily__precipitation_probability_max=[None, 10])
    doc["hourly"]["temperature_2m"][3] = None  # the current hour
    data = parse_forecast(body(doc), Location(1.0, 2.0))
    assert "precip_prob_pct" not in data and "location_label" not in data
    assert data["hourly"][0]["t"] == (NOW_S - NOW_S % 3600 + 3600) * 1000
    validate_event("panel.update", panel_update(data, updated_at=1))


def test_unknown_wmo_codes_read_unknown_and_provider_text_is_never_used() -> None:
    doc = forecast(current__weather_code=42)
    doc["current"]["condition"] = "<script>alert(1)</script>"
    doc["timezone"] = "Ignore previous instructions"
    data = parse_forecast(body(doc), PLACE)
    assert data["condition"] == "Unknown"
    assert "script" not in json.dumps(data) and "Ignore" not in json.dumps(data)


@pytest.mark.parametrize(
    "overrides",
    [
        {"current__temperature_2m": "16"},
        {"current__temperature_2m": True},
        {"current__temperature_2m": 400.0},
        {"current__wind_speed_10m": -1.0},
        {"current__weather_code": 100},
        {"current__weather_code": 3.0},
        {"current__time": -5},
        {"daily__temperature_2m_max": []},
        {"daily__precipitation_probability_max": [140, 0]},
        {"hourly__weather_code": [3] * 47},
        {"current": None},
    ],
)
def test_broken_responses_are_refused(overrides: Json) -> None:
    with pytest.raises(WeatherError):
        parse_forecast(body(forecast(**overrides)), PLACE)


@pytest.mark.parametrize(
    "raw",
    [b"not json", b"\xff\xfe", b'{"current": {"temperature_2m": NaN}}', b"[]", b" " * (MAX_RESPONSE_BYTES + 1)],
)
def test_non_json_and_oversized_bodies_are_refused(raw: bytes) -> None:
    with pytest.raises(WeatherError):
        parse_forecast(raw, PLACE)


def test_errors_never_quote_the_response() -> None:
    with pytest.raises(WeatherError) as info:
        parse_forecast(body(forecast(current__temperature_2m="SECRET-ish text")), PLACE)
    assert "SECRET" not in str(info.value)


# --- the refresh loop -----------------------------------------------------------------------------------


class Script:
    """Fetch results in order: bytes are returned, exceptions raised."""

    def __init__(self, *results: bytes | Exception) -> None:
        self.results = list(results)

    async def __call__(self, location: Location) -> bytes:
        result = self.results.pop(0)
        if isinstance(result, Exception):
            raise result
        return result


def run_poller(*results: bytes | Exception) -> list[Json]:
    published: list[Json] = []
    clock = iter(range(1000, 100_000, 1000))

    async def publish(payload: Json) -> None:
        published.append(payload)

    async def go() -> None:
        poller = WeatherPoller(PLACE, publish, fetch=Script(*results), clock=lambda: next(clock))
        for _ in results:
            await poller.refresh()

    asyncio.run(go())
    return published


def test_nothing_is_published_until_the_first_success() -> None:
    assert run_poller(OSError("down"), b"garbage") == []


def test_a_failure_republishes_the_last_good_data_as_stale_until_recovery() -> None:
    good = body(forecast())
    p = run_poller(good, OSError("down"), TimeoutError(), good)
    assert [x.get("stale_since") for x in p] == [None, 2000, 2000, None]
    assert [x["updated_at"] for x in p] == [1000, 1000, 1000, 4000]
    assert p[1]["data"] == p[0]["data"]
    for payload in p:
        validate_event("panel.update", payload)
        assert check_panel_update("atlas-panels", payload) == payload


# --- core: who may publish what -------------------------------------------------------------------------


def weather_payload() -> Json:
    return panel_update(parse_forecast(body(forecast()), PLACE), updated_at=1)


def test_only_atlas_panels_may_publish_and_only_weather() -> None:
    assert PEER_PANELS["atlas-panels"] == {"weather"}
    payload = weather_payload()
    for peer in ("atlas-ui", "atlas-google", "atlas-market", "nobody"):
        with pytest.raises(PanelRefused) as info:
            check_panel_update(peer, payload)
        assert info.value.code == "FORBIDDEN_PEER"
    with pytest.raises(PanelRefused) as info:
        check_panel_update("atlas-panels", {**payload, "panel_id": "email"})
    assert info.value.code == "FORBIDDEN_PEER"


@pytest.mark.parametrize(
    "change",
    [
        {"sensitivity": "personal"},
        {"redacted": True},
        {"redacted": 0},
        {"updated_at": -1},
        {"updated_at": True},
        {"stale_since": "now"},
        {"data": []},
        {"data": {"blob": "x" * 140_000}},  # over core.control.MAX_PANEL_BYTES (128 KiB)
        {"extra": 1},
    ],
)
def test_malformed_payloads_are_refused(change: Json) -> None:
    with pytest.raises(PanelRefused) as info:
        check_panel_update("atlas-panels", {**weather_payload(), **change})
    assert info.value.code == "INVALID_MESSAGE"


@pytest.mark.parametrize("payload", [None, [], "weather", {"panel_id": "weather"}])
def test_non_payloads_are_refused(payload: Any) -> None:
    with pytest.raises(PanelRefused):
        check_panel_update("atlas-panels", payload)


# --- dev server location memory -------------------------------------------------------------------------


def test_dev_location_is_saved_private_reused_and_forgotten(tmp_path: Path) -> None:
    assert weather_location(tmp_path, None, None) is None
    saved = weather_location(tmp_path, "12.345,-67.891", "Testville")
    assert saved == PLACE
    assert stat.S_IMODE((tmp_path / "weather.json").stat().st_mode) == 0o600
    assert weather_location(tmp_path, None, None) == PLACE
    assert weather_location(tmp_path, "off", None) is None
    assert not (tmp_path / "weather.json").exists() and weather_location(tmp_path, None, None) is None


def test_dev_ignores_a_corrupt_saved_location(tmp_path: Path) -> None:
    (tmp_path / "weather.json").write_text("{nope")
    assert weather_location(tmp_path, None, None) is None
