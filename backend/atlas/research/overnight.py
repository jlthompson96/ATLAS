"""Off-hours scheduled research worker (PLAN.md §5.5).

* Installs schedules only after HUD approval of ``research.schedule``.
* Inside ``research.window`` (default 01:00-06:00 local): wake with ``SCHEDULED_RESEARCH`` if needed,
  run due schedules serially as ``unattended`` ResearchQueue tasks, then ``QUEUE_DRAINED`` sleep.
* Wake failures: retry at +10 and +20 minutes; after three failures → critical local alert + digest
  entry (never email/Discord — those are writes).
* Outside the window: never wakes for research. On Mac with no hostd, wake is a no-op success while
  still respecting the window for when runs may start.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Final, Protocol

from atlas.core.tools import ResearchQueue
from atlas.power.interface import (
    PowerController,
    PowerState,
    SleepReason,
    WakeAttempt,
    WakeReason,
    WakeRefusal,
    WakeRefused,
)
from atlas.research.schedule_store import DigestItem, Schedule, ScheduleStore, local_date
from atlas.research.window import DEFAULT_RESEARCH_WINDOW, in_research_window, next_window_open, seconds_until

log = logging.getLogger("atlas.research.overnight")

WAKE_RETRY_OFFSETS_MIN: Final = (10, 20)  # after the first failure inside the window
MAX_RUN_S: Final = 3_600  # one unattended run, past its own 1,800 s budget, is killed after an hour


class _Clock(Protocol):
    def now(self) -> datetime: ...
    def wall_ms(self) -> int: ...
    async def sleep(self, seconds: float) -> None: ...


@dataclass
class SystemResearchClock:
    def now(self) -> datetime:
        return datetime.now().astimezone()

    def wall_ms(self) -> int:
        return int(self.now().timestamp() * 1000)

    async def sleep(self, seconds: float) -> None:
        await asyncio.sleep(seconds)


EmitAlert = Callable[[Mapping[str, Any]], Awaitable[None]]
EmitPanel = Callable[[Mapping[str, Any]], Awaitable[None]]


class OvernightResearchWorker:
    def __init__(
        self,
        store: ScheduleStore,
        queue: ResearchQueue,
        *,
        power: PowerController | None = None,
        clock: _Clock | None = None,
        window: tuple[int, int] = DEFAULT_RESEARCH_WINDOW,
        emit_alert: EmitAlert | None = None,
        emit_digest_panel: EmitPanel | None = None,
        jitter_s: float = 0.0,
        poll_s: float = 30.0,
        wait_task: Callable[[str], Awaitable[str]] | None = None,
    ) -> None:
        self._store = store
        self._queue = queue
        self._power = power
        self._clock: _Clock = clock or SystemResearchClock()
        self._window = window
        self._emit_alert = emit_alert
        self._emit_digest = emit_digest_panel
        self._jitter_s = max(0.0, jitter_s)
        self._poll_s = max(1.0, poll_s)
        self._wait_task = wait_task or self._wait_until_inactive
        self._busy = False
        self._last_night_key: str | None = None
        self._wake_failures = 0

    @property
    def busy(self) -> bool:
        return self._busy

    def install_approved(self, payload_canonical: str, *, action_id: str) -> Schedule:
        """Called when HUD Approve + PIN lands on a ``research.schedule`` payload."""
        return self._store.upsert_from_payload(
            payload_canonical, now_ms=self._clock.wall_ms(), schedule_id=f"sched-{action_id}"
        )

    def pop_morning_notice(self) -> str | None:
        """First interaction after failures: one spoken/local line; clears spoken_pending."""
        pending = self._store.pending_spoken()
        if not pending:
            return None
        self._store.clear_spoken()
        # Prefer wake failures; otherwise the first digest line.
        critical = next((i for i in pending if i.kind == "wake_failure"), pending[0])
        return critical.title

    async def run(self, stop: asyncio.Event) -> None:
        while not stop.is_set():
            now = self._clock.now()
            if in_research_window(now, self._window):
                await self._night_tick(now)
                try:
                    await asyncio.wait_for(stop.wait(), timeout=self._poll_s)
                    return
                except TimeoutError:
                    continue
            # Outside window: park until the next open (+ optional jitter once).
            target = next_window_open(now, self._window)
            delay = seconds_until(target, now) + self._jitter_s
            log.info("overnight research sleeping until %s (%.0fs)", target.isoformat(), delay)
            try:
                await asyncio.wait_for(stop.wait(), timeout=max(1.0, delay))
                return
            except TimeoutError:
                self._wake_failures = 0
                self._last_night_key = None

    async def _night_tick(self, now: datetime) -> None:
        night = local_date(now)
        due = self._store.due(self._clock.wall_ms())
        if not due:
            return
        if self._busy:
            return
        ready = await self._ensure_host_ready(night)
        if not ready:
            return
        self._busy = True
        try:
            for sched in due:
                if not in_research_window(self._clock.now(), self._window):
                    self._store.log_night(
                        night, "paused_window_end", {"schedule_id": sched.schedule_id}, self._clock.wall_ms()
                    )
                    break
                await self._run_one(sched, night)
            await self._after_drain(night)
        finally:
            self._busy = False

    async def _ensure_host_ready(self, night: str) -> bool:
        if self._power is None:
            # Mac --no-hostd: the LLM is local / already up; window gate is the policy control.
            return True
        state = await self._power.state()
        if state is PowerState.UP:
            return True
        while self._wake_failures < 3:
            if not in_research_window(self._clock.now(), self._window):
                return False
            result = await self._power.wake(WakeReason.SCHEDULED_RESEARCH)
            if isinstance(result, WakeRefused):
                if result.reason is WakeRefusal.ALREADY_UP:
                    return True
                if result.reason is WakeRefusal.OUTSIDE_WINDOW:
                    return False
                await self._record_wake_failure(night, result.reason.value)
                continue
            if await self._wait_for_up(result):
                self._wake_failures = 0
                return True
            await self._record_wake_failure(night, "wake_timeout")
        return False

    async def _wait_for_up(self, attempt: WakeAttempt) -> bool:
        power = self._power
        if power is None:
            return False
        # Poll until UP or the unattended deadline (120 s wall; tests inject fast sleep).
        # complete_wake lives on the concrete controller, not the PowerController contract.
        finish = getattr(power, "complete_wake", None)
        polls = max(1, int(attempt.deadline_monotonic - attempt.started_at_monotonic))
        for _ in range(polls):
            if await power.state() is PowerState.UP:
                if finish is not None:
                    await finish(attempt, ok=True, stage="model")
                return True
            if not in_research_window(self._clock.now(), self._window):
                break
            await self._clock.sleep(1.0)
        if finish is not None:
            await finish(attempt, ok=False, stage="link", code="WAKE_FAILED")
        return False

    async def _record_wake_failure(self, night: str, code: str) -> None:
        self._wake_failures += 1
        self._store.log_night(night, "wake_failed", {"code": code, "n": self._wake_failures}, self._clock.wall_ms())
        if self._wake_failures < 3:
            offset_min = WAKE_RETRY_OFFSETS_MIN[self._wake_failures - 1]
            log.warning("overnight wake failed (%s); retry in %d min", code, offset_min)
            await self._clock.sleep(offset_min * 60)
            return
        title = f"Overnight research did not run: host failed to wake 3 times ({code})"
        self._store.add_digest(night, DigestItem(kind="wake_failure", title=title, level="critical"))
        await self._publish_digest(night)
        if self._emit_alert is not None:
            import secrets

            await self._emit_alert(
                {
                    "alert_id": f"a{secrets.token_hex(4)}",
                    "level": "critical",
                    "code": "WAKE_FAILED",
                    "message": title[:200],
                }
            )
        log.error("%s", title)

    async def _run_one(self, sched: Schedule, night: str) -> None:
        self._store.log_night(night, "run_start", {"schedule_id": sched.schedule_id}, self._clock.wall_ms())
        task = await self._queue.enqueue(sched.question, unattended=True)
        status = await self._wait_task(task.task_id)
        self._store.mark_run(
            sched.schedule_id,
            now_ms=self._clock.wall_ms(),
            status=status,
            task_id=task.task_id,
            every_minutes=sched.every_minutes,
        )
        self._store.add_digest(
            night,
            DigestItem(
                kind="research",
                title=f"Research: {sched.question[:100]}",
                level="info" if status == "done" else "warn",
                ref=task.task_id,
            ),
        )
        self._store.log_night(
            night,
            "run_done",
            {"schedule_id": sched.schedule_id, "status": status, "task_id": task.task_id},
            self._clock.wall_ms(),
        )
        await self._publish_digest(night)

    async def _after_drain(self, night: str) -> None:
        self._store.log_night(night, "queue_drained", {}, self._clock.wall_ms())
        await self._publish_digest(night)
        if self._power is None:
            return
        answer = await self._power.request_sleep(SleepReason.QUEUE_DRAINED)
        self._store.log_night(
            night,
            "sleep_result",
            {
                "accepted": type(answer).__name__,
                "detail": getattr(answer, "reasons", getattr(answer, "sleep_state", None)),
            },
            self._clock.wall_ms(),
        )

    async def _publish_digest(self, night: str) -> None:
        if self._emit_digest is None:
            return
        payload = {
            "panel_id": "digest",
            "sensitivity": "personal",
            "redacted": False,
            "updated_at": self._clock.wall_ms(),
            "data": self._store.panel_payload(night),
        }
        await self._emit_digest(payload)

    async def _wait_until_inactive(self, task_id: str) -> str:
        """Poll ResearchQueue's active map until the worker finishes (Mac gateway path).

        The window is a hard end, not only a start gate: at its close (or after ``MAX_RUN_S``) the task is
        killed, its gateway token revoked, and the run recorded as ``killed`` (review F8)."""
        started = self._clock.now()
        while True:
            if task_id not in getattr(self._queue, "_active", {}):
                result = self._queue.store.for_task(task_id)
                return "done" if result is not None else "failed"
            overdue = (self._clock.now() - started).total_seconds() >= MAX_RUN_S
            if overdue or not in_research_window(self._clock.now(), self._window):
                await self._queue.kill(task_id)
                return "killed"
            await self._clock.sleep(1.0)


def install_schedule_from_approval(
    store: ScheduleStore, payload_canonical: str, *, action_id: str, now_ms: int
) -> Schedule:
    """Pure install helper for ApprovalService (no wake)."""
    return store.upsert_from_payload(payload_canonical, now_ms=now_ms, schedule_id=f"sched-{action_id}")
