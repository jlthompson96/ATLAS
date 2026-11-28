"""The weather panel from Open-Meteo (R-WX, PLAN.md §2.15; events.v1 ``WeatherData``).

- One fixed URL template; the only host is ``api.open-meteo.com`` (the ``atlas-panels`` egress row, services.md).
- Coordinates are rounded to one decimal place (about 11 km, D18) before they leave the process.
- The response is untrusted input: read under a size cap, parsed strictly, and only numbers are taken from it.
  Every string on the panel (condition, label, attribution) is ATLAS's own text, never the provider's.
- No key, no account, nothing written to disk: results live in RAM only (``WeatherPoller``).
"""

from __future__ import annotations

import asyncio
import json
import math
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Any, Final

HOST: Final = "api.open-meteo.com"
ATTRIBUTION: Final = "Weather data by Open-Meteo.com (CC BY 4.0)"
MAX_RESPONSE_BYTES: Final = 256 * 1024
FETCH_TIMEOUT_S: Final = 15.0
HOURLY_POINTS: Final = 12
LABEL_MAX: Final = 40
#: Plausible surface values; anything outside is a broken response, not weather.
TEMP_RANGE_C: Final = (-90.0, 60.0)
WIND_MAX_KPH: Final = 500.0

#: WMO weather interpretation codes as Open-Meteo documents them. Unknown codes read "Unknown".
WMO_CONDITIONS: Final[dict[int, str]] = {
    0: "Clear",
    1: "Mainly clear",
    2: "Partly cloudy",
    3: "Overcast",
    45: "Fog",
    48: "Freezing fog",
    51: "Light drizzle",
    53: "Drizzle",
    55: "Heavy drizzle",
    56: "Light freezing drizzle",
    57: "Freezing drizzle",
    61: "Light rain",
    63: "Rain",
    65: "Heavy rain",
    66: "Light freezing rain",
    67: "Freezing rain",
    71: "Light snow",
    73: "Snow",
    75: "Heavy snow",
    77: "Snow grains",
    80: "Light showers",
    81: "Showers",
    82: "Violent showers",
    85: "Light snow showers",
    86: "Snow showers",
    95: "Thunderstorm",
    96: "Thunderstorm, hail",
    99: "Thunderstorm, heavy hail",
}


class WeatherError(ValueError):
    """The provider's response is unusable. The message never quotes the response."""


@dataclass(frozen=True)
class Location:
    """Where the forecast is for. Only the rounded coordinates are ever sent."""

    lat: float
    lon: float
    label: str = ""

    def __post_init__(self) -> None:
        if not (math.isfinite(self.lat) and -90.0 <= self.lat <= 90.0):
            raise ValueError("latitude must be between -90 and 90")
        if not (math.isfinite(self.lon) and -180.0 <= self.lon <= 180.0):
            raise ValueError("longitude must be between -180 and 180")
        if len(self.label) > LABEL_MAX or not self.label.isprintable():
            raise ValueError(f"label must be printable and at most {LABEL_MAX} characters")

    @property
    def rounded(self) -> tuple[float, float]:
        return round(self.lat, 1) + 0.0, round(self.lon, 1) + 0.0  # + 0.0 turns -0.0 into 0.0

    @classmethod
    def parse(cls, text: str, label: str = "") -> Location:
        """``"LAT,LON"``, e.g. ``"12.3,-67.9"`` (placeholder coordinates)."""
        parts = text.split(",")
        if len(parts) != 2:
            raise ValueError("expected LAT,LON")
        try:
            lat, lon = float(parts[0]), float(parts[1])
        except ValueError:
            raise ValueError("expected LAT,LON as numbers") from None
        return cls(lat, lon, label.strip())


def forecast_url(location: Location) -> str:
    """The one URL atlas-panels fetches. Only the rounded coordinates vary."""
    lat, lon = location.rounded
    query = urllib.parse.urlencode(
        {
            "latitude": f"{lat:.1f}",
            "longitude": f"{lon:.1f}",
            "current": "temperature_2m,apparent_temperature,weather_code,wind_speed_10m",
            "hourly": "temperature_2m,weather_code",
            "daily": "temperature_2m_max,temperature_2m_min,precipitation_probability_max",
            "timezone": "auto",
            "forecast_days": "2",
            "timeformat": "unixtime",
            "wind_speed_unit": "kmh",
        },
        safe=",",
    )
    return f"https://{HOST}/v1/forecast?{query}"


def condition_text(code: int) -> str:
    return WMO_CONDITIONS.get(code, "Unknown")


# --- parsing -------------------------------------------------------------------------------------------


def _num(value: Any, what: str, lo: float, hi: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise WeatherError(f"{what}: not a number")
    if not lo <= value <= hi:
        raise WeatherError(f"{what}: out of range")
    return round(float(value), 1)


def _code(value: Any, what: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 99:
        raise WeatherError(f"{what}: not a WMO code")
    return value


def _epoch_s(value: Any, what: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value < 2**40:
        raise WeatherError(f"{what}: not a unix time")
    return value


def _obj(parent: Any, key: str) -> dict[str, Any]:
    value = parent.get(key) if isinstance(parent, dict) else None
    if not isinstance(value, dict):
        raise WeatherError(f"{key}: missing")
    return value


def _list(parent: dict[str, Any], key: str, owner: str) -> list[Any]:
    value = parent.get(key)
    if not isinstance(value, list) or not value or len(value) > 400:
        raise WeatherError(f"{owner}.{key}: missing")
    return value


def parse_forecast(body: bytes, location: Location) -> dict[str, Any]:
    """Open-Meteo's JSON to an events.v1 ``WeatherData`` object. Raises ``WeatherError``."""
    if len(body) > MAX_RESPONSE_BYTES:
        raise WeatherError("response too large")
    try:
        doc = json.loads(body.decode("utf-8"), parse_constant=_reject_constant)
    except (UnicodeDecodeError, ValueError):
        raise WeatherError("response is not JSON") from None
    t_lo, t_hi = TEMP_RANGE_C

    current = _obj(doc, "current")
    now_s = _epoch_s(current.get("time"), "current.time")
    code = _code(current.get("weather_code"), "current.weather_code")
    data: dict[str, Any] = {}
    if location.label:
        data["location_label"] = location.label
    data["temp_c"] = _num(current.get("temperature_2m"), "current.temperature_2m", t_lo, t_hi)
    data["feels_like_c"] = _num(current.get("apparent_temperature"), "current.apparent_temperature", t_lo, t_hi)
    data["condition_code"] = code
    data["condition"] = condition_text(code)

    daily = _obj(doc, "daily")
    data["high_c"] = _num(_list(daily, "temperature_2m_max", "daily")[0], "daily.max", t_lo, t_hi)
    data["low_c"] = _num(_list(daily, "temperature_2m_min", "daily")[0], "daily.min", t_lo, t_hi)
    precip = daily.get("precipitation_probability_max")
    if isinstance(precip, list) and precip and precip[0] is not None:  # absent where the model has no estimate
        data["precip_prob_pct"] = _num(precip[0], "daily.precipitation_probability_max", 0.0, 100.0)
    data["wind_kph"] = _num(current.get("wind_speed_10m"), "current.wind_speed_10m", 0.0, WIND_MAX_KPH)

    hourly = _obj(doc, "hourly")
    times = _list(hourly, "time", "hourly")
    temps = _list(hourly, "temperature_2m", "hourly")
    codes = _list(hourly, "weather_code", "hourly")
    if not len(times) == len(temps) == len(codes):
        raise WeatherError("hourly: series differ in length")
    hour_start = now_s - now_s % 3600
    points = []
    for t, temp, hcode in zip(times, temps, codes, strict=True):
        ts = _epoch_s(t, "hourly.time")
        if ts < hour_start or temp is None or hcode is None:
            continue
        points.append(
            {
                "t": ts * 1000,
                "temp_c": _num(temp, "hourly.temperature_2m", t_lo, t_hi),
                "condition_code": _code(hcode, "hourly.weather_code"),
            }
        )
        if len(points) == HOURLY_POINTS:
            break
    if points:
        data["hourly"] = points

    data["attribution"] = ATTRIBUTION
    return data


def _reject_constant(name: str) -> Any:
    raise ValueError(name)  # NaN / Infinity are not JSON


def panel_update(data: dict[str, Any], *, updated_at: int, stale_since: int | None = None) -> dict[str, Any]:
    """The ``panel.update`` payload. Weather is fixed ``public`` and never redacted (events.v1)."""
    payload: dict[str, Any] = {
        "panel_id": "weather",
        "sensitivity": "public",
        "redacted": False,
        "updated_at": updated_at,
        "data": data,
    }
    if stale_since is not None:
        payload["stale_since"] = stale_since
    return payload


# --- fetching ------------------------------------------------------------------------------------------


def _fetch_blocking(url: str, timeout: float) -> bytes:
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme != "https" or parsed.hostname != HOST or parsed.port is not None:
        raise WeatherError("refusing a URL outside the allowlist")
    # On the Pi, HTTPS_PROXY (the per-caller atlas-egress port) is honoured by urllib's default handlers; the
    # egress proxy enforces the host allowlist again. Redirects are not followed: a redirect is a failed fetch.
    opener = urllib.request.build_opener(_NoRedirect)
    headers = {"User-Agent": "atlas-panels", "Accept": "application/json"}
    request = urllib.request.Request(url, headers=headers)  # noqa: S310 (scheme and host checked above)
    with opener.open(request, timeout=timeout) as resp:
        if resp.status != 200:
            raise WeatherError(f"HTTP {resp.status}")
        body: bytes = resp.read(MAX_RESPONSE_BYTES + 1)
    if len(body) > MAX_RESPONSE_BYTES:
        raise WeatherError("response too large")
    return body


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


async def fetch_forecast(location: Location) -> bytes:
    return await asyncio.to_thread(_fetch_blocking, forecast_url(location), FETCH_TIMEOUT_S)
