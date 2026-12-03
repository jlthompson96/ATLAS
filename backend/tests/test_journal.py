"""Mac interaction journal (JSONL under .atlas-dev/journal/)."""

from __future__ import annotations

import json
import stat
from pathlib import Path

from atlas.core.control import EventHub
from atlas.journal.store import InteractionJournal
from atlas.journal.summary import summarize_entry


def test_summarize_and_api_rows(tmp_path: Path) -> None:
    journal = InteractionJournal(tmp_path, clock_ms=lambda: 42)
    journal.append("transcript.final", {"role": "assistant", "text": "hi\nthere"})
    journal.append("alert", {"alert_id": "a1", "level": "info", "code": "X", "message": "ping"})
    rows = journal.api_rows(limit=10)
    assert [r["type"] for r in rows] == ["alert", "transcript.final"]
    assert rows[1]["summary"] == "assistant: hi / there"
    assert summarize_entry("privacy.mode", {"on": True}) == "privacy on"


def test_action_journal_says_approved_or_denied(tmp_path: Path) -> None:
    journal = InteractionJournal(tmp_path, clock_ms=lambda: 100)
    journal.append(
        "action.pending",
        {
            "action_id": "act-1",
            "kind": "email.send",
            "summary": "Email myself: ATLAS E4 test",
            "redacted": False,
            "payload_canonical": "{}",
            "payload_sha256": "0" * 64,
            "provenance": {"tainted": False, "sources": []},
            "created_at": 1,
            "expires_at": 2,
        },
    )
    journal.append("action.resolved", {"action_id": "act-1", "outcome": "approved", "at": 3})
    journal.append("action.resolved", {"action_id": "act-1", "outcome": "executed", "at": 4})
    journal.append("action.resolved", {"action_id": "act-9", "outcome": "denied", "at": 5})
    rows = journal.api_rows(limit=10)
    summaries = [r["summary"] for r in rows]
    assert summaries[0] == "Denied act-9"
    assert summaries[1].startswith("Executed (email.send)")
    assert "ATLAS E4 test" in summaries[1]
    assert summaries[2].startswith("Approved (email.send)")
    assert summarize_entry("action.pending", {"kind": "email.send", "summary": "Hi"}) == (
        "Awaiting approval (email.send): Hi"
    )


def test_journal_records_transcript_and_skips_noise(tmp_path: Path) -> None:
    import asyncio

    journal = InteractionJournal(tmp_path, clock_ms=lambda: 1_700_000_000_000)
    hub = EventHub()
    hub.subscribe(journal.subscriber())

    async def body() -> None:
        await hub.emit(
            "transcript.final",
            {"utterance_id": "utt-1", "role": "user", "text": "research Saturn", "source": "text"},
        )
        await hub.emit(
            "panel.update",
            {
                "panel_id": "weather",
                "sensitivity": "public",
                "redacted": False,
                "updated_at": 1,
                "data": {},
            },
        )
        await hub.emit(
            "task.progress",
            {
                "task_id": "task-1",
                "kind": "research",
                "status": "done",
                "title": "Saturn",
                "redacted": False,
                "step": 2,
                "budget": {"steps": 25, "time_s": 600, "tokens": 1, "bytes": 1},
                "used": {"steps": 2, "time_s": 1, "tokens": 0, "bytes": 10},
                "unattended": False,
            },
        )

    asyncio.run(body())
    rows = journal.recent()
    assert [r.type for r in rows] == ["transcript.final", "task.progress"]
    assert rows[0].payload["text"] == "research Saturn"
    # File is valid JSONL.
    lines = journal.path.read_text(encoding="utf-8").strip().splitlines()
    assert len(lines) == 2 and all(json.loads(line)["type"] in ("transcript.final", "task.progress") for line in lines)


def test_purge_drops_old_lines(tmp_path: Path) -> None:
    clock = {"t": 1_000_000}

    def now() -> int:
        return clock["t"]

    journal = InteractionJournal(tmp_path, retention_days=1, clock_ms=now)
    journal.append("alert", {"alert_id": "a1", "level": "info", "code": "KILLSWITCH", "message": "old"})
    clock["t"] = 1_000_000 + 2 * 86_400_000  # two days later
    journal.append("alert", {"alert_id": "a2", "level": "info", "code": "KILLSWITCH", "message": "new"})
    removed = journal.purge_expired()
    assert removed == 0  # the second append already purged (daily, while running)
    rows = journal.recent()
    assert len(rows) == 1 and rows[0].payload["alert_id"] == "a2"


def test_journal_is_owner_only_and_never_stores_action_payloads(tmp_path: Path) -> None:
    """Review 2026-12-03: the payload of a proposed action (bodies, recipients) never reaches the journal file."""
    directory = tmp_path / "journal"
    j = InteractionJournal(directory, clock_ms=lambda: 1_000)
    j.append(
        "action.pending",
        {
            "action_id": "a" * 32,
            "kind": "email.send",
            "summary": "Reply to Dana",
            "payload_canonical": '{"to":["dana@example.com"],"body":"PRIVATE-BODY"}',
            "payload_sha256": "0" * 64,
            "redacted": False,
        },
    )
    raw = j.path.read_text()
    assert "PRIVATE-BODY" not in raw and "dana@example.com" not in raw and "payload_canonical" not in raw
    assert '"payload_sha256":"' + "0" * 64 in raw
    assert stat.S_IMODE(directory.stat().st_mode) == 0o700
    assert stat.S_IMODE(j.path.stat().st_mode) == 0o600
    j.purge_expired()
    assert stat.S_IMODE(j.path.stat().st_mode) == 0o600


def test_journal_tightens_an_existing_loose_file(tmp_path: Path) -> None:
    directory = tmp_path / "journal"
    directory.mkdir(mode=0o755)
    (directory / "interactions.jsonl").write_text("")
    (directory / "interactions.jsonl").chmod(0o644)
    InteractionJournal(directory)
    assert stat.S_IMODE(directory.stat().st_mode) == 0o700
    assert stat.S_IMODE((directory / "interactions.jsonl").stat().st_mode) == 0o600


def test_journal_purges_daily_while_running(tmp_path: Path) -> None:
    now = [0]
    j = InteractionJournal(tmp_path / "journal", retention_days=7, clock_ms=lambda: now[0])
    j.append("transcript.final", {"role": "user", "text": "old"})
    now[0] = 8 * 86_400_000  # eight days later, same process
    j.append("transcript.final", {"role": "user", "text": "new"})
    texts = [e.payload["text"] for e in j.iter_entries()]
    assert texts == ["new"]
