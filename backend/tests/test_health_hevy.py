"""Hevy last-workout figures + get_hevy (services.md 1.13.0)."""

from __future__ import annotations

import json
from unittest.mock import patch

from atlas.core.health_figures import HealthFigures, check_health_figures
from atlas.core.registry import interactive_registry
from atlas.integrations.health.figures import fetch_hevy_last_workout
from tests.core_support import Harness


def test_check_health_figures_accepts_hevy_block() -> None:
    out = check_health_figures(
        {
            "as_of": 1,
            "hevy": {
                "source": "hevy",
                "last_title": "Push",
                "last_day": "2026-12-08",
                "exercise_count": 4,
                "set_count": 12,
            },
        }
    )
    assert out is not None
    assert out["hevy"]["last_title"] == "Push"
    assert out["hevy"]["set_count"] == 12


def test_fetch_hevy_last_workout_summary_only() -> None:
    payload = {
        "page": 1,
        "page_count": 1,
        "workouts": [
            {
                "id": "w1",
                "title": "Legs",
                "start_time": "2026-12-07T18:00:00Z",
                "end_time": "2026-12-07T19:00:00Z",
                "exercises": [
                    {"title": "Squat", "sets": [{"reps": 5}, {"reps": 5}], "notes": "secret"},
                    {"title": "RDL", "sets": [{"reps": 8}]},
                ],
            }
        ],
    }

    def fake_get(url: str, headers: dict[str, str], timeout: float = 20.0) -> bytes:
        assert "api.hevyapp.com" in url
        assert headers.get("api-key") == "test-key"
        return json.dumps(payload).encode()

    with patch("atlas.integrations.health.figures._https_get", side_effect=fake_get):
        out = fetch_hevy_last_workout("test-key")
    assert out["last_title"] == "Legs"
    assert out["last_day"] == "2026-12-07"
    assert out["exercise_count"] == 2
    assert out["set_count"] == 3
    assert out["duration_min"] == 60
    assert "notes" not in out
    assert "sets" not in out


def test_health_figures_store_keeps_hevy() -> None:
    store = HealthFigures()
    store.update({"as_of": 42, "hevy": {"source": "hevy", "last_title": "Pull"}})
    assert store.latest is not None
    assert store.latest["hevy"]["last_title"] == "Pull"


def test_interactive_registry_includes_get_hevy() -> None:
    names = interactive_registry(Harness().runtime.deps).names()
    assert "get_hevy" in names
