"""PORTFOLIO_LOCKED before the close (services.md 1.16.0, proposal 2026-12-14-portfolio-locked-alert)."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from typing import Any

import pytest

from atlas.core.control import PEER_OPS, _Refuse, check_alert
from atlas.integrations.market.calendar import EASTERN
from atlas.integrations.market.lock_alert import MESSAGE, LockedCloseWarner, lock_alert
from tests.core_support import validate_event


def et(y: int, mo: int, d: int, h: int, mi: int = 0) -> datetime:
    return datetime(y, mo, d, h, mi, tzinfo=EASTERN)


def ms(moment: datetime) -> int:
    return int(moment.astimezone(UTC).timestamp() * 1000)


@pytest.mark.parametrize(
    ("moment", "due"),
    [
        (et(2026, 12, 14, 15, 29), False),  # Monday, before the window
        (et(2026, 12, 14, 15, 30), True),  # 30 minutes before the close
        (et(2026, 12, 14, 15, 59), True),
        (et(2026, 12, 14, 16, 0), False),  # the close itself: too late to help
        (et(2026, 12, 14, 18, 0), False),
        (et(2026, 12, 12, 15, 45), False),  # Saturday
        (et(2026, 12, 25, 15, 45), False),  # Christmas: no session
        (et(2026, 12, 24, 12, 30), True),  # early close at 13:00
        (et(2026, 12, 24, 15, 45), False),  # already closed that day
    ],
)
def test_the_window_is_the_half_hour_before_that_days_close(moment: datetime, due: bool) -> None:
    assert (lock_alert(moment) is not None) is due


def test_the_alert_is_a_valid_event_core_accepts_from_atlas_market_only() -> None:
    alert = lock_alert(et(2026, 12, 14, 15, 45))
    assert alert == {
        "alert_id": "portfolio-locked-2026-12-14",
        "level": "warn",
        "code": "PORTFOLIO_LOCKED",
        "message": MESSAGE,
    }
    validate_event("alert", alert)
    assert check_alert("atlas-market", alert) == alert
    assert "alert.publish" in PEER_OPS["atlas-market"]
    for peer in ("atlas-google", "atlas-health", "atlas-panels", "atlas-discord"):
        with pytest.raises(_Refuse):
            check_alert(peer, alert)
    with pytest.raises(_Refuse):  # atlas-market may raise this code only
        check_alert("atlas-market", {**alert, "code": "MARKET_STALE"})


def test_the_message_carries_no_figures() -> None:
    assert not any(ch.isdigit() for ch in MESSAGE) and "$" not in MESSAGE


def test_the_alert_id_is_the_new_york_day_even_late_in_utc() -> None:
    alert = lock_alert(datetime(2026, 12, 14, 20, 45, tzinfo=UTC))  # 15:45 in New York
    assert alert is not None and alert["alert_id"] == "portfolio-locked-2026-12-14"


class Harness:
    def __init__(self, start: datetime, *, unlocked: bool = False, has_file: bool = True) -> None:
        self.now = ms(start)
        self.unlocked = unlocked
        self.has_file = has_file
        self.sent: list[dict[str, Any]] = []
        self.fail = 0
        self.warner = LockedCloseWarner(
            lambda: self.unlocked, lambda: self.has_file, self.publish, clock=lambda: self.now, sleep=self.sleep
        )

    async def publish(self, alert: dict[str, Any]) -> None:
        if self.fail:
            self.fail -= 1
            raise ConnectionError("core.sock down")
        self.sent.append(alert)

    async def sleep(self, seconds: float) -> None:
        self.now += int(seconds * 1000)

    def check(self) -> bool:
        return asyncio.run(self.warner.check())


def test_a_locked_portfolio_raises_the_alert_once_per_day() -> None:
    h = Harness(et(2026, 12, 14, 15, 40))
    assert h.check()
    h.now += 60_000
    assert not h.check()
    h.now = ms(et(2026, 12, 15, 15, 31))
    assert h.check()
    assert [a["alert_id"] for a in h.sent] == ["portfolio-locked-2026-12-14", "portfolio-locked-2026-12-15"]


def test_nothing_while_unlocked_or_without_a_portfolio_file() -> None:
    h = Harness(et(2026, 12, 14, 15, 40), unlocked=True)
    assert not h.check()
    h.unlocked, h.has_file = False, False
    assert not h.check()
    h.has_file = True  # locked again inside the window (a restart, say): now it is raised
    assert h.check() and len(h.sent) == 1


def test_a_failed_publish_is_retried_on_the_next_check(caplog: pytest.LogCaptureFixture) -> None:
    h = Harness(et(2026, 12, 14, 15, 40))
    h.fail = 1
    with pytest.raises(ConnectionError):
        h.check()
    assert h.check() and len(h.sent) == 1


def test_the_loop_survives_a_failed_publish(caplog: pytest.LogCaptureFixture) -> None:
    h = Harness(et(2026, 12, 14, 15, 28))  # the window opens two checks in
    h.fail = 1
    real_sleep = h.sleep

    async def sleep(seconds: float) -> None:
        if h.sent:
            raise asyncio.CancelledError
        await real_sleep(seconds)

    h.warner._sleep = sleep
    with caplog.at_level("ERROR"), pytest.raises(asyncio.CancelledError):
        asyncio.run(h.warner.run())
    assert [a["alert_id"] for a in h.sent] == ["portfolio-locked-2026-12-14"]
    assert "portfolio lock alert crashed: ConnectionError" in caplog.text
    assert "core.sock down" not in caplog.text


def test_the_mock_scenario_sends_what_atlas_market_sends() -> None:
    import json
    from pathlib import Path

    import atlas.ui_server.mock as mock

    scenario = json.loads((Path(mock.__file__).parent / "scenarios" / "portfolio_locked.json").read_text())
    (alert,) = [
        s["emit"]["payload"]
        for s in scenario["steps"]
        if s.get("emit", {}).get("type") == "alert" and s["emit"]["payload"]["code"] == "PORTFOLIO_LOCKED"
    ]
    assert alert == lock_alert(et(2026, 12, 14, 15, 45))
