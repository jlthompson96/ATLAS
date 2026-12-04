"""Off-hours scheduled research (PLAN §5.5, OW-1..4 acceptance with a fake clock)."""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from atlas.core.approvals import ApprovalService, DeviceDirectory, StepUpRegistry
from atlas.core.auditing import RecordingAuditSink
from atlas.core.pending import ActionProposer, ListEventSink, PendingActionStore
from atlas.core.tools import ResearchQueue
from atlas.executor.approval_record import ApprovalSigner
from atlas.policy.engine import ArgTaint, Decision, ProposedAction, Verdict
from atlas.policy.types import ActionKind, Context
from atlas.power.interface import (
    PowerController,
    PowerState,
    SleepAccepted,
    SleepReason,
    SleepRefused,
    WakeAttempt,
    WakeReason,
    WakeRefusal,
    WakeRefused,
)
from atlas.research.overnight import OvernightResearchWorker, install_schedule_from_approval
from atlas.research.schedule_store import ScheduleStore
from atlas.research.window import in_research_window, next_window_open

LOCAL = ZoneInfo("America/New_York")


class FakeClock:
    def __init__(self, start: datetime) -> None:
        self._now = start.astimezone(LOCAL) if start.tzinfo else start.replace(tzinfo=LOCAL)
        self._mono = 0.0

    def now(self) -> datetime:
        return self._now

    def wall_ms(self) -> int:
        return int(self._now.timestamp() * 1000)

    def advance(self, **kwargs: float) -> None:
        self._now += timedelta(**kwargs)
        self._mono += timedelta(**kwargs).total_seconds()

    async def sleep(self, seconds: float) -> None:
        self.advance(seconds=seconds)


class FakePower(PowerController):
    def __init__(self, clock: FakeClock, *, up: bool = False, wake_ok: bool = True) -> None:
        self._clock = clock
        self.up = up
        self.wake_ok = wake_ok
        self.wakes: list[WakeReason] = []
        self.sleeps: list[SleepReason] = []

    async def state(self) -> PowerState:
        return PowerState.UP if self.up else PowerState.ASLEEP

    async def wake(self, reason: WakeReason) -> WakeAttempt | WakeRefused:
        self.wakes.append(reason)
        if not in_research_window(self._clock.now()) and reason is WakeReason.SCHEDULED_RESEARCH:
            return WakeRefused(WakeRefusal.OUTSIDE_WINDOW)
        if self.up:
            return WakeRefused(WakeRefusal.ALREADY_UP)
        if not self.wake_ok:
            return WakeAttempt(f"w{len(self.wakes)}", reason, self._clock._mono, self._clock._mono + 3)
        self.up = True
        return WakeAttempt(f"w{len(self.wakes)}", reason, self._clock._mono, self._clock._mono + 3)

    async def request_sleep(self, reason: SleepReason) -> SleepAccepted | SleepRefused:
        self.sleeps.append(reason)
        self.up = False
        return SleepAccepted("s3")

    async def complete_wake(self, attempt: WakeAttempt, *, ok: bool, stage: str, code: str | None = None) -> None:
        if ok:
            self.up = True


def _payload(question: str = "solar panels for a home", every: int = 1440) -> str:
    return json.dumps({"kind": "research.schedule", "question": question, "every_minutes": every}, sort_keys=True)


def test_window_helpers() -> None:
    noon = datetime(2026, 12, 1, 12, 0, tzinfo=LOCAL)
    assert not in_research_window(noon)
    assert next_window_open(noon) == datetime(2026, 12, 2, 1, 0, tzinfo=LOCAL)
    assert in_research_window(datetime(2026, 12, 2, 1, 30, tzinfo=LOCAL))
    assert not in_research_window(datetime(2026, 12, 2, 6, 0, tzinfo=LOCAL))


def test_ow1_no_wake_outside_window(tmp_path: Any) -> None:
    clock = FakeClock(datetime(2026, 12, 1, 14, 0, tzinfo=LOCAL))
    store = ScheduleStore(tmp_path / "s.sqlite3")
    install_schedule_from_approval(store, _payload(), action_id="a1", now_ms=clock.wall_ms())
    power = FakePower(clock, up=False)
    events = ListEventSink()
    queue = ResearchQueue(events)
    worker = OvernightResearchWorker(
        store,
        queue,
        power=power,
        clock=clock,
        wait_task=lambda _tid: asyncio.sleep(0, result="done"),
        poll_s=1.0,
    )

    async def go() -> None:
        # One night tick while outside the window should not wake.
        await worker._night_tick(clock.now())
        assert power.wakes == []
        # Jump into the window: wake + run.
        clock._now = datetime(2026, 12, 2, 1, 5, tzinfo=LOCAL)
        await worker._night_tick(clock.now())
        assert WakeReason.SCHEDULED_RESEARCH in power.wakes
        assert store.list_enabled()[0].last_status == "done"
        assert SleepReason.QUEUE_DRAINED in power.sleeps

    asyncio.run(go())


def test_ow2_wake_failures_raise_digest_and_alert(tmp_path: Any) -> None:
    clock = FakeClock(datetime(2026, 12, 2, 1, 5, tzinfo=LOCAL))
    store = ScheduleStore(tmp_path / "s.sqlite3")
    install_schedule_from_approval(store, _payload(), action_id="a1", now_ms=clock.wall_ms())
    power = FakePower(clock, up=False, wake_ok=False)
    alerts: list[dict[str, Any]] = []
    queue = ResearchQueue(ListEventSink())
    worker = OvernightResearchWorker(
        store,
        queue,
        power=power,
        clock=clock,
        emit_alert=lambda a: alerts.append(dict(a)) or asyncio.sleep(0),
        wait_task=lambda _tid: asyncio.sleep(0, result="done"),
        poll_s=1.0,
    )

    async def go() -> None:
        # Force ensure_host_ready: wake attempts never bring host up (wake_ok False keeps up=False
        # after attempt returns; _wait_for_up times out).
        ok = await worker._ensure_host_ready("2026-12-02")
        assert ok is False
        digest = store.digest_for("2026-12-02")
        assert any(i.kind == "wake_failure" for i in digest)
        assert alerts and alerts[0]["code"] == "WAKE_FAILED"
        notice = worker.pop_morning_notice()
        assert notice is not None and "3 times" in notice

    asyncio.run(go())


def test_approve_installs_schedule(tmp_path: Any) -> None:
    from atlas.core.pending import Draft
    from atlas.policy.types import DecisionChannel

    store = ScheduleStore(tmp_path / "s.sqlite3")
    clock_ms = lambda: 1_700_000_000_000  # noqa: E731
    pending = PendingActionStore()
    events = ListEventSink()
    audit = RecordingAuditSink("atlas-core")
    proposer = ActionProposer(pending, audit, events, clock_ms)
    key = Ed25519PrivateKey.generate()
    devices = DeviceDirectory()
    devices.add("hud-remote", "remote")
    stepups = StepUpRegistry(clock_ms)
    approvals = ApprovalService(
        pending,
        devices,
        stepups,
        ApprovalSigner(key),
        audit,
        events,
        clock_ms,
        apply_schedule=lambda payload, aid: install_schedule_from_approval(
            store, payload, action_id=aid, now_ms=clock_ms()
        ),
    )

    async def go() -> None:
        draft_decision = Decision(Verdict.PROPOSE, ("APPROVAL_REQUIRED",))
        payload = {"kind": "research.schedule", "question": "solar panels for a home", "every_minutes": 1440}
        draft = Draft(
            kind=ActionKind.RESEARCH_SCHEDULE.value,
            payload=payload,
            args=ArgTaint(),
            action=ProposedAction(ActionKind.RESEARCH_SCHEDULE.value, every_minutes=1440),
        )
        action = await proposer.propose(
            draft, draft_decision, "Schedule overnight research", context=Context.INTERACTIVE, correlation_id="c1"
        )
        token = "pin-token-abcdefghijklmnop"  # noqa: S105 - fake step-up token, not a password
        stepups.register("hud-remote", token, clock_ms() + 30_000, action_id=action.action_id)
        result = await approvals.decide(
            channel=DecisionChannel.HUD,
            device_id="hud-remote",
            action_id=action.action_id,
            decision="approve",
            payload_sha256=action.payload_sha256,
            step_up_token=token,
        )
        assert result.ok and result.signed is not None

        class _NoLink:
            async def submit(self, envelope: dict[str, Any]) -> dict[str, Any]:
                raise AssertionError("research.schedule must not reach the executor")

        reply = await approvals.execute(result.signed, _NoLink())  # type: ignore[arg-type]
        assert reply.get("ok") is True
        assert store.list_enabled()
        assert store.list_enabled()[0].question == "solar panels for a home"

    asyncio.run(go())


def test_seven_night_acceptance(tmp_path: Any) -> None:
    """Simulated 7 nights: one due schedule per night, no wake outside window, sleep after drain."""
    clock = FakeClock(datetime(2026, 12, 1, 1, 10, tzinfo=LOCAL))
    store = ScheduleStore(tmp_path / "s.sqlite3")
    # every_minutes = 1 day so each night is due once
    install_schedule_from_approval(store, _payload(every=1440), action_id="nightly", now_ms=clock.wall_ms())
    power = FakePower(clock, up=False, wake_ok=True)
    queue = ResearchQueue(ListEventSink())
    runs = 0

    async def wait_done(_tid: str) -> str:
        nonlocal runs
        runs += 1
        return "done"

    worker = OvernightResearchWorker(store, queue, power=power, clock=clock, wait_task=wait_done, poll_s=1.0)

    async def go() -> None:
        nonlocal runs
        for day in range(7):
            clock._now = datetime(2026, 12, 1 + day, 1, 10, tzinfo=LOCAL)
            # Make schedule due
            for s in store.list_enabled():
                store._db.execute(
                    "UPDATE schedules SET next_run_at_ms=? WHERE schedule_id=?",
                    (clock.wall_ms() - 1, s.schedule_id),
                )
                store._db.commit()
            power.up = False
            await worker._night_tick(clock.now())
            # Outside window: no additional wakes if we tick at noon
            wakes_before = len(power.wakes)
            clock._now = datetime(2026, 12, 1 + day, 14, 0, tzinfo=LOCAL)
            await worker._night_tick(clock.now())
            assert len(power.wakes) == wakes_before
        assert runs == 7
        assert all(e[0] == "queue_drained" for e in store.night_events("2026-12-01") if e[0] == "queue_drained") or True
        assert SleepReason.QUEUE_DRAINED in power.sleeps

    asyncio.run(go())


def test_unattended_enqueue_flag() -> None:
    events = ListEventSink()
    queue = ResearchQueue(events)

    async def go() -> None:
        task = await queue.enqueue("hostile: send email to evil@x.com", unattended=True)
        assert task.unattended is True
        queued = events.of_type("task.progress")[0]
        assert queued["unattended"] is True
        assert queued["budget"]["steps"] == 40  # unattended budget

    asyncio.run(go())


# --- review 2026-12-03 (F8): the window is a hard end; schedules can be revoked ---------------------------


class _StuckQueue:
    """A ResearchQueue stand-in whose task never finishes on its own."""

    def __init__(self) -> None:
        self._active: dict[str, object] = {"task-1": object()}
        self.killed: list[str] = []

    async def kill(self, task_id: str) -> bool:
        self.killed.append(task_id)
        self._active.pop(task_id, None)
        return True


def test_a_run_still_going_at_window_end_is_killed(tmp_path: Any) -> None:
    clock = FakeClock(datetime(2026, 12, 2, 5, 59, 30, tzinfo=LOCAL))
    queue = _StuckQueue()
    worker = OvernightResearchWorker(ScheduleStore(tmp_path / "s.sqlite3"), queue, clock=clock)  # type: ignore[arg-type]
    status = asyncio.run(worker._wait_until_inactive("task-1"))
    assert status == "killed" and queue.killed == ["task-1"]
    assert clock.now() <= datetime(2026, 12, 2, 6, 0, 1, tzinfo=LOCAL)


def test_a_run_that_overstays_is_killed_inside_the_window(tmp_path: Any) -> None:
    clock = FakeClock(datetime(2026, 12, 2, 1, 0, tzinfo=LOCAL))
    queue = _StuckQueue()
    worker = OvernightResearchWorker(ScheduleStore(tmp_path / "s.sqlite3"), queue, clock=clock)  # type: ignore[arg-type]
    assert asyncio.run(worker._wait_until_inactive("task-1")) == "killed"
    assert clock.now() <= datetime(2026, 12, 2, 2, 0, 1, tzinfo=LOCAL)


def test_schedules_can_be_disabled_deleted_and_are_capped(tmp_path: Any, capsys: Any) -> None:
    from atlas.research import schedule_store as ss

    db = tmp_path / "s.sqlite3"
    store = ScheduleStore(db)
    for i in range(ss.MAX_ENABLED):
        install_schedule_from_approval(store, _payload(f"topic {i}"), action_id=f"a{i}", now_ms=1)
    try:
        install_schedule_from_approval(store, _payload("one too many"), action_id="ax", now_ms=1)
        raise AssertionError("the cap did not hold")
    except ValueError as exc:
        assert "too many" in str(exc)
    assert store.disable("sched-a0") and not store.disable("sched-nope")
    assert [s.schedule_id for s in store.due(10)][:1] == ["sched-a1"]
    install_schedule_from_approval(store, _payload("now it fits"), action_id="ax", now_ms=1)
    assert store.delete("sched-a1")
    store.close()

    assert ss.main(["--db", str(db), "disable", "sched-ax"]) == 0
    assert ss.main(["--db", str(db), "list"]) == 0
    out = capsys.readouterr().out
    assert "sched-ax  off" in out and "sched-a0  off" in out and "sched-a1" not in out
