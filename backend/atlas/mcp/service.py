"""Tool dispatch behind ``mcp.sock`` (allowlisted names; local schemas only)."""

from __future__ import annotations

import json
import logging
import time
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

from atlas.integrations.panels.weather import WeatherError
from atlas.mcp.news_tool import TOOL_NAME as NEWS_TOOL
from atlas.mcp.news_tool import NewsError, call_news
from atlas.mcp.weather_tool import TOOL_NAME as WEATHER_TOOL
from atlas.mcp.weather_tool import call_weather
from atlas.tickers import valid_ticker

log = logging.getLogger("atlas.mcp.service")

WEATHER_PER_HOUR: Final = 6
SEARCH_PER_HOUR: Final = 6
NEWS_PER_HOUR: Final = 40  # one per ticker
SEARCH_TOOL: Final = "search.queue"
MAX_ARGS_BYTES: Final = 4_096
MAX_QUESTION: Final = 500


@dataclass(frozen=True)
class ToolInfo:
    name: str
    description: str


TOOLS: Final[tuple[ToolInfo, ...]] = (
    ToolInfo(WEATHER_TOOL, "Current home weather (Open-Meteo); structured ATLAS fields only."),
    ToolInfo(
        SEARCH_TOOL,
        "Enqueue a web research summary for the owner's question; does not return page text.",
    ),
    ToolInfo(NEWS_TOOL, "Recent headlines for one ticker, for a news job the owner approved; untrusted text."),
)


class RateBucket:
    def __init__(self, limit: int, window_s: float = 3600.0) -> None:
        self._limit = limit
        self._window = window_s
        self._hits: deque[float] = deque()

    def allow(self, now: float | None = None) -> bool:
        t = time.monotonic() if now is None else now
        while self._hits and t - self._hits[0] > self._window:
            self._hits.popleft()
        if len(self._hits) >= self._limit:
            return False
        self._hits.append(t)
        return True


class McpService:
    def __init__(self, *, weather_json: Path, allow: frozenset[str] | None = None) -> None:
        self._weather_json = weather_json
        names = {t.name for t in TOOLS}
        self._allow = allow if allow is not None else names
        self._weather_rate = RateBucket(WEATHER_PER_HOUR)
        self._search_rate = RateBucket(SEARCH_PER_HOUR)
        self._news_rate = RateBucket(NEWS_PER_HOUR)

    def list_tools(self) -> list[dict[str, str]]:
        return [{"name": t.name, "description": t.description} for t in TOOLS if t.name in self._allow]

    async def call_tool(self, name: str, args: dict[str, Any] | None) -> dict[str, Any]:
        if name not in self._allow or name not in {t.name for t in TOOLS}:
            return {"ok": False, "code": "UNKNOWN_TOOL"}
        args = args or {}
        raw = json.dumps(args, separators=(",", ":"), ensure_ascii=False)
        if len(raw.encode("utf-8")) > MAX_ARGS_BYTES:
            return {"ok": False, "code": "INVALID_ARGS", "message": "args too large"}
        if name == WEATHER_TOOL:
            if args:
                return {"ok": False, "code": "INVALID_ARGS", "message": "weather.get takes no args"}
            if not self._weather_rate.allow():
                return {"ok": False, "code": "RATE_LIMITED"}
            if not self._weather_json.is_file():
                return {"ok": False, "code": "NOT_AVAILABLE", "message": "home weather location not configured"}
            try:
                result = await call_weather(self._weather_json)
            except WeatherError:
                log.warning("weather.get failed (provider or location)")
                return {"ok": False, "code": "NOT_AVAILABLE", "message": "weather unavailable"}
            except OSError:
                log.warning("weather.get failed (I/O)")
                return {"ok": False, "code": "NOT_AVAILABLE", "message": "weather unavailable"}
            return {"ok": True, "result": result}
        if name == NEWS_TOOL:
            ticker = args.get("ticker")
            if set(args) != {"ticker"} or not isinstance(ticker, str) or not valid_ticker(ticker):
                return {"ok": False, "code": "INVALID_ARGS", "message": "one ticker required"}
            if not self._news_rate.allow():
                return {"ok": False, "code": "RATE_LIMITED"}
            try:
                return {"ok": True, "result": await call_news(ticker)}
            except NewsError as exc:
                log.warning("news.headlines failed: %s", exc)  # fixed text or an exception name, never the feed
                return {"ok": False, "code": "NOT_AVAILABLE", "message": "news unavailable"}
        if name == SEARCH_TOOL:
            question = args.get("question")
            if not isinstance(question, str) or not question.strip() or len(question) > MAX_QUESTION:
                return {"ok": False, "code": "INVALID_ARGS", "message": "question required"}
            if set(args) - {"question"}:
                return {"ok": False, "code": "INVALID_ARGS"}
            if not self._search_rate.allow():
                return {"ok": False, "code": "RATE_LIMITED"}
            # Core runs queue_research; we only acknowledge the enqueue intent.
            return {
                "ok": True,
                "result": {
                    "action": "queue_research",
                    "question": question.strip(),
                    "form": "summary",
                },
            }
        return {"ok": False, "code": "UNKNOWN_TOOL"}
