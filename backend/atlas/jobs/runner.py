"""Run due user jobs (proposal 2026-12-29-jobs).

Reminders post a HUD notice and never wake the desktop. News jobs (``atlas.jobs.news``) propose a Discord post and
never wake it either. Briefings use the unattended planner.
Wake retries follow overnight research: first failure, then +10 min, then +20 min; three
failures post a short couldn't-run notice. The 01:00-06:00 research window does not apply:
a weekday 08:00 briefing runs at 08:00. Wake reason is ``interactive`` because
``scheduled_research`` is refused outside that window, and the PowerController contract is
unchanged.
"""

from __future__ import annotations

import asyncio
import logging
import secrets
from collections.abc import Awaitable, Callable
from datetime import datetime
from typing import Any, Final, Protocol

from atlas.core.orchestrator import Orchestrator
from atlas.core.prompt import PromptPart, TrustedText
from atlas.core.taint import VariableStore
from atlas.jobs.news import NewsPoster
from atlas.jobs.schedule import GRACE_MS, next_run_at, skip_missed_recurring, to_ms
from atlas.jobs.store import Job, JobStore
from atlas.memory.skills import SkillStore
from atlas.policy.types import Context
from atlas.power.interface import PowerController, PowerState, WakeAttempt, WakeReason, WakeRefusal, WakeRefused

log = logging.getLogger("atlas.jobs")

WAKE_RETRY_OFFSETS_MIN: Final = (10, 20)
POLL_S: Final = 15.0
COULD_NOT_RUN: Final = "Couldn't run the scheduled job."


class _Clock(Protocol):
    def now(self) -> datetime: ...
    def wall_ms(self) -> int: ...
    async def sleep(self, seconds: float) -> None: ...


class SystemJobClock:
    def now(self) -> datetime:
        return datetime.now().astimezone()

    def wall_ms(self) -> int:
        return int(self.now().timestamp() * 1000)

    async def sleep(self, seconds: float) -> None:
        await asyncio.sleep(seconds)


Emit = Callable[[str, dict[str, Any]], Awaitable[None]]
ReplyText = Callable[[tuple[PromptPart, ...]], str]


class JobRunner:
    def __init__(
        self,
        store: JobStore,
        *,
        orchestrator: Orchestrator,
        variable_store: VariableStore,
        skills: SkillStore,
        emit: Emit,
        reply_text: ReplyText,
        power: PowerController | None = None,
        clock: _Clock | None = None,
        busy: Callable[[], bool] | None = None,
        hold: Callable[[bool], None] | None = None,
        poll_s: float = POLL_S,
        units: Callable[[], str] = lambda: "metric",
        news: NewsPoster | None = None,
    ) -> None:
        self._store = store
        self._news = news
        self._orchestrator = orchestrator
        self._vars = variable_store
        self._skills = skills
        self._emit = emit
        self._reply_text = reply_text
        self._power = power
        self._clock: _Clock = clock or SystemJobClock()
        self._busy = busy or (lambda: False)
        self._hold = hold
        self._units = units  # the last unit a HUD sent; a job has no HUD of its own
        self._poll_s = max(0.01, poll_s)
        self._running = False
        self._wake_failures = 0

    async def run(self, stop: asyncio.Event) -> None:
        await self.catch_up()
        while not stop.is_set():
            try:
                await self.tick()
            except Exception as exc:
                log.error("jobs: tick failed: %s", type(exc).__name__)
            try:
                await asyncio.wait_for(stop.wait(), timeout=self._poll_s)
                return
            except TimeoutError:
                continue

    async def catch_up(self) -> None:
        now_ms = self._clock.wall_ms()
        missed = self._store.catch_up(now_ms)
        for job in missed:
            await self._notice(job, "missed", "warn", f"Missed reminder: {job.prompt}"[:200])
        now = self._clock.now()
        jobs, _ = self._store.list_jobs()
        skipped = 0
        for job in jobs:
            if job.status != "active" or job.recurrence == "once":
                continue
            due = datetime.fromtimestamp(job.next_run_at_ms / 1000, tz=now.tzinfo)
            if due <= now:
                nxt = skip_missed_recurring(
                    now,
                    due,
                    recurrence=job.recurrence,
                    hour=job.hour,
                    minute=job.minute,
                    weekday=job.weekday,
                )
                self._store.mark_run(
                    job.job_id,
                    now_ms=now_ms,
                    status="skipped",
                    result=f"Missed {due:%A %H:%M} while ATLAS was off.",  # the Jobs tab shows this
                    next_run_at_ms=to_ms(nxt),
                    done=False,
                )
                skipped += 1
                await self._emit("job.notice", self._notice_payload(job, "missed", "warn", f"Missed: {job.prompt}"))
        if skipped:
            # At startup no HUD is connected yet, so the notices above are often lost. The alert is in the snapshot
            # a HUD gets when it connects. One for all of them, so they cannot push other alerts out.
            await self._alert("JOB_FAILED", "A repeating job was missed while ATLAS was off. See Settings, Jobs.")

    async def tick(self) -> None:
        if self._running or self._busy():
            return
        now_ms = self._clock.wall_ms()
        due = self._store.due(now_ms)
        if not due:
            return
        job = due[0]
        if job.recurrence == "once" and job.next_run_at_ms + GRACE_MS < now_ms:
            await self.catch_up()
            return
        self._running = True
        try:
            await self._run_one(job)
        finally:
            self._running = False

    async def _run_one(self, job: Job) -> None:
        if job.needs_model:
            ready = await self._ensure_host_ready(job)
            if not ready:
                return
            live = self._store.get(job.job_id)
            if live is None or live.status != "active":
                return
            job = live
            if self._busy():
                return
            if self._hold is not None:
                self._hold(True)
            try:
                text = await self._run_briefing(job)
            finally:
                if self._hold is not None:
                    self._hold(False)
            level = "info" if text else "warn"
            body = text or COULD_NOT_RUN
        elif job.kind == "news":
            if self._news is None:
                level, body = "warn", COULD_NOT_RUN
            else:
                outcome = await self._news.run(
                    job, now=self._clock.now(), still_wanted=lambda: self._store.get(job.job_id) == job
                )
                if outcome is None:
                    return  # paused, edited or deleted while the feeds were read
                level, body = "info" if outcome.ok else "warn", outcome.text
        else:
            body = job.prompt
            level = "info"
        now = self._clock.now()
        now_ms = self._clock.wall_ms()
        done = job.recurrence == "once"
        nxt = None
        if not done:
            nxt_dt = next_run_at(
                now,
                recurrence=job.recurrence,
                hour=job.hour,
                minute=job.minute,
                weekday=job.weekday,
                after_run=True,
            )
            nxt = to_ms(nxt_dt)
        self._store.mark_run(
            job.job_id,
            now_ms=now_ms,
            status="ok" if level == "info" else "failed",
            result=body,
            next_run_at_ms=nxt,
            done=done,
        )
        await self._notice(job, job.kind, level, body[:200])

    async def _run_briefing(self, job: Job) -> str:
        skill = None
        if job.skill_id and job.skill_id.startswith("skill:row/"):
            digits = job.skill_id.removeprefix("skill:row/")
            if digits.isdigit():
                found = self._skills.get(int(digits))
                if found is not None and found.status == "active":
                    skill = found
        outcome = await self._orchestrator.handle(
            job.prompt,
            store=self._vars,
            context=Context.UNATTENDED,
            attached_skill=skill,
            units=self._units(),
        )
        if outcome.reply:
            return self._reply_text(outcome.reply)[:200]
        return ""

    async def _ensure_host_ready(self, job: Job) -> bool:
        if self._power is None:
            return True
        self._wake_failures = 0
        state = await self._power.state()
        if state is PowerState.UP:
            return True
        while self._wake_failures < 3:
            live = self._store.get(job.job_id)
            if live is None or live.status != "active":
                return False
            result = await self._power.wake(WakeReason.INTERACTIVE)
            if isinstance(result, WakeRefused):
                if result.reason is WakeRefusal.ALREADY_UP:
                    return True
                await self._record_wake_failure(job)
                continue
            if await self._wait_for_up(result):
                return True
            await self._record_wake_failure(job)
        return False

    async def _wait_for_up(self, attempt: WakeAttempt) -> bool:
        power = self._power
        if power is None:
            return False
        finish = getattr(power, "complete_wake", None)
        polls = max(1, int(attempt.deadline_monotonic - attempt.started_at_monotonic))
        for _ in range(min(polls, 120)):
            if await power.state() is PowerState.UP:
                if finish is not None:
                    await finish(attempt, ok=True, stage="model")
                return True
            await self._clock.sleep(1.0)
        if finish is not None:
            await finish(attempt, ok=False, stage="link", code="WAKE_FAILED")
        return False

    async def _record_wake_failure(self, job: Job) -> None:
        self._wake_failures += 1
        if self._wake_failures < 3:
            offset_min = WAKE_RETRY_OFFSETS_MIN[self._wake_failures - 1]
            log.warning("jobs: wake failed; retry in %d min", offset_min)
            await self._clock.sleep(offset_min * 60)
            return
        log.error("jobs: host failed to wake 3 times")
        target = self._store.get(job.job_id)
        if target is not None and target.status == "active":
            now_ms = self._clock.wall_ms()
            now = self._clock.now()
            done = target.recurrence == "once"
            nxt = None
            if not done:
                nxt = to_ms(
                    next_run_at(
                        now,
                        recurrence=target.recurrence,
                        hour=target.hour,
                        minute=target.minute,
                        weekday=target.weekday,
                        after_run=True,
                    )
                )
            self._store.mark_run(
                target.job_id,
                now_ms=now_ms,
                status="wake_failed",
                result=COULD_NOT_RUN,
                next_run_at_ms=nxt,
                done=done,
            )
            await self._notice(target, "failed", "warn", COULD_NOT_RUN)

    async def _notice(self, job: Job, kind: str, level: str, text: str) -> None:
        await self._emit("job.notice", self._notice_payload(job, kind, level, text))
        code = "JOB_FAILED" if kind in ("failed", "missed") or level == "warn" else "JOB_DUE"
        await self._alert(code, "A scheduled job could not run." if code == "JOB_FAILED" else "A scheduled job ran.")

    @staticmethod
    def _notice_payload(job: Job, kind: str, level: str, text: str) -> dict[str, Any]:
        return {"job_id": job.resource_id, "kind": kind, "level": level, "text": text[:200]}

    async def _alert(self, code: str, message: str) -> None:
        """Alerts stay in the snapshot, so they carry no job text."""
        await self._emit(
            "alert",
            {
                "alert_id": f"j{secrets.token_hex(4)}",
                "level": "warn" if code == "JOB_FAILED" else "info",
                "code": code,
                "message": message,
            },
        )


def reply_plain(parts: tuple[PromptPart, ...]) -> str:
    bits: list[str] = []
    for part in parts:
        if isinstance(part, TrustedText):
            bits.append(part.text)
    return "".join(bits).strip()
