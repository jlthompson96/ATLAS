"""health.figures validation (services.md 1.12.0)."""

from __future__ import annotations

import pytest

from atlas.core.health_figures import HealthFigures, HealthFiguresRefused, check_health_figures


def test_check_health_figures_accepts_daily_blocks() -> None:
    payload = {
        "as_of": 1_700_000_000_000,
        "withings": {"weight_kg": 80.5, "source": "withings"},
        "oura": {"sleep_score": 85, "readiness_score": 90},
    }
    out = check_health_figures(payload)
    assert out is not None
    assert out["withings"]["weight_kg"] == 80.5
    assert out["oura"]["sleep_score"] == 85


def test_check_health_figures_rejects_prose() -> None:
    with pytest.raises(HealthFiguresRefused):
        check_health_figures({"as_of": 1, "withings": {"note": "x" * 200}})


def test_health_figures_store_update() -> None:
    store = HealthFigures()
    store.update({"as_of": 42, "oura": {"sleep_score": 70}})
    assert store.latest is not None
    assert store.latest["oura"]["sleep_score"] == 70
    store.update(None)
    assert store.latest is None
