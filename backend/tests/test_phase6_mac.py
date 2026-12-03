"""Phase 6 Mac: approve → real Executor → LocalDraftSender (E3; nothing leaves the machine)."""

from __future__ import annotations

import asyncio
import hashlib
import json
from pathlib import Path
from typing import Any

import pytest

from atlas.executor.senders import LocalDraftSender
from tests.test_ui_e2e import propose_email
from tests.ui_support import PIN, Stack


def run(coro: Any) -> Any:
    return asyncio.run(coro)


def test_local_draft_sender_writes_atomic_json(tmp_path: Path) -> None:
    sender = LocalDraftSender("email.send", tmp_path / "drafts", clock_ms=lambda: 1_700_000_000_000)
    payload = {
        "kind": "email.send",
        "to": ["dana@example.org"],
        "cc": [],
        "subject": "Saturday",
        "body": "See you at 2pm.",
    }

    async def go() -> None:
        out = await sender.send(payload)
        assert out.ok and out.remote_id and out.remote_id.startswith("local-draft:")
        assert len(sender.paths) == 1
        saved = json.loads(sender.paths[0].read_text(encoding="utf-8"))
        assert saved["kind"] == "email.send"
        assert saved["payload"] == payload
        assert sender.paths[0].stat().st_mode & 0o777 == 0o600

    run(go())


def test_approve_runs_real_executor_with_local_draft() -> None:
    async def go() -> None:
        async with Stack(real_executor=True) as s:
            client = await s.ws(await s.pair("remote"))
            action = await propose_email(s, client)
            assert action["kind"] == "email.send"
            sha = hashlib.sha256(action["payload_canonical"].encode()).hexdigest()
            token = await s.step_up(client, PIN)
            res = await client.request(
                "action.decide",
                {
                    "action_id": action["action_id"],
                    "decision": "approve",
                    "payload_sha256": sha,
                    "step_up_token": token,
                },
            )
            assert res["ok"] is True
            await client.wait_for(lambda f: f["type"] == "action.resolved" and f["payload"]["outcome"] == "executed")
            await s.core.control.drain()

            assert len(s.core.fake_email.sent) == 1
            sent = s.core.fake_email.sent[0]
            assert sent["kind"] == "email.send"
            assert "dana@example.org" in sent["to"]
            assert [r["kind"] for r in s.core.exec_audit.records] == ["write_ahead", "write_result"]
            dumped = json.dumps(s.core.exec_audit.records)
            assert "dana@example.org" not in dumped
            assert "Saturday" not in dumped
            assert s.core.fake_discord.sent == []
            assert (s.dir / "executor-nonces.sqlite3").is_file()
            # Review N2: approval and write-ahead are on disk before the send, not only in memory.
            on_disk = {
                path.name.split("-")[1]: [json.loads(line) for line in path.read_text().splitlines()]
                for path in (s.dir / "audit").glob("*.jsonl")
            }
            assert [r["kind"] for r in on_disk["executor"]] == ["write_ahead", "write_result"]
            assert "approval" in [r["kind"] for r in on_disk["core"]]
            assert (s.dir / "audit").stat().st_mode & 0o777 == 0o700
            raw = "".join(p.read_text() for p in (s.dir / "audit").glob("*.jsonl"))
            assert "dana@example.org" not in raw and "Saturday" not in raw

            drafts = list((s.dir / "drafts").glob("*.json"))
            assert len(drafts) == 1
            assert isinstance(s.core.fake_email, LocalDraftSender)
            assert s.core.fake_email.paths == drafts
            body = json.loads(drafts[0].read_text(encoding="utf-8"))
            assert body["payload"] == sent

    run(go())


def test_gmail_send_never_carries_atlas_resource_ids() -> None:
    """Review N6: the gmail:msg/… id being answered stays in the approval and audit, never in the mail."""
    from atlas.integrations.google.api import rfc822_for_send

    raw = rfc822_for_send(
        {
            "to": ["dana@example.org"],
            "subject": "Re: lunch",
            "body": "Saturday works.",
            "in_reply_to": "gmail:msg/18c2f01",
        }
    )
    assert b"gmail:msg" not in raw and b"X-Atlas" not in raw


def test_jsonl_audit_refuses_a_record_it_cannot_write(tmp_path: Path) -> None:
    """Review N2: no durable record, no reply; the chain head stays at the last record on disk."""
    from atlas.audit.client import AuditError
    from atlas.core.auditing import JsonlAuditSink

    sink = JsonlAuditSink("atlas-core", tmp_path / "audit", clock_ms=lambda: 1_700_000_000_000)
    record = {"kind": "system", "context": "system", "system": {"event": "service_start"}}

    async def go() -> None:
        first = await sink.append(dict(record))
        assert sink.path.stat().st_mode & 0o777 == 0o600
        sink.path.chmod(0o400)  # read-only: the next write fails
        with pytest.raises(AuditError, match="AUDIT_UNAVAILABLE"):
            await sink.append(dict(record))
        assert len(sink.records) == 1
        sink.path.chmod(0o600)
        second = await sink.append(dict(record))
        assert second.seq == first.seq + 1
        rows = [json.loads(line) for line in sink.path.read_text().splitlines()]
        assert [r["seq"] for r in rows] == [1, 2] and rows[1]["prev_hash"] == rows[0]["hash"]

    run(go())
