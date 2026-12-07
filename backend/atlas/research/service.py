"""``atlas-research`` Pi service runtime (``PrivateNetwork=yes``).

Connects to ``/run/atlas/core.sock`` (``CoreBridge``) and ``/run/atlas/egress-research.sock``
(``RemoteResearchGateway``):

* receives dispatched interactive tasks (``research.enqueue``), kills (``research.kill`` /
  ``research.kill_all``), and approved ``research.schedule`` syncs (``research.schedule_sync``);
* runs ``run_task`` against ``RemoteResearchGateway``, streaming ``research.progress`` and
  delegating the ``tools=None`` evidence summary to ``atlas-core`` (``research.summarize``);
* runs ``OvernightResearchWorker`` against its local ``ScheduleStore`` using ``RemotePowerController``
  over ``core.sock``.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import secrets
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Final

from atlas.egress.research_api import (
    BUDGET_INTERACTIVE,
    BUDGET_UNATTENDED,
    GatewayError,
    ResearchGateway,
)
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
from atlas.research.citations import Claim, Source
from atlas.research.overnight import OvernightResearchWorker
from atlas.research.runner import TaskSpec, run_task
from atlas.research.schedule_store import ScheduleStore, local_date
from atlas.research.store import ResearchResult, ResultStore
from atlas.research.summarize import SUMMARIZE_DEADLINE_S
from atlas.research.trail import record
from atlas.research.window import DEFAULT_RESEARCH_WINDOW
from atlas.service_runtime import DEFAULT_CORE_SOCKET, CoreBridge, Json

log = logging.getLogger("atlas.research.service")

_BUDGET_INTERACTIVE: Final = {k: BUDGET_INTERACTIVE[k] for k in ("steps", "time_s", "tokens", "bytes")}
_BUDGET_UNATTENDED: Final = {k: BUDGET_UNATTENDED[k] for k in ("steps", "time_s", "tokens", "bytes")}


@dataclass(frozen=True)
class QueuedTask:
    task_id: str
    question: str
    unattended: bool


@dataclass
class _ActiveTask:
    task: asyncio.Task[None]
    stop: asyncio.Event
    token: str
    question: str
    unattended: bool


class RemotePowerController(PowerController):
    """``PowerController`` proxy over ``core.sock`` for ``OvernightResearchWorker``."""

    def __init__(self, bridge: CoreBridge, monotonic: Callable[[], float] = time.monotonic) -> None:
        self._bridge = bridge
        self._monotonic = monotonic

    async def state(self) -> PowerState:
        reply = await self._bridge.call("research.power_state")
        if reply is None or not reply.get("ok"):
            return PowerState.UNKNOWN
        raw = str(reply.get("state", "unknown"))
        try:
            return PowerState(raw)
        except ValueError:
            return PowerState.UNKNOWN

    async def wake(self, reason: WakeReason) -> WakeAttempt | WakeRefused:
        reply = await self._bridge.call("research.wake")
        if reply is None or not reply.get("ok"):
            return WakeRefused(WakeRefusal.BACKOFF)
        if reply.get("refused"):
            raw_reason = str(reply.get("reason", WakeRefusal.BACKOFF.value))
            try:
                refusal = WakeRefusal(raw_reason)
            except ValueError:
                refusal = WakeRefusal.BACKOFF
            retry = reply.get("retry_after_s")
            return WakeRefused(refusal, retry if isinstance(retry, int) else None)
        now = self._monotonic()
        ttl_s = float(reply.get("ttl_s", 120.0))
        return WakeAttempt(
            wake_id=str(reply["wake_id"]),
            reason=reason,
            started_at_monotonic=now,
            deadline_monotonic=now + max(1.0, ttl_s),
        )

    async def complete_wake(self, attempt: WakeAttempt, *, ok: bool, stage: str, code: str | None = None) -> None:
        await self._bridge.call(
            "research.wake_complete",
            wake_id=attempt.wake_id,
            ok=ok,
            stage=stage,
            code=code,
        )

    async def request_sleep(self, reason: SleepReason) -> SleepAccepted | SleepRefused:
        reply = await self._bridge.call("research.sleep")
        if reply is None or not reply.get("ok"):
            return SleepRefused(("core_unavailable",))
        if reply.get("accepted"):
            return SleepAccepted(str(reply.get("sleep_state", "s3")))
        reasons = tuple(str(r) for r in reply.get("reasons", ("refused",)))
        return SleepRefused(reasons or ("refused",))


class ResearchService:
    """Runs interactive and overnight research tasks inside ``atlas-research``."""

    def __init__(
        self,
        gateway: ResearchGateway,
        schedule_store: ScheduleStore,
        *,
        core_socket: Path = DEFAULT_CORE_SOCKET,
        bridge: CoreBridge | None = None,
        result_store: ResultStore | None = None,
        clock_ms: Callable[[], int] | None = None,
        window: tuple[int, int] = DEFAULT_RESEARCH_WINDOW,
        overnight_jitter_s: float = 0.0,
        overnight_poll_s: float = 30.0,
    ) -> None:
        self._gateway = gateway
        self._schedules = schedule_store
        self.store = result_store or ResultStore()
        self._clock = clock_ms or (lambda: int(time.time() * 1000))
        self.bridge = bridge or CoreBridge(
            core_socket,
            on_event=self.handle_event,
            on_connect=self.sync_on_connect,
        )
        self._power = RemotePowerController(self.bridge)
        self._active: dict[str, _ActiveTask] = {}
        self._bg: set[asyncio.Task[None]] = set()
        self._overnight = OvernightResearchWorker(
            self._schedules,
            self,  # type: ignore[arg-type]
            power=self._power,
            window=window,
            emit_alert=self._emit_alert,
            emit_digest_panel=self._emit_digest_panel,
            jitter_s=overnight_jitter_s,
            poll_s=overnight_poll_s,
        )
        self._overnight_stop = asyncio.Event()
        self._overnight_task: asyncio.Task[None] | None = None

    async def start(self) -> None:
        self._overnight_stop.clear()
        await self.bridge.start()
        self._overnight_task = asyncio.create_task(
            self._overnight.run(self._overnight_stop),
            name="research-overnight",
        )

    async def stop(self) -> None:
        self._overnight_stop.set()
        if self._overnight_task is not None:
            self._overnight_task.cancel()
            await asyncio.gather(self._overnight_task, return_exceptions=True)
            self._overnight_task = None
        await self.kill_all()
        for task in list(self._bg):
            task.cancel()
        if self._bg:
            await asyncio.gather(*self._bg, return_exceptions=True)
        await self.bridge.stop()

    def _spawn_bg(self, coro: Any) -> None:
        task = asyncio.ensure_future(coro)
        self._bg.add(task)
        task.add_done_callback(self._bg.discard)

    async def sync_on_connect(self) -> None:
        reply = await self.bridge.call("research.subscribe")
        if reply is None or not reply.get("ok"):
            return
        for entry in reply.get("pending_schedules", ()):
            if isinstance(entry, dict):
                await self._apply_schedule_sync(entry)
        today = local_date(datetime.now().astimezone())
        panel_data = self._schedules.panel_payload(today)
        if panel_data.get("items"):
            await self._emit_digest_panel(
                {
                    "panel_id": "digest",
                    "sensitivity": "personal",
                    "redacted": False,
                    "updated_at": self._clock(),
                    "data": panel_data,
                }
            )

    def handle_event(self, event: str, payload: Json) -> None:
        if event == "research.kill":
            task_id = str(payload.get("task_id", ""))
            self._signal_kill(task_id)
        elif event == "research.kill_all":
            for task_id in list(self._active):
                self._signal_kill(task_id)
        elif event == "research.enqueue":
            task_id = str(payload.get("task_id", ""))
            question = str(payload.get("question", ""))
            unattended = bool(payload.get("unattended", False))
            if task_id and question:
                self._spawn_bg(self._start_task(task_id, question, unattended=unattended))
        elif event == "research.schedule_sync":
            self._spawn_bg(self._apply_schedule_sync(payload))

    def _signal_kill(self, task_id: str) -> bool:
        active = self._active.get(task_id)
        if active is None:
            return False
        active.stop.set()
        active.task.cancel()
        self._spawn_bg(self._revoke_quiet(active.token))
        return True

    async def _revoke_quiet(self, token: str) -> None:
        with contextlib.suppress(OSError, GatewayError):
            await asyncio.to_thread(self._gateway.revoke, token)

    async def _emit_status(self, task_id: str, question: str, status: str, *, unattended: bool) -> None:
        budget = dict(_BUDGET_UNATTENDED if unattended else _BUDGET_INTERACTIVE)
        await self._send_progress(
            {
                "task_id": task_id,
                "kind": "research",
                "status": status,
                "title": question[:120],
                "redacted": False,
                "step": 0,
                "budget": budget,
                "used": {"steps": 0, "time_s": 0, "tokens": 0, "bytes": 0},
                "unattended": unattended,
            }
        )

    async def enqueue(self, question: str, *, unattended: bool) -> QueuedTask:
        """Called by ``OvernightResearchWorker`` for scheduled unattended runs."""
        task_id = "task-" + secrets.token_hex(6)
        await self._emit_status(task_id, question, "queued", unattended=unattended)
        await self._start_task(task_id, question, unattended=unattended)
        return QueuedTask(task_id=task_id, question=question, unattended=unattended)

    async def _start_task(self, task_id: str, question: str, *, unattended: bool) -> None:
        if task_id in self._active:
            return
        try:
            token = await asyncio.to_thread(self._gateway.issue, task_id, unattended=unattended)
        except (OSError, GatewayError) as exc:
            log.warning("failed to issue research gateway token for %s: %s", task_id, type(exc).__name__)
            await self._emit_status(task_id, question, "failed", unattended=unattended)
            await self._send_complete(task_id, status="failed", question=question, unattended=unattended, result=None)
            return

        stop = asyncio.Event()
        worker = asyncio.create_task(
            self._run_worker(task_id, question, unattended=unattended, token=token, stop=stop),
            name=f"research-{task_id}",
        )
        self._active[task_id] = _ActiveTask(
            task=worker,
            stop=stop,
            token=token,
            question=question,
            unattended=unattended,
        )

    async def _run_worker(
        self, task_id: str, question: str, *, unattended: bool, token: str, stop: asyncio.Event
    ) -> None:
        try:
            status = await run_task(
                TaskSpec(task_id, question, unattended, token),
                self._gateway,
                self.store,
                progress=self._send_progress,
                stop=stop,
                clock_ms=self._clock,
                summarizer=lambda q, claims, sources, flags: self._remote_summarize(task_id, q, claims, sources, flags),
                trail=lambda entry: self._send_trail(task_id, entry),
            )
            result = self.store.for_task(task_id) if status == "done" else None
            await self._send_complete(task_id, status=status, question=question, unattended=unattended, result=result)
        except asyncio.CancelledError:
            await record(lambda e: self._send_trail(task_id, e), self._finished("KILLED"))
            await self._emit_status(task_id, question, "killed", unattended=unattended)
            await self._send_complete(task_id, status="killed", question=question, unattended=unattended, result=None)
            raise
        except Exception as exc:
            log.error("research task %s crashed: %s", task_id, type(exc).__name__)
            await record(lambda e: self._send_trail(task_id, e), self._finished("FAILED"))
            await self._emit_status(task_id, question, "failed", unattended=unattended)
            await self._send_complete(task_id, status="failed", question=question, unattended=unattended, result=None)
        finally:
            self._active.pop(task_id, None)
            await self._revoke_quiet(token)

    async def kill(self, task_id: str) -> bool:
        active = self._active.get(task_id)
        if active is None:
            return False
        await self._revoke_quiet(active.token)
        active.stop.set()
        active.task.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await active.task
        return True

    async def kill_all(self) -> int:
        n = 0
        for task_id in list(self._active):
            if await self.kill(task_id):
                n += 1
        return n

    async def _send_progress(self, payload: Mapping[str, Any]) -> None:
        await self.bridge.call("research.progress", payload=dict(payload))

    async def _send_trail(self, task_id: str, entry: Mapping[str, Any]) -> None:
        """One TrailEntry to atlas-core (services.md 1.10.0), which validates and keeps it."""
        await self.bridge.call("research.trail", task_id=task_id, entry=dict(entry))

    def _finished(self, code: str) -> dict[str, Any]:
        return {"at": self._clock(), "step": 0, "kind": "finished", "code": code}

    async def _send_complete(
        self,
        task_id: str,
        *,
        status: str,
        question: str,
        unattended: bool,
        result: ResearchResult | None,
    ) -> None:
        res_doc: Json | None = None
        if result is not None:
            res_doc = {
                "result_id": result.result_id,
                "summary": result.summary,
                "sources": list(result.sources),
                "flags": list(result.flags),
            }
        await self.bridge.call(
            "research.complete",
            task_id=task_id,
            status=status,
            question=question[:300],
            unattended=unattended,
            result=res_doc,
        )

    async def _remote_summarize(
        self,
        task_id: str,
        question: str,
        claims: Sequence[Claim],
        sources: Sequence[Source],
        flags: Sequence[str],
    ) -> str | None:
        reply = await self.bridge.call(
            "research.summarize",
            timeout_s=SUMMARIZE_DEADLINE_S + 5.0,
            task_id=task_id,
            question=question[:300],
            claims=[{"text": c.text, "source_id": c.source_id, "quote": c.quote} for c in claims],
            sources=[
                {
                    "source_id": s.source_id,
                    "url": s.url,
                    "fetched_at_ms": s.fetched_at_ms,
                    "content_sha256": s.content_sha256,
                    "text": s.text,
                }
                for s in sources
            ],
            flags=list(flags),
        )
        if reply is None or not reply.get("ok"):
            return None
        narrative = reply.get("narrative")
        return narrative if isinstance(narrative, str) and narrative else None

    async def _apply_schedule_sync(self, entry: Mapping[str, Any]) -> None:
        schedule_id = entry.get("schedule_id")
        payload_canonical = entry.get("payload_canonical")
        now_ms = entry.get("now_ms")
        if (
            not isinstance(schedule_id, str)
            or not schedule_id
            or not isinstance(payload_canonical, str)
            or not isinstance(now_ms, int)
        ):
            return
        try:
            self._schedules.upsert_from_payload(payload_canonical, now_ms=now_ms, schedule_id=schedule_id)
        except ValueError as exc:
            log.warning("rejected synced schedule %s: %s", schedule_id, exc)
            return
        await self.bridge.call("research.schedule_ack", schedule_id=schedule_id)

    async def _emit_alert(self, payload: Mapping[str, Any]) -> None:
        await self.bridge.publish_alert(dict(payload))

    async def _emit_digest_panel(self, payload: Mapping[str, Any]) -> None:
        await self.bridge.publish_panel(dict(payload))
