"""The research trail (events.v1 1.12.0, services.md 1.10.0; proposal 2026-12-07-research-trail)."""

from __future__ import annotations

import asyncio
import json
import shutil
import tempfile
from pathlib import Path
from typing import Any

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from atlas.core.auditing import RecordingAuditSink
from atlas.core.control import RESEARCH_OPS, UI_OPS, EventHub
from atlas.core.control_client import ControlClient
from atlas.core.fake_llm import ScriptedBackend, text_turn
from atlas.core.service import UnlinkedHooks, build_control, core_runtime
from atlas.egress.gateway import LocalResearchGateway
from atlas.egress.research_api import GatewayError, SearchHit
from atlas.executor.approval_record import ApprovalSigner
from atlas.research.runner import TaskSpec, run_task
from atlas.research.store import ResultStore
from atlas.research.trail import MAX_ENTRIES, TrailError, TrailStore, check_entry, trail_url
from atlas.ui_server import privacy
from atlas.ui_server.mock.session import mock_trail
from atlas.ui_server.protocol import Contract, redact_for_log
from tests.ui_support import Stack

Json = dict[str, Any]
DAY = 86_400.0
T0 = 1_796_000_000.0  # 2026-11-30 00:53 UTC
DAY0 = "2026-11-30"

PAGE = (
    b"<html><body><p>Heat pumps move heat from outside air into a house in winter, and the other way in "
    b"summer, using far less electricity than resistance heaters for the same warmth.</p></body></html>"
)
PAGE_SENTENCE = "Heat pumps move heat from outside air"


def entry(kind: str = "search", **fields: Any) -> Json:
    return {"at": 1_000, "step": 1, "kind": kind, **fields}


# --- entries -----------------------------------------------------------------------------------------------------


def test_trail_urls_keep_scheme_host_and_path_only() -> None:
    assert trail_url("https://example.org/a/b?q=secret#frag") == "https://example.org/a/b"
    assert trail_url("http://example.com") == "http://example.com"
    assert trail_url(" https://example.org/x ") == "https://example.org/x"
    for bad in ("ftp://example.org/x", "javascript:alert(1)", "example.org/x", "https:///nohost", ""):
        assert trail_url(bad) is None, bad
    assert len(trail_url("https://example.org/" + "a" * 400) or "") == 300


def test_an_entry_is_closed_and_every_field_has_its_limit() -> None:
    good = entry(query="heat pumps", hits=9, ms=12)
    assert check_entry(good) == good
    fetched = entry("fetch", url="https://example.org/p", source_id="src-1", bytes=10, ms=3)
    assert check_entry(fetched) == fetched
    counts = entry("checked", counts={"claims": 3, "verified": 2, "sources": 1})
    assert check_entry(counts) == counts
    bad_entries = [
        entry(text="page text has no field"),  # free text has nowhere to go
        entry(summary="model output"),
        entry(query="x" * 201),
        entry(query=""),
        entry("fetch", url="https://example.org/p?token=abc"),  # a query string never gets in
        entry("fetch", url="https://example.org/p#frag"),
        entry("fetch", url="https://example.org/a b"),
        entry("fetch", url="file:///etc/passwd"),
        entry("fetch", source_id="source-1"),
        entry("skip", code="lowercase"),
        entry("skip", http_status=99),
        entry(hits=True),  # a bool is not a count
        entry(counts={"claims": 1, "quotes": 2}),
        entry(counts={"claims": -1}),
        entry(unattended="yes"),
        {"at": 1, "step": 1, "kind": "browse"},
        {"step": 1, "kind": "search"},
        "not an object",
    ]
    for bad in bad_entries:
        with pytest.raises(TrailError):
            check_entry(bad)


def test_every_entry_the_code_can_build_matches_the_contract() -> None:
    contract = Contract.load()
    entries = mock_trail(_task("done", step=6), 2_000_000)["entries"]
    kinds = {e["kind"] for e in entries}
    assert kinds == {"queued", "started", "search", "fetch", "skip", "checked", "summarized", "finished"}
    frame = {"v": 1, "type": "task.trail", "seq": 1, "ts": 1, "payload": {"task_id": "t", "entries": entries,
                                                                        "truncated": False}}  # fmt: skip
    contract.validate("server", frame)
    for e in entries:
        assert check_entry(e) == e


def test_query_and_url_never_reach_a_log_line() -> None:
    frame = {"v": 1, "type": "task.trail", "seq": 1, "ts": 1,
             "payload": {"task_id": "t", "truncated": False,
                         "entries": [entry(query="my private topic"),
                                     entry("fetch", url="https://example.org/private-page")]}}  # fmt: skip
    logged = json.dumps(redact_for_log(frame))
    assert "my private topic" not in logged and "private-page" not in logged


# --- the store -----------------------------------------------------------------------------------------------------


class Wall:
    def __init__(self, now: float = T0) -> None:
        self.now = now

    def __call__(self) -> float:
        return self.now


def test_the_store_keeps_entries_across_a_restart_with_owner_only_files(tmp_path: Path) -> None:
    wall = Wall()
    store = TrailStore(tmp_path, wall_clock=wall)
    assert store.get("task-a") is None
    store.append("task-a", entry("queued", step=0))
    store.append("task-b", entry(query="other"))
    store.append("task-a", entry(query="heat pumps", hits=4))
    entries, truncated = store.get("task-a") or ([], True)
    assert [e["kind"] for e in entries] == ["queued", "search"] and truncated is False
    assert ((tmp_path / "research-trail.jsonl").stat().st_mode & 0o777) == 0o600
    again = TrailStore(tmp_path, wall_clock=wall)  # a restarted atlas-core reads it back from the file
    assert again.get("task-a") == (entries, False)
    with pytest.raises(TrailError):
        store.append("task-a", entry(text="nope"))
    with pytest.raises(TrailError):
        store.append("../escape", entry())
    assert store.get("../escape") is None


def test_a_task_keeps_at_most_200_entries_and_always_its_end(tmp_path: Path) -> None:
    store = TrailStore(tmp_path, wall_clock=Wall())
    for i in range(250):
        store.append("task-long", entry("fetch", step=i, url=f"https://example.org/{i}"))
    store.append("task-long", entry("finished", code="DONE"))
    entries, truncated = store.get("task-long") or ([], False)
    assert len(entries) == MAX_ENTRIES and truncated is True
    assert entries[-1]["kind"] == "finished" and entries[-2]["url"] == "https://example.org/198"
    assert not store.append("task-long", entry("finished", code="DONE"))  # full: nothing more
    assert TrailStore(tmp_path, wall_clock=Wall()).get("task-long") == (entries, True)


def test_one_file_per_utc_day_deleted_after_30_days(tmp_path: Path) -> None:
    wall = Wall()
    store = TrailStore(tmp_path, wall_clock=wall)
    store.append("task-old", entry("queued", step=0))
    wall.now = T0 + DAY
    store.append("task-new", entry("queued", step=0))  # a new day: yesterday's file is put aside
    day0 = DAY0
    assert (tmp_path / f"research-trail.jsonl.{day0}").exists()
    assert store.get("task-old") is not None
    fresh = TrailStore(tmp_path, wall_clock=wall)
    assert fresh.get("task-old") is not None  # read back from the day's file
    wall.now = T0 + 31 * DAY
    TrailStore(tmp_path, wall_clock=wall)  # opening the store deletes what is past the 30 days
    assert not (tmp_path / f"research-trail.jsonl.{day0}").exists()
    assert TrailStore(tmp_path, wall_clock=wall).get("task-old") is None


def test_a_full_file_is_put_aside_the_same_day(tmp_path: Path) -> None:
    wall = Wall()
    store = TrailStore(tmp_path, wall_clock=wall, max_file_bytes=300)
    for i in range(40):
        store.append("task-many", entry("fetch", step=i, url=f"https://example.org/{i}"))
    names = {p.name for p in tmp_path.iterdir()}
    assert {
        f"research-trail.jsonl.{DAY0}",
        f"research-trail.jsonl.{DAY0}.1",
        f"research-trail.jsonl.{DAY0}.10",
    } <= names
    reread = TrailStore(tmp_path, wall_clock=wall).get("task-many")
    assert reread is not None and [e["step"] for e in reread[0]] == list(range(40))  # .2 before .10


# --- the runner ----------------------------------------------------------------------------------------------------


def _run(
    hits: list[SearchHit], pages: dict[str, tuple[int, bytes]], *, search_error: str | None = None
) -> tuple[str, list[Json]]:
    async def search(_q: str) -> list[SearchHit]:
        if search_error is not None:
            raise GatewayError(search_error)
        return hits

    async def fetch(url: str, host: str, port: int) -> tuple[int, bytes]:
        del host, port
        return pages.get(url, (404, b""))

    async def go() -> tuple[str, list[Json]]:
        gateway = LocalResearchGateway(RecordingAuditSink("atlas-egress"), search=search, fetch=fetch)
        trail: list[Json] = []

        async def keep(e: Any) -> None:
            trail.append(check_entry(e))  # every entry the runner writes is a valid TrailEntry

        async def progress(_p: Any) -> None:
            return None

        async def summarizer(*_a: Any) -> str:
            return "Heat pumps move heat rather than make it, so they use less power. [src-1]"

        status = await run_task(
            TaskSpec("task-t", "heat pumps", False, gateway.issue("task-t")),
            gateway,
            ResultStore(),
            progress=progress,
            stop=asyncio.Event(),
            clock_ms=lambda: 5_000,
            summarizer=summarizer,
            trail=keep,
        )
        return status, trail

    return asyncio.run(go())


def test_the_runner_records_each_step_with_addresses_but_no_page_or_model_text() -> None:
    hits = [
        SearchHit("https://example.org/heat?utm_source=x", "A", "s"),
        SearchHit("https://example.com/blocked", "B", "s"),
        SearchHit("https://example.net/empty", "C", "s"),
    ]
    pages = {
        "https://example.org/heat?utm_source=x": (200, PAGE),
        "https://example.com/blocked": (403, b"<html><body>Forbidden</body></html>"),
        "https://example.net/empty": (200, b"<html><body></body></html>"),
    }
    status, trail = _run(hits, pages)
    assert status == "done"
    kinds = [e["kind"] for e in trail]
    assert kinds[:2] == ["started", "search"] and kinds[-3:] == ["checked", "summarized", "finished"]
    search = trail[1]
    assert search["query"] == "heat pumps" and search["hits"] == 3
    fetched = [e for e in trail if e["kind"] == "fetch"]
    assert fetched == [
        {"at": 5_000, "step": 2, "kind": "fetch", "url": "https://example.org/heat", "source_id": "src-1",
         "bytes": len(PAGE), "ms": fetched[0]["ms"]},
    ]  # fmt: skip
    skips = {e["url"]: e for e in trail if e["kind"] == "skip"}
    assert skips["https://example.com/blocked"]["code"] == "REFUSED"
    assert skips["https://example.com/blocked"]["http_status"] == 403
    assert skips["https://example.net/empty"]["code"] in ("UNREADABLE", "EMPTY_TEXT")
    assert trail[-2]["counts"] == {"statements": 1, "linked": 1} and trail[-2]["fallback"] is False
    assert trail[-1]["code"] == "DONE" and trail[-1]["counts"] == {"sources": 1}
    dumped = json.dumps(trail)
    assert PAGE_SENTENCE not in dumped and "use less power" not in dumped and "utm_source" not in dumped


def test_the_trail_says_why_a_task_failed() -> None:
    status, trail = _run([], {}, search_error="SEARCH_FAILED")
    assert status == "failed"
    assert [(e["kind"], e.get("code")) for e in trail] == [
        ("started", None),
        ("search", "SEARCH_FAILED"),
        ("finished", "FAILED"),
    ]
    status, trail = _run([SearchHit("https://example.org/gone", "A", "s")], {})
    assert status == "failed"
    assert [e["kind"] for e in trail] == ["started", "search", "skip", "finished"]
    assert trail[-1]["code"] == "NO_SOURCES"


def test_a_failing_trail_never_stops_the_research() -> None:
    async def go() -> str:
        async def search(_q: str) -> list[SearchHit]:
            return [SearchHit("https://example.org/heat", "A", "s")]

        async def fetch(url: str, host: str, port: int) -> tuple[int, bytes]:
            return 200, PAGE

        async def broken(_e: Any) -> None:
            raise OSError("disk full")

        async def progress(_p: Any) -> None:
            return None

        gateway = LocalResearchGateway(RecordingAuditSink("atlas-egress"), search=search, fetch=fetch)
        return await run_task(
            TaskSpec("task-t", "heat pumps", False, gateway.issue("task-t")),
            gateway,
            ResultStore(),
            progress=progress,
            stop=asyncio.Event(),
            clock_ms=lambda: 1,
            trail=broken,
        )

    assert asyncio.run(go()) == "done"


# --- atlas-core: research.trail and task.trail.get ----------------------------------------------------------------


class _Peer:
    def __init__(self) -> None:
        self.name = "atlas-research"

    def identify(self, sock: object) -> str:
        return self.name


def test_core_keeps_entries_only_for_tasks_atlas_research_reported() -> None:
    assert "research.trail" in RESEARCH_OPS and "task.trail.get" not in RESEARCH_OPS
    assert "task.trail.get" in UI_OPS and "research.trail" not in UI_OPS

    async def go() -> None:
        base = Path(tempfile.mkdtemp(prefix="atlas-trail-", dir="/tmp"))
        try:
            hub = EventHub()
            audit = RecordingAuditSink("atlas-core")
            backend = ScriptedBackend([text_turn("ok")])
            runtime = core_runtime(backend, hub, audit, base / "core-state")
            peer = _Peer()
            control = build_control(
                backend=backend,
                hooks=UnlinkedHooks(hub),
                hub=hub,
                audit=audit,
                signer=ApprovalSigner(Ed25519PrivateKey.generate()),
                peers=peer,
                executor_socket=base / "exec.sock",
                state_dir=base / "core-state",
                runtime=runtime,
            )
            await control.start(base / "core.sock")
            research = ControlClient(base / "core.sock", lambda _e, _p: None)
            await research.connect()
            try:
                good = entry(query="overnight topic", hits=2)
                unknown = await research.call("research.trail", task_id="task-nobody", entry=good)
                assert (unknown["ok"], unknown["code"]) == (False, "UNKNOWN_TASK")

                progress = {
                    "task_id": "task-night1", "kind": "research", "status": "running", "title": "overnight topic",
                    "redacted": False, "step": 1, "unattended": True,
                    "budget": {"steps": 25, "time_s": 600, "tokens": 200_000, "bytes": 20_000_000},
                    "used": {"steps": 1, "time_s": 1, "tokens": 0, "bytes": 0},
                }  # fmt: skip
                assert (await research.call("research.progress", payload=progress))["ok"]
                assert (await research.call("research.trail", task_id="task-night1", entry=good))["ok"]
                bad = await research.call("research.trail", task_id="task-night1", entry=entry(text="page words"))
                assert (bad["ok"], bad["code"]) == (False, "INVALID_MESSAGE")
                not_mine = await research.call("task.trail.get", task_id="task-night1")
                assert not_mine["ok"] is False  # atlas-research can't read trails

                peer.name = "atlas-ui"
                ui = ControlClient(base / "core.sock", lambda _e, _p: None)
                await ui.connect()
                try:
                    got = await ui.call("task.trail.get", task_id="task-night1")
                    assert got["ok"] and got["truncated"] is False and got["entries"] == [good]
                    missing = await ui.call("task.trail.get", task_id="task-nobody")
                    assert (missing["ok"], missing["code"]) == (False, "UNKNOWN_TASK")
                    forged = await ui.call("research.trail", task_id="task-night1", entry=good)
                    assert forged["ok"] is False  # atlas-ui can't write trails
                finally:
                    await ui.close()
            finally:
                await research.close()
                await control.stop()
            assert (base / "core-state" / "research-trail.jsonl").exists()
        finally:
            shutil.rmtree(base, ignore_errors=True)

    asyncio.run(go())


# --- atlas-ui: who may read it ---------------------------------------------------------------------------------------


def test_task_trail_is_withheld_in_privacy_mode() -> None:
    assert "task.trail" in privacy.WITHHELD_TYPES
    assert privacy.filter_outgoing("task.trail", {"task_id": "t", "entries": [], "truncated": False}, True, 0) is None


def test_a_remote_device_reads_a_trail_and_the_kiosk_cannot() -> None:
    async def go() -> None:
        async with Stack() as s:
            research = s.core.runtime.research
            research.trail = TrailStore(s.dir / "trail")
            task = await research.enqueue("heat pumps", unattended=False)
            research.note_trail(task.task_id, entry(query="heat pumps", hits=3))

            remote = await s.ws(await s.pair("remote"))
            result = await remote.request("task.trail.get", {"task_id": task.task_id})
            assert result["ok"], result
            trail = (await remote.recv_until(lambda f: f["type"] == "task.trail"))["payload"]
            assert trail["task_id"] == task.task_id and trail["truncated"] is False
            assert [e["kind"] for e in trail["entries"]] == ["queued", "search"]

            missing = await remote.request("task.trail.get", {"task_id": "task-000000000000"})
            assert (missing["ok"], missing["code"]) == (False, "UNKNOWN_TASK")

            kiosk = await s.ws(await s.pair("kiosk"))
            refused = await kiosk.request("task.trail.get", {"task_id": task.task_id})
            assert (refused["ok"], refused["code"]) == (False, "FORBIDDEN_DEVICE")
            await asyncio.sleep(0.05)
            assert "task.trail" not in kiosk.types()

            assert (await remote.request("privacy.set", {"on": True}))["ok"]
            private = await remote.request("task.trail.get", {"task_id": task.task_id})
            assert (private["ok"], private["code"]) == (False, "PRIVACY_MODE")

    asyncio.run(go())


def test_at_most_60_trail_requests_a_minute() -> None:
    async def go() -> None:
        async with Stack() as s:
            remote = await s.ws(await s.pair("remote"))
            codes = [(await remote.request("task.trail.get", {"task_id": "task-x"}))["code"] for _ in range(61)]
            assert codes[:60] == ["UNKNOWN_TASK"] * 60 and codes[60] == "RATE_LIMITED"

    asyncio.run(go())


# --- the mock server ---------------------------------------------------------------------------------------------------


def _task(status: str, *, step: int) -> Json:
    return {
        "task_id": "task-mock1", "kind": "research", "status": status, "title": "heat pumps", "redacted": False,
        "step": step, "budget": {"steps": 25, "time_s": 60, "tokens": 0, "bytes": 0},
        "used": {"steps": step, "time_s": 30, "tokens": 0, "bytes": 0}, "unattended": False,
    }  # fmt: skip


@pytest.mark.parametrize(("status", "step"), [("queued", 0), ("running", 3), ("done", 6), ("failed", 1), ("killed", 2)])
def test_the_mock_trail_matches_the_contract_for_every_status(status: str, step: int) -> None:
    contract = Contract.load()
    payload = mock_trail(_task(status, step=step), 2_000_000)
    contract.validate("server", {"v": 1, "type": "task.trail", "seq": 1, "ts": 1, "payload": payload})
    kinds = [e["kind"] for e in payload["entries"]]
    assert kinds[0] == "queued"
    assert (kinds[-1] == "finished") == (status in ("done", "failed", "killed"))
