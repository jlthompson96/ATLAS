"""Phase 5 tests: ``atlas-core`` <-> ``atlas-research`` task dispatch, remote summary RPC,
schedule sync, kill-switch propagation, and ``RemotePowerController`` over ``core.sock``.
"""

from __future__ import annotations

import asyncio
import json
import shutil
import tempfile
from pathlib import Path
from typing import Any

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from atlas.audit.peercred import KernelPeerCredentials, PasswdDirectory, PeerCredentialError, SockLike
from atlas.core.auditing import RecordingAuditSink
from atlas.core.control import PEER_OPS, RESEARCH_OPS, EventHub
from atlas.core.control_client import ControlClient
from atlas.core.fake_llm import ScriptedBackend, text_turn
from atlas.core.service import UnlinkedHooks, build_control, core_runtime
from atlas.egress.gateway import LocalResearchGateway
from atlas.egress.research_api import GatewayError, SearchHit, SearchRequest
from atlas.egress.research_server import ResearchEgressServer
from atlas.executor.approval_record import ApprovalSigner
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
from atlas.research.gateway_client import RemoteResearchGateway
from atlas.research.schedule_store import ScheduleStore
from atlas.research.service import RemotePowerController, ResearchService
from atlas.service_runtime import CoreBridge

Json = dict[str, Any]


class _FixedPeer:
    def __init__(self, name: str) -> None:
        self.name = name

    def identify(self, sock: SockLike) -> str:
        return self.name


class _RouteByCall:
    """Identifies a connection as ``atlas-research`` or ``atlas-ui`` by connection order."""

    def __init__(self, *names: str) -> None:
        self._names = list(names)

    def identify(self, sock: SockLike) -> str:
        if not self._names:
            raise PeerCredentialError("unexpected connection")
        return self._names.pop(0)


class _FakePower(PowerController):
    def __init__(self) -> None:
        self.current = PowerState.ASLEEP
        self.wakes: list[WakeReason] = []
        self.sleeps: list[SleepReason] = []
        self.completions: list[tuple[str, bool, str, str | None]] = []
        self.refuse_wake: WakeRefusal | None = None
        self.refuse_sleep: tuple[str, ...] | None = None

    async def state(self) -> PowerState:
        return self.current

    async def wake(self, reason: WakeReason) -> WakeAttempt | WakeRefused:
        self.wakes.append(reason)
        if self.refuse_wake is not None:
            return WakeRefused(self.refuse_wake, retry_after_s=30)
        self.current = PowerState.WAKING
        return WakeAttempt("w-test1", reason, 100.0, 220.0)

    async def complete_wake(self, attempt: WakeAttempt, *, ok: bool, stage: str, code: str | None = None) -> None:
        self.completions.append((attempt.wake_id, ok, stage, code))
        if ok:
            self.current = PowerState.UP

    async def request_sleep(self, reason: SleepReason) -> SleepAccepted | SleepRefused:
        self.sleeps.append(reason)
        if self.refuse_sleep is not None:
            return SleepRefused(self.refuse_sleep)
        self.current = PowerState.ASLEEP
        return SleepAccepted("s3")


async def _wait_until(pred: Any, wait_s: float = 5.0) -> None:
    deadline = asyncio.get_running_loop().time() + wait_s
    while not pred():
        if asyncio.get_running_loop().time() > deadline:
            raise AssertionError("timed out waiting for condition")
        await asyncio.sleep(0.02)


def test_research_peer_ops_and_forbidden_cross_peer_calls() -> None:
    async def go() -> None:
        base = Path(tempfile.mkdtemp(prefix="atlas-p5-perms-", dir="/tmp"))
        try:
            state_dir = base / "state"
            state_dir.mkdir()
            sock = base / "core.sock"
            hub = EventHub()
            audit = RecordingAuditSink("atlas-core")
            backend = ScriptedBackend([text_turn("ok")])
            runtime = core_runtime(backend, hub, audit, state_dir)
            control = build_control(
                backend=backend,
                hooks=UnlinkedHooks(hub),
                hub=hub,
                audit=audit,
                signer=ApprovalSigner(Ed25519PrivateKey.generate()),
                peers=_RouteByCall("atlas-research", "atlas-ui"),
                executor_socket=base / "exec.sock",
                state_dir=state_dir,
                runtime=runtime,
                power_available=True,
            )
            await control.start(sock)
            try:
                res_client = ControlClient(sock, lambda _e, _p: None)
                await res_client.connect()
                # atlas-research cannot subscribe to HUD events, run text, or publish personal panels
                for forbidden in ("subscribe", "text.input", "action.decide", "items.publish"):
                    reply = await res_client.call(forbidden, device_id="d1", text="hi")
                    assert reply["ok"] is False and reply["code"] == "FORBIDDEN_PEER"
                bad_panel = await res_client.call(
                    "panel.publish",
                    payload={
                        "panel_id": "email",
                        "sensitivity": "secret",
                        "redacted": False,
                        "updated_at": 1,
                        "data": {},
                    },
                )
                assert bad_panel["ok"] is False and bad_panel["code"] == "FORBIDDEN_PEER"
                good_panel = await res_client.call(
                    "panel.publish",
                    payload={
                        "panel_id": "digest",
                        "sensitivity": "personal",
                        "redacted": False,
                        "updated_at": 1,
                        "data": {"date": "2026-12-04", "items": []},
                    },
                )
                assert good_panel["ok"] is True
                bad_alert = await res_client.call(
                    "alert.publish",
                    payload={"alert_id": "a1", "level": "warn", "code": "GOOGLE_REAUTH_DUE", "message": "x"},
                )
                assert bad_alert["ok"] is False and bad_alert["code"] == "FORBIDDEN_PEER"
                good_alert = await res_client.call(
                    "alert.publish",
                    payload={"alert_id": "a2", "level": "critical", "code": "WAKE_FAILED", "message": "wake failed"},
                )
                assert good_alert["ok"] is True

                # atlas-ui cannot call research.* ops
                ui_client = ControlClient(sock, lambda _e, _p: None)
                await ui_client.connect()
                for op in sorted(RESEARCH_OPS - {"ping", "panel.publish", "alert.publish"}):
                    reply = await ui_client.call(op)
                    assert reply["ok"] is False and reply["code"] == "FORBIDDEN_PEER", (op, reply)

                await res_client.close()
                await ui_client.close()
            finally:
                await control.stop()
        finally:
            shutil.rmtree(base, ignore_errors=True)

    assert "research.subscribe" in PEER_OPS["atlas-research"]
    asyncio.run(go())


def test_end_to_end_remote_research_dispatch_and_summary() -> None:
    async def go() -> None:
        base = Path(tempfile.mkdtemp(prefix="atlas-p5-e2e-", dir="/tmp"))
        try:
            state_dir = base / "core-state"
            state_dir.mkdir()
            core_sock = base / "core.sock"
            egress_sock = base / "egress-research.sock"
            events: list[tuple[str, Json]] = []

            class _ObsHub(EventHub):
                async def emit(self, type_: str, payload: Any) -> None:
                    await super().emit(type_, payload)
                    events.append((type_, dict(payload)))

            hub = _ObsHub()
            audit = RecordingAuditSink("atlas-core")

            def responder(messages: Any, tools: Any, schema: Any) -> Any:
                # Remote summary call has tools=None and cites [src-1]
                assert tools is None
                return text_turn("Solar panels convert sunlight into electricity using photovoltaic modules [src-1].")

            backend = ScriptedBackend(responder=responder)
            runtime = core_runtime(backend, hub, audit, base / "core-state")
            control = build_control(
                backend=backend,
                hooks=UnlinkedHooks(hub),
                hub=hub,
                audit=audit,
                signer=ApprovalSigner(Ed25519PrivateKey.generate()),
                peers=_FixedPeer("atlas-research"),
                executor_socket=base / "exec.sock",
                state_dir=base / "core-state",
                runtime=runtime,
                power_available=True,
            )
            await control.start(core_sock)

            egress_audit = RecordingAuditSink("atlas-egress")
            gateway = LocalResearchGateway(egress_audit)
            egress_srv = ResearchEgressServer(gateway, KernelPeerCredentials(), PasswdDirectory())
            # Note: KernelPeerCredentials rejects same-user unless we test gateway_client directly or mock actor;
            # here we pass RemoteResearchGateway over a real Unix socket with ResearchEgressServer peer check stubbed.
            egress_srv._handle = _allow_any_peer_handle(egress_srv)  # type: ignore[method-assign]
            await egress_srv.start(egress_sock)

            schedules = ScheduleStore(base / "research-schedules.sqlite3")
            service = ResearchService(
                RemoteResearchGateway(egress_sock),
                schedules,
                core_socket=core_sock,
                overnight_poll_s=60.0,
            )
            await service.start()
            try:
                await _wait_until(lambda: control.connected)
                task = await runtime.research.enqueue("solar panels", unattended=False)
                await _wait_until(
                    lambda: any(
                        t == "transcript.final" and p.get("provenance", {}).get("tainted") is True for t, p in events
                    )
                )
                progress = [p for t, p in events if t == "task.progress" and p["task_id"] == task.task_id]
                assert progress[0]["status"] == "queued"
                assert progress[-1]["status"] == "done"
                assert progress[-1].get("result_ref", "").startswith("res-")

                final_msgs = [p for t, p in events if t == "transcript.final"]
                assert len(final_msgs) == 1
                msg = final_msgs[0]
                assert "Solar panels convert sunlight" in msg["text"]
                assert "[src-1]" in msg["text"]
                assert msg["provenance"]["tainted"] is True
                assert msg["provenance"]["sources"][0]["kind"] == "web"
            finally:
                await service.stop()
                schedules.close()
                await egress_srv.close()
                await control.stop()
        finally:
            shutil.rmtree(base, ignore_errors=True)

    asyncio.run(go())


def test_remote_dispatch_fails_cleanly_when_research_service_disconnected() -> None:
    async def go() -> None:
        base = Path(tempfile.mkdtemp(prefix="atlas-p5-down-", dir="/tmp"))
        try:
            events: list[tuple[str, Json]] = []

            class _ObsHub(EventHub):
                async def emit(self, type_: str, payload: Any) -> None:
                    await super().emit(type_, payload)
                    events.append((type_, dict(payload)))

            hub = _ObsHub()
            audit = RecordingAuditSink("atlas-core")
            backend = ScriptedBackend([text_turn("ok")])
            runtime = core_runtime(backend, hub, audit, base / "core-state")
            control = build_control(
                backend=backend,
                hooks=UnlinkedHooks(hub),
                hub=hub,
                audit=audit,
                signer=ApprovalSigner(Ed25519PrivateKey.generate()),
                peers=_FixedPeer("atlas-research"),
                executor_socket=base / "exec.sock",
                state_dir=base / "core-state",
                runtime=runtime,
            )
            _ = control
            task = await runtime.research.enqueue("solar panels", unattended=False)
            statuses = [p["status"] for t, p in events if t == "task.progress" and p["task_id"] == task.task_id]
            assert statuses == ["queued", "failed"]
            finals = [p for t, p in events if t == "transcript.final"]
            assert finals and "not connected" in finals[0]["text"]
        finally:
            shutil.rmtree(base, ignore_errors=True)

    asyncio.run(go())


def test_remote_kill_cancels_task_and_revokes_gateway_token() -> None:
    async def go() -> None:
        base = Path(tempfile.mkdtemp(prefix="atlas-p5-kill-", dir="/tmp"))
        try:
            state_dir = base / "core-state"
            state_dir.mkdir()
            core_sock = base / "core.sock"
            events: list[tuple[str, Json]] = []
            fetch_started = asyncio.Event()

            class _ObsHub(EventHub):
                async def emit(self, type_: str, payload: Any) -> None:
                    await super().emit(type_, payload)
                    events.append((type_, dict(payload)))

            async def slow_search(_query: str) -> list[SearchHit]:
                return [SearchHit("https://en.wikipedia.org/wiki/Solar_panel", "Solar", "Solar")]

            async def slow_fetch(_url: str, _host: str, _port: int) -> tuple[int, bytes]:
                fetch_started.set()
                await asyncio.sleep(30.0)
                return 200, b"never"

            hub = _ObsHub()
            audit = RecordingAuditSink("atlas-core")
            backend = ScriptedBackend([text_turn("ok")])
            runtime = core_runtime(backend, hub, audit, base / "core-state")
            control = build_control(
                backend=backend,
                hooks=UnlinkedHooks(hub),
                hub=hub,
                audit=audit,
                signer=ApprovalSigner(Ed25519PrivateKey.generate()),
                peers=_FixedPeer("atlas-research"),
                executor_socket=base / "exec.sock",
                state_dir=base / "core-state",
                runtime=runtime,
            )
            await control.start(core_sock)

            gateway = LocalResearchGateway(RecordingAuditSink("atlas-egress"), search=slow_search, fetch=slow_fetch)
            schedules = ScheduleStore(base / "research-schedules.sqlite3")
            service = ResearchService(gateway, schedules, core_socket=core_sock, overnight_poll_s=60.0)
            await service.start()
            try:
                await _wait_until(lambda: control.connected)
                task = await runtime.research.enqueue("solar panels", unattended=False)
                await asyncio.wait_for(fetch_started.wait(), timeout=5.0)
                token = service._active[task.task_id].token

                killed = await runtime.research.kill(task.task_id)
                assert killed is True
                await _wait_until(lambda: task.task_id not in service._active)

                with pytest.raises(GatewayError) as exc:
                    await gateway.search(SearchRequest(task.task_id, "solar", token))
                assert exc.value.reason == "kill_switch"
                assert any(
                    r.get("kind") == "system" and r.get("system", {}).get("event") == "task_killed"
                    for r in audit.records
                )
            finally:
                await service.stop()
                schedules.close()
                await control.stop()
        finally:
            shutil.rmtree(base, ignore_errors=True)

    asyncio.run(go())


def test_schedule_sync_persists_catches_up_on_subscribe_and_acks() -> None:
    async def go() -> None:
        base = Path(tempfile.mkdtemp(prefix="atlas-p5-sched-", dir="/tmp"))
        try:
            state_dir = base / "core-state"
            state_dir.mkdir()
            core_sock = base / "core.sock"
            state_dir = base / "core-state"
            hub = EventHub()
            audit = RecordingAuditSink("atlas-core")
            backend = ScriptedBackend([text_turn("ok")])
            runtime = core_runtime(backend, hub, audit, state_dir)
            control = build_control(
                backend=backend,
                hooks=UnlinkedHooks(hub),
                hub=hub,
                audit=audit,
                signer=ApprovalSigner(Ed25519PrivateKey.generate()),
                peers=_FixedPeer("atlas-research"),
                executor_socket=base / "exec.sock",
                state_dir=state_dir,
                runtime=runtime,
            )
            payload1 = json.dumps(
                {"kind": "research.schedule", "question": "solar inverters", "every_minutes": 1440},
                separators=(",", ":"),
            )
            # Approved before atlas-research is connected: persisted on disk until acked.
            control.queue_schedule_sync(payload1, "act-1")
            assert (state_dir / "pending-research-schedules.json").is_file()

            await control.start(core_sock)
            gateway = LocalResearchGateway(RecordingAuditSink("atlas-egress"))
            schedules = ScheduleStore(base / "research-schedules.sqlite3")
            service = ResearchService(gateway, schedules, core_socket=core_sock, overnight_poll_s=60.0)
            await service.start()
            try:
                await _wait_until(lambda: len(schedules.list_all()) == 1)
                await _wait_until(lambda: not control._pending_schedules)
                assert schedules.list_all()[0].question == "solar inverters"

                # Live schedule approved while connected is pushed immediately and acked.
                payload2 = json.dumps(
                    {"kind": "research.schedule", "question": "battery storage", "every_minutes": 720},
                    separators=(",", ":"),
                )
                control.queue_schedule_sync(payload2, "act-2")
                await _wait_until(lambda: len(schedules.list_all()) == 2)
                await _wait_until(lambda: not control._pending_schedules)
                assert {s.question for s in schedules.list_all()} == {"solar inverters", "battery storage"}
            finally:
                await service.stop()
                schedules.close()
                await control.stop()
        finally:
            shutil.rmtree(base, ignore_errors=True)

    asyncio.run(go())


def test_remote_power_controller_round_trip() -> None:
    async def go() -> None:
        base = Path(tempfile.mkdtemp(prefix="atlas-p5-pwr-", dir="/tmp"))
        try:
            state_dir = base / "core-state"
            state_dir.mkdir()
            core_sock = base / "core.sock"
            power = _FakePower()
            hub = EventHub()
            audit = RecordingAuditSink("atlas-core")
            backend = ScriptedBackend([text_turn("ok")])
            runtime = core_runtime(backend, hub, audit, base / "core-state")
            control = build_control(
                backend=backend,
                hooks=UnlinkedHooks(hub),
                hub=hub,
                audit=audit,
                signer=ApprovalSigner(Ed25519PrivateKey.generate()),
                peers=_FixedPeer("atlas-research"),
                executor_socket=base / "exec.sock",
                state_dir=base / "core-state",
                runtime=runtime,
                power=power,
                power_available=True,
            )
            await control.start(core_sock)
            bridge = CoreBridge(core_sock)
            await bridge.start()
            try:
                remote = RemotePowerController(bridge)
                assert await remote.state() is PowerState.ASLEEP

                attempt = await remote.wake(WakeReason.SCHEDULED_RESEARCH)
                assert isinstance(attempt, WakeAttempt)
                assert power.wakes == [WakeReason.SCHEDULED_RESEARCH]
                assert await remote.state() is PowerState.WAKING

                await remote.complete_wake(attempt, ok=True, stage="model")
                assert power.completions == [(attempt.wake_id, True, "model", None)]
                assert await remote.state() is PowerState.UP

                sleep_ans = await remote.request_sleep(SleepReason.QUEUE_DRAINED)
                assert isinstance(sleep_ans, SleepAccepted)
                assert power.sleeps == [SleepReason.QUEUE_DRAINED]

                power.refuse_wake = WakeRefusal.OUTSIDE_WINDOW
                refused = await remote.wake(WakeReason.SCHEDULED_RESEARCH)
                assert isinstance(refused, WakeRefused) and refused.reason is WakeRefusal.OUTSIDE_WINDOW

                power.refuse_sleep = ("user_active",)
                no_sleep = await remote.request_sleep(SleepReason.QUEUE_DRAINED)
                assert isinstance(no_sleep, SleepRefused) and no_sleep.reasons == ("user_active",)
            finally:
                await bridge.stop()
                await control.stop()
        finally:
            shutil.rmtree(base, ignore_errors=True)

    asyncio.run(go())


def test_research_progress_validation_rejects_spoofed_or_malformed_payloads() -> None:
    async def go() -> None:
        base = Path(tempfile.mkdtemp(prefix="atlas-p5-val-", dir="/tmp"))
        try:
            state_dir = base / "core-state"
            state_dir.mkdir()
            core_sock = base / "core.sock"
            hub = EventHub()
            audit = RecordingAuditSink("atlas-core")
            backend = ScriptedBackend([text_turn("ok")])
            runtime = core_runtime(backend, hub, audit, base / "core-state")
            control = build_control(
                backend=backend,
                hooks=UnlinkedHooks(hub),
                hub=hub,
                audit=audit,
                signer=ApprovalSigner(Ed25519PrivateKey.generate()),
                peers=_FixedPeer("atlas-research"),
                executor_socket=base / "exec.sock",
                state_dir=base / "core-state",
                runtime=runtime,
            )
            await control.start(core_sock)
            client = ControlClient(core_sock, lambda _e, _p: None)
            await client.connect()
            try:
                budget = {"steps": 25, "time_s": 600, "tokens": 200_000, "bytes": 20_000_000}
                used = {"steps": 1, "time_s": 1, "tokens": 0, "bytes": 100}
                # Interactive task_id not dispatched by core -> UNKNOWN_TASK
                spoof = await client.call(
                    "research.progress",
                    payload={
                        "task_id": "task-unknown",
                        "kind": "research",
                        "status": "running",
                        "title": "spoof",
                        "redacted": False,
                        "step": 1,
                        "budget": budget,
                        "used": used,
                        "unattended": False,
                    },
                )
                assert spoof["ok"] is False and spoof["code"] == "UNKNOWN_TASK"

                # Unattended task_id from OvernightResearchWorker is accepted
                overnight = await client.call(
                    "research.progress",
                    payload={
                        "task_id": "task-overnight1",
                        "kind": "research",
                        "status": "running",
                        "title": "overnight topic",
                        "redacted": False,
                        "step": 1,
                        "budget": budget,
                        "used": used,
                        "unattended": True,
                    },
                )
                assert overnight["ok"] is True

                # Wrong kind or redacted=True -> INVALID_MESSAGE
                bad_kind = await client.call(
                    "research.progress",
                    payload={
                        "task_id": "task-overnight1",
                        "kind": "email",
                        "status": "running",
                        "title": "x",
                        "redacted": False,
                        "step": 1,
                        "budget": budget,
                        "used": used,
                        "unattended": True,
                    },
                )
                assert bad_kind["ok"] is False and bad_kind["code"] == "INVALID_MESSAGE"
            finally:
                await client.close()
                await control.stop()
        finally:
            shutil.rmtree(base, ignore_errors=True)

    asyncio.run(go())


def _allow_any_peer_handle(srv: ResearchEgressServer) -> Any:
    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            while True:
                line = await reader.readline()
                if not line:
                    return
                writer.write(await srv.dispatch(line))
                await writer.drain()
        except ConnectionError:
            pass
        finally:
            writer.close()

    return handle
