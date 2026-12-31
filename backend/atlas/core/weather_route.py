"""Deterministic answers to plain questions about the weather at home (2026-12-30).

The model sometimes answered "what's the weather like" without calling ``mcp_weather``: the figures, and their
unit, were then not real. A plainly worded question about the current weather at home is matched here, from the
user's own words only. atlas-core then runs ``mcp_weather`` through the same schema, policy decision and audit
record as a call the model made, and the reply is a fixed sentence built from the tool's figures.

The matcher is deliberately narrow: it must recognise the whole question. Another place, another day, a forecast or
advice ("do I need a coat") goes to the model as before.
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping
from typing import Any, Final

from atlas.integrations.panels.weather import WMO_CONDITIONS
from atlas.llm.interface import ToolCall

_WHERE_WHEN: Final = (
    r"(?:\s+(?:outside|out\s+there|here|at\s+home|at\s+my\s+(?:home|house|place)|right\s+now|now|currently|today))*"
)
_ASK: Final = r"(?:what\s+is|what's|whats|how\s+is|how's|hows|(?:tell|give|show)\s+me|check)"
_QUESTION: Final = re.compile(
    r"(?:(?:hey|hi|ok|okay)[\s,]+)?(?:atlas[\s,]+)?(?:(?:can|could)\s+you\s+)?"
    rf"(?:{_ASK}\s+(?:the\s+)?(?:current\s+)?(?:weather|temperature)(?:\s+(?:like|doing|looking(?:\s+like)?))?"
    rf"{_WHERE_WHEN}"
    r"|how\s+(?:hot|cold|warm)\s+is\s+it"
    rf"{_WHERE_WHEN})"
    r"(?:[\s,]+(?:please|atlas))*",
    re.IGNORECASE,
)
_CONDITIONS: Final = frozenset(WMO_CONDITIONS.values())
_MAX_LINE: Final = 120


def match_weather_question(text: str) -> bool:
    """True only when the whole line asks for the current weather at home."""
    line = " ".join(text.replace("\u2019", "'").split()).rstrip(" .?!")
    return 0 < len(line) <= _MAX_LINE and _QUESTION.fullmatch(line) is not None


def weather_call(call_id: str) -> ToolCall:
    return ToolCall(call_id, "mcp_weather", "{}")


def _whole(figures: Mapping[str, Any], key: str) -> str | None:
    value = figures.get(key)
    if not isinstance(value, (int, float)) or isinstance(value, bool) or not math.isfinite(value):
        return None
    return str(round(value))  # an int, so never "-0"


def weather_reply(figures: Mapping[str, Any], *, persona: str) -> str | None:
    """The spoken line from ``McpWeather``'s figures (already in the reply's unit); ``None`` without a temperature."""
    temp = _whole(figures, "temp")
    if temp is None:
        return None
    scale, speed = ("Fahrenheit", "miles") if figures.get("units") == "imperial" else ("Celsius", "kilometres")
    line = f"It is {temp} degrees {scale} at home"
    condition = figures.get("condition")
    if condition in _CONDITIONS:
        line += f", {str(condition).lower()}"
    if (feels := _whole(figures, "feels_like")) is not None and feels != temp:
        line += f", and feels like {feels}"
    line += ", sir." if persona == "jarvis" else "."
    high, low, wind = (_whole(figures, k) for k in ("high", "low", "wind"))
    if high is not None and low is not None:
        line += f" Today's high is {high} and the low is {low}."
    if wind is not None:
        line += f" The wind is {wind} {speed} per hour."
    return line
