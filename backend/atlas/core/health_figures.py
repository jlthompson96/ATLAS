"""Structured Withings / Oura / Hevy figures in atlas-core memory (services.md 1.13.0)."""

from __future__ import annotations

from typing import Any, Final

MAX_KEYS: Final = 32
VENDORS: Final = frozenset({"withings", "oura", "hevy"})


class HealthFiguresRefused(ValueError):
    pass


def _num(value: Any, lo: float, hi: float) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and lo <= value <= hi


def check_health_figures(payload: Any) -> dict[str, Any] | None:
    """``None`` clears; otherwise ``{as_of, withings?, oura?, hevy?}`` with bounded fields."""
    if payload is None:
        return None
    if not isinstance(payload, dict) or "as_of" not in payload:
        raise HealthFiguresRefused("shape")
    as_of = payload["as_of"]
    if not isinstance(as_of, int) or isinstance(as_of, bool) or as_of < 0:
        raise HealthFiguresRefused("as_of")
    out: dict[str, Any] = {"as_of": as_of}
    for vendor in ("withings", "oura", "hevy"):
        if vendor not in payload:
            continue
        block = payload[vendor]
        if block is None:
            continue
        if not isinstance(block, dict) or len(block) > MAX_KEYS:
            raise HealthFiguresRefused(vendor)
        cleaned: dict[str, Any] = {}
        for key, value in block.items():
            if not isinstance(key, str) or not key.isidentifier() or len(key) > 40:
                raise HealthFiguresRefused("key")
            if isinstance(value, str):
                if len(value) > 80 or not value.isprintable():
                    raise HealthFiguresRefused("str")
                cleaned[key] = value
            elif _num(value, -1e6, 1e6):
                cleaned[key] = float(value) if isinstance(value, float) else value
            elif isinstance(value, int) and not isinstance(value, bool) and -1_000_000 <= value <= 1_000_000:
                cleaned[key] = value
            else:
                raise HealthFiguresRefused("value")
        out[vendor] = cleaned
    return out


class HealthFigures:
    def __init__(self) -> None:
        self.latest: dict[str, Any] | None = None

    def update(self, payload: Any) -> None:
        self.latest = check_health_figures(payload)
