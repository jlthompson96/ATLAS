"""The Egress / audit panel on the Mac dev server: real counts from the JSONL chains, and PT-13 (an edited, deleted
or reordered record shows CHAIN BROKEN)."""

from __future__ import annotations

import asyncio
import json
import logging
import os
from pathlib import Path
from typing import Any

import pytest

from atlas.audit.status import (
    DAY_MS,
    EGRESS_UP_MS,
    AuditStatus,
    Tally,
    egress_events,
    panel_payload,
    status_from_reply,
    tally,
)
from atlas.core.audit_panel import AuditPanelPoller
from atlas.core.auditing import JsonlAuditSink, check_jsonl_chain, jsonl_status, tool_call_record
from atlas.policy.types import Context
from atlas.ui_server.dev import demo_frames
from atlas.ui_server.privacy import redact_panel
from tests.core_support import validate_event

NOW = 1_800_000_000_000


def egress(decision: str, *, task_id: str = "t1", reason: str | None = None) -> dict[str, Any]:
    body: dict[str, Any] = {
        "caller": "atlas-research",
        "mode": "fetch",
        "host": "example.org",
        "decision": decision,
        "task_id": task_id,
    }
    if reason:
        body["block_reason"] = reason
    status = "ok" if decision == "allowed" else "denied"
    return {"kind": "egress", "context": "system", "egress": body, "result": {"status": status}}


def tool_call() -> dict[str, Any]:
    return tool_call_record(
        context=Context.INTERACTIVE, correlation_id="c1", tool="mail.search", args={"q": "x"}, status="ok"
    )


def write(directory: Path, actor: str, records: list[dict[str, Any]], *, start: int = NOW - 1000) -> Path:
    clock = iter(range(start, start + 1000))
    sink = JsonlAuditSink(actor, directory, clock_ms=lambda: next(clock))
    for record in records:
        asyncio.run(sink.append(record))
    return sink.path


def lines(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text().splitlines()]


def rewrite(path: Path, records: list[dict[str, Any]]) -> None:
    path.write_text("".join(json.dumps(r, sort_keys=True, separators=(",", ":")) + "\n" for r in records))


@pytest.fixture
def audit_dir(tmp_path: Path) -> Path:
    return tmp_path / "audit"


# --- counting -------------------------------------------------------------------------------------


def test_counts_records_and_egress_decisions_across_files(audit_dir: Path) -> None:
    write(audit_dir, "atlas-core", [tool_call(), tool_call()])
    write(audit_dir, "atlas-egress", [egress("allowed"), egress("allowed"), egress("blocked", reason="denylisted")])
    status = jsonl_status(audit_dir, NOW)
    assert status == AuditStatus("ok", "down", Tally(records=5, allowed=2, blocked=1), last_verified_at=NOW)


def test_only_the_last_day_is_counted_but_old_files_are_still_checked(audit_dir: Path) -> None:
    old = write(audit_dir, "atlas-egress", [egress("allowed")], start=NOW - DAY_MS - 5000)
    write(audit_dir, "atlas-egress", [egress("blocked", reason="limit")], start=NOW - 10)
    assert jsonl_status(audit_dir, NOW).tally == Tally(records=1, allowed=0, blocked=1)
    records = lines(old)
    records[0]["egress"]["host"] = "example.com"
    rewrite(old, records)
    assert jsonl_status(audit_dir, NOW).chain == "broken"


def test_a_suppressed_aggregate_counts_as_the_denials_it_stands_for() -> None:
    record = {"ts": NOW, **egress("blocked", task_id="suppressed-40", reason="not_allowlisted")}
    assert egress_events(record) == 40
    assert tally([record], NOW) == Tally(records=1, allowed=0, blocked=40)
    assert egress_events({"egress": {"task_id": "suppressed-x"}}) == 1
    assert egress_events({"egress": {"task_id": "suppressed-0"}}) == 1


def test_nothing_written_yet_is_ok_with_no_records(audit_dir: Path) -> None:
    assert jsonl_status(audit_dir, NOW) == AuditStatus("ok", "down", Tally(), last_verified_at=NOW)


# --- PT-13 on the Mac -----------------------------------------------------------------------------


@pytest.mark.parametrize("damage", ["edit", "edit_and_rehash", "delete", "swap", "garbage", "other_actor"])
def test_any_tampering_breaks_the_chain(audit_dir: Path, damage: str) -> None:
    path = write(audit_dir, "atlas-egress", [egress("allowed"), egress("allowed"), egress("allowed")])
    records = lines(path)
    if damage == "edit":
        records[1]["egress"]["decision"] = "blocked"
    elif damage == "edit_and_rehash":
        from atlas.audit.record import record_hash

        records[1]["egress"]["host"] = "example.com"
        records[1]["hash"] = record_hash(records[1])  # the next record's prev_hash no longer matches
    elif damage == "delete":
        del records[1]
    elif damage == "swap":
        records[0], records[1] = records[1], records[0]
    elif damage == "other_actor":
        path = path.rename(path.with_name(path.name.replace("atlas-egress", "atlas-core")))
    if damage == "garbage":
        path.write_text(path.read_text() + "{not json}\n")
    elif damage != "other_actor":
        rewrite(path, records)
    assert jsonl_status(audit_dir, NOW).chain == "broken"


def test_a_torn_last_line_is_a_write_in_progress(audit_dir: Path) -> None:
    path = write(audit_dir, "atlas-egress", [egress("allowed")])
    with path.open("a") as handle:
        handle.write('{"kind":"egr')
    assert check_jsonl_chain(path, "atlas-egress", NOW - DAY_MS) == ("ok", Tally(records=1, allowed=1, blocked=0))


def test_stray_files_break_the_chain_but_dotfiles_are_ignored(audit_dir: Path) -> None:
    write(audit_dir, "atlas-core", [tool_call()])
    (audit_dir / ".DS_Store").write_bytes(b"\0")
    assert jsonl_status(audit_dir, NOW).chain == "ok"
    (audit_dir / "notes.txt").write_text("x")
    assert jsonl_status(audit_dir, NOW).chain == "broken"


def test_a_symlinked_chain_is_broken(audit_dir: Path, tmp_path: Path) -> None:
    real = write(tmp_path / "elsewhere", "atlas-core", [tool_call()])
    audit_dir.mkdir()
    (audit_dir / real.name).symlink_to(real)
    assert jsonl_status(audit_dir, NOW).chain == "broken"


def test_an_unreadable_file_is_unverified_not_ok(audit_dir: Path) -> None:
    path = write(audit_dir, "atlas-core", [tool_call()])
    path.chmod(0)
    if os.access(path, os.R_OK):  # root reads it anyway: nothing to test
        path.chmod(0o600)
        pytest.skip("running as root")
    try:
        status = jsonl_status(audit_dir, NOW)
    finally:
        path.chmod(0o600)
    assert status.chain == "unverified"
    assert status.last_verified_at is None


# --- the panel ------------------------------------------------------------------------------------


@pytest.mark.parametrize("chain", ["ok", "broken", "unverified"])
def test_the_payload_is_a_valid_public_panel_update(chain: str) -> None:
    status = AuditStatus(chain, "down", Tally(3, 2, 1), last_verified_at=NOW - 5)  # type: ignore[arg-type]
    payload = panel_payload(status, NOW)
    validate_event("panel.update", payload)
    assert payload["data"] == {
        "egress": {"proxy": "down", "allowed_24h": 2, "blocked_24h": 1},
        "audit": {"chain": chain, "records_24h": 3, "last_verified_at": NOW - 5},
    }
    assert redact_panel(payload, NOW) == payload  # shown in privacy mode too
    validate_event("panel.update", panel_payload(AuditStatus("unverified", "up", Tally()), NOW))


def test_the_poller_publishes_and_alerts_on_a_break_once(caplog: pytest.LogCaptureFixture) -> None:
    published: list[dict[str, Any]] = []
    states = iter(["ok", "broken", "broken"])

    async def check() -> AuditStatus:
        return AuditStatus(next(states), "down", Tally(), last_verified_at=NOW)  # type: ignore[arg-type]

    async def publish(payload: dict[str, Any]) -> None:
        published.append(payload)

    alerts: list[dict[str, Any]] = []

    async def alert(payload: dict[str, Any]) -> None:
        alerts.append(payload)

    poller = AuditPanelPoller(check, publish, clock_ms=lambda: NOW, alert=alert)

    async def three() -> None:
        for _ in range(3):
            await poller.refresh()

    with caplog.at_level(logging.ERROR, logger="atlas.core.audit_panel"):
        asyncio.run(three())
    assert [p["data"]["audit"]["chain"] for p in published] == ["ok", "broken", "broken"]
    assert len(caplog.records) == 1
    (only,) = alerts
    assert only["code"] == "AUDIT_CHAIN_BROKEN" and only["level"] == "critical"
    validate_event("alert", only)


def test_the_poller_alerts_once_when_the_proxy_turns_down() -> None:
    published: list[dict[str, Any]] = []
    proxies = iter(["up", "down", "down"])

    async def check() -> AuditStatus:
        return AuditStatus("ok", next(proxies), Tally(), last_verified_at=NOW)  # type: ignore[arg-type]

    async def publish(payload: dict[str, Any]) -> None:
        published.append(payload)

    alerts: list[dict[str, Any]] = []

    async def alert(payload: dict[str, Any]) -> None:
        alerts.append(payload)

    poller = AuditPanelPoller(check, publish, clock_ms=lambda: NOW, alert=alert)

    async def three() -> None:
        for _ in range(3):
            await poller.refresh()

    asyncio.run(three())
    assert [p["data"]["egress"]["proxy"] for p in published] == ["up", "down", "down"]
    (only,) = alerts
    assert only["code"] == "EGRESS_DOWN" and only["level"] == "warn"
    validate_event("alert", only)


def test_a_failed_check_republishes_the_last_panel_as_stale() -> None:
    published: list[dict[str, Any]] = []

    async def check() -> AuditStatus:
        return AuditStatus("ok", "up", Tally(1, 1, 0), last_verified_at=NOW)

    async def publish(payload: dict[str, Any]) -> None:
        published.append(payload)

    poller = AuditPanelPoller(check, publish, clock_ms=lambda: NOW + 50)
    asyncio.run(poller.refresh())
    asyncio.run(poller.publish_failure())
    assert published[0]["data"]["egress"]["proxy"] == "up"
    assert "stale_since" not in published[0]
    assert published[1]["stale_since"] == NOW + 50
    assert published[1]["data"] == published[0]["data"]
    validate_event("panel.update", published[1])


def test_the_poller_survives_a_failing_check() -> None:
    calls = 0
    published: list[dict[str, Any]] = []

    async def check() -> AuditStatus:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise RuntimeError("boom")
        raise asyncio.CancelledError

    async def publish(payload: dict[str, Any]) -> None:
        published.append(payload)

    poller = AuditPanelPoller(check, publish, clock_ms=lambda: NOW, refresh_s=0)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(poller.run())
    assert calls == 2
    assert published[0]["data"]["audit"]["chain"] == "unverified"
    assert published[0]["data"]["egress"]["proxy"] == "down"


def test_status_from_reply_marks_proxy_up_within_the_heartbeat_window() -> None:
    reply = {
        "ok": True,
        "chain": "ok",
        "records_24h": 4,
        "egress_allowed_24h": 2,
        "egress_blocked_24h": 1,
        "last_verified_at": NOW - 10,
        "egress_seen_at": NOW - (EGRESS_UP_MS - 1),
    }
    status = status_from_reply(reply, NOW)
    assert status == AuditStatus("ok", "up", Tally(4, 2, 1), last_verified_at=NOW - 10)
    stale = status_from_reply({**reply, "egress_seen_at": NOW - EGRESS_UP_MS - 1}, NOW)
    assert stale.proxy == "down"
    assert status_from_reply({"chain": "nope", "records_24h": -1}, NOW).chain == "unverified"


def test_the_dev_server_never_shows_the_sample_audit_panel() -> None:
    for real_model in (False, True):
        frames = demo_frames(real_model=real_model, demo_panels=True)
        assert any(t == "panel.update" for t, _ in frames)
        assert not any(p.get("panel_id") == "egress_audit" for _, p in frames)
