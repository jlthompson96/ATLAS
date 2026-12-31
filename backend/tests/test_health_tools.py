"""What get_withings / get_oura / get_hevy hand the planner (2026-12-11 review of a live chat).

Weight follows the asking device's units (events.v1 1.17.0); only figures ATLAS holds are named, so the model has
nothing to invent around; every value fits gen(), so a long or punctuated workout title can't break the tool.
"""

from __future__ import annotations

import asyncio
import json
import os
import time
from collections.abc import Iterator
from typing import Any

import pytest

from atlas.core.health_figures import HealthFigures
from atlas.core.taint import VariableStore
from atlas.core.tools import GetHevy, GetOura, GetWithings, McpWeather, RequestCtx, kg_to_lb
from atlas.integrations.health import figures
from atlas.policy.types import Context


def say(tool: Any, units: str = "metric") -> str:
    rc = RequestCtx(VariableStore(lambda: 0), Context.INTERACTIVE, "req-1", time.monotonic() + 30, None, units=units)  # type: ignore[arg-type]
    out = asyncio.run(tool.run({}, None, None, rc))
    return "".join(p.text for p in out.parts())


def health(**blocks: Any) -> HealthFigures:
    h = HealthFigures()
    h.update({"as_of": 1, **blocks})
    return h


# --- Withings ---------------------------------------------------------------------------------------------------


def test_withings_weight_in_kg_or_lb_with_its_day() -> None:
    h = health(withings={"weight_kg": 78.2, "weight_day": "2026-12-11", "source": "withings"})
    assert say(GetWithings(h)) == "withings: weight 78.2 kg, measured 2026-12-11"
    assert say(GetWithings(h), "imperial") == "withings: weight 172.4 lb, measured 2026-12-11"


def test_withings_names_no_other_measures() -> None:
    h = health(withings={"weight_kg": 78.2, "source": "withings"})
    text = say(GetWithings(h))
    assert text == "withings: weight 78.2 kg, measured unknown day"
    assert "groups" not in text and "heart" not in text and "fat" not in text
    assert "Weight is the only" in GetWithings.description


def test_withings_connected_without_a_weight() -> None:
    assert say(GetWithings(health(withings={"source": "withings"}))) == (
        "withings: connected, but no weight among the recent measures"
    )
    assert say(GetWithings(health())) == "withings: not connected or no recent figures"


def test_kg_to_lb() -> None:
    assert kg_to_lb(100) == pytest.approx(220.462)


# --- Oura -------------------------------------------------------------------------------------------------------


def test_oura_all_three_scores_fit() -> None:
    # Joined as key=value this was ~130 characters: over gen()'s 128, so the tool raised.
    block = {
        "sleep_score": 85,
        "sleep_day": "2026-12-11",
        "readiness_score": 90,
        "readiness_day": "2026-12-11",
        "activity_score": 72,
        "activity_day": "2026-12-10",
        "source": "oura",
    }
    assert say(GetOura(health(oura=block))) == (
        "oura: sleep score 85 (2026-12-11), readiness score 90 (2026-12-11), activity score 72 (2026-12-10); "
        "n/a means no score"
    )


def test_oura_missing_scores_are_na() -> None:
    assert say(GetOura(health(oura={"sleep_score": 80, "source": "oura"}))).startswith(
        "oura: sleep score 80 (unknown day), readiness score n/a (unknown day)"
    )


# --- Hevy -------------------------------------------------------------------------------------------------------


def test_hevy_summary() -> None:
    block = {
        "last_title": "Full Body 2",
        "last_day": "2026-12-09",
        "duration_min": 34,
        "exercise_count": 4,
        "set_count": 13,
        "source": "hevy",
    }
    assert say(GetHevy(health(hevy=block))) == (
        "hevy: last workout Full Body 2 on 2026-12-09, 34 minutes, 4 exercises, 13 sets; n/a means not recorded"
    )


def test_hevy_title_with_punctuation_or_80_characters_still_works() -> None:
    title = "Push & Pull!! " + "x" * 66  # 80 characters, two that gen() refuses
    block = {"last_title": title, "last_day": "2026-12-09", "source": "hevy"}
    text = say(GetHevy(health(hevy=block)))
    assert text.startswith("hevy: last workout Push Pull xxxx")
    assert "&" not in text and "!" not in text
    assert "n/a minutes, n/a exercises, n/a sets" in text


def test_hevy_without_a_workout() -> None:
    assert say(GetHevy(health(hevy={"source": "hevy"}))) == "hevy: not connected or no recent workout"


# --- weather: a missing field no longer breaks the tool ---------------------------------------------------------


def test_weather_missing_field_is_na() -> None:
    class Mcp:
        async def call(self, op: str, **fields: Any) -> dict[str, Any]:
            return {"ok": True, "result": {"location_label": "Home", "temp_c": 5.0, "condition": "Clear"}}

    assert say(McpWeather(Mcp())) == (  # type: ignore[arg-type]
        "weather at Home: 5.0 degrees Celsius (feels n/a), Clear, high n/a / low n/a, wind n/a kph"
    )


# --- the fetcher (atlas-health) -----------------------------------------------------------------------------------


@pytest.fixture
def new_york() -> Iterator[None]:
    old = os.environ.get("TZ")
    os.environ["TZ"] = "America/New_York"
    time.tzset()
    yield
    if old is None:
        del os.environ["TZ"]
    else:
        os.environ["TZ"] = old
    time.tzset()


def test_withings_fetch_keeps_the_newest_weight_and_its_local_day(
    monkeypatch: pytest.MonkeyPatch, new_york: None
) -> None:
    doc = {
        "status": 0,
        "body": {
            "measuregrps": [  # deliberately oldest first
                {"date": 1_796_900_000, "measures": [{"type": 1, "value": 80100, "unit": -3}]},
                {"date": 1_796_990_000, "measures": [{"type": 6, "value": 182, "unit": -1}]},  # fat %, no weight
                {"date": 1_796_947_600, "measures": [{"type": 1, "value": 7820, "unit": -2}]},
            ]
        },
    }
    monkeypatch.setattr(figures, "_https_post_form", lambda *a, **k: json.dumps(doc).encode())
    out = figures.fetch_withings_daily("token")
    assert out == {
        "source": "withings",
        "weight_kg": 78.2,
        "weight_day": "2026-12-10",
    }  # 00:06 UTC Dec 11 = 19:06 Dec 10 in New York


def test_hevy_day_is_local_not_utc(monkeypatch: pytest.MonkeyPatch, new_york: None) -> None:
    doc = {
        "workouts": [
            {
                "title": "Evening",
                "start_time": "2026-12-10T01:30:00+00:00",  # 8:30 pm on Dec 9 in New York
                "end_time": "2026-12-10T02:04:00+00:00",
                "exercises": [{"sets": [{}, {}]}],
            }
        ]
    }
    monkeypatch.setattr(figures, "_https_get", lambda *a, **k: json.dumps(doc).encode())
    out = figures.fetch_hevy_last_workout("key")
    assert out["last_day"] == "2026-12-09"
    assert out["duration_min"] == 34 and out["set_count"] == 2
