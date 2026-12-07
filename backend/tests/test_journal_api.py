"""Mac /api/journal feed for the Settings Activity tab."""

from __future__ import annotations

import asyncio
import json
from typing import Any

from atlas.journal import InteractionJournal
from tests.ui_support import Stack


def run(coro: Any) -> Any:
    return asyncio.run(coro)


def test_journal_api_requires_pair_and_remote() -> None:
    async def go() -> None:
        async with Stack() as s:
            bare = await s.http("/api/journal")
            assert bare.status == 401

            kiosk = await s.pair("kiosk")
            denied = await s.http("/api/journal", {"Cookie": kiosk})
            assert denied.status == 403

            # Default UiServer journal is empty but available for a remote device.
            remote = await s.pair("remote")
            empty = await s.http("/api/journal", {"Cookie": remote})
            assert empty.status == 200, empty.body
            assert json.loads(empty.body)["entries"] == []

            # Explicitly disabled → 404.
            s.server.journal = None
            missing = await s.http("/api/journal", {"Cookie": remote})
            assert missing.status == 404

    run(go())


def test_journal_records_core_events_via_apply() -> None:
    """Pi path: events from atlas-core go through ``_apply``, which must fill Activity."""

    async def go() -> None:
        async with Stack() as s:
            cookie = await s.pair("remote")
            s.server._apply(
                "transcript.final",
                {"role": "user", "text": "hello from core", "turn_id": "t-core"},
            )
            reply = await s.http("/api/journal", {"Cookie": cookie})
            assert reply.status == 200, reply.body
            entries = json.loads(reply.body)["entries"]
            assert len(entries) == 1
            assert entries[0]["type"] == "transcript.final"
            assert entries[0]["payload"]["text"] == "hello from core"

    run(go())


def test_journal_api_returns_parsed_entries() -> None:
    async def go() -> None:
        async with Stack() as s:
            journal = InteractionJournal(s.dir / "journal", clock_ms=lambda: 1_700_000_000_000)
            journal.append(
                "transcript.final",
                {"role": "user", "text": "hello saturn", "turn_id": "t1"},
            )
            journal.append(
                "task.progress",
                {"task_id": "r1", "status": "running", "step": "search", "title": "Saturn"},
            )
            s.server.journal = journal

            cookie = await s.pair("remote")
            reply = await s.http("/api/journal?limit=10", {"Cookie": cookie})
            assert reply.status == 200, reply.body
            data = json.loads(reply.body)
            assert data["ok"] is True
            assert len(data["entries"]) == 2
            # Newest first.
            assert data["entries"][0]["type"] == "task.progress"
            assert "Saturn" in data["entries"][0]["summary"]
            assert data["entries"][1]["type"] == "transcript.final"
            assert data["entries"][1]["payload"]["text"] == "hello saturn"

            filtered = await s.http("/api/journal?type=transcript.final", {"Cookie": cookie})
            assert filtered.status == 200
            only = json.loads(filtered.body)["entries"]
            assert len(only) == 1
            assert only[0]["type"] == "transcript.final"

    run(go())


def test_journal_api_refuses_a_device_in_privacy_mode() -> None:
    """Review F1: the server refuses, not only the HUD, while any session of that device is in privacy mode."""

    async def go() -> None:
        async with Stack() as s:
            s.server.journal = InteractionJournal(s.dir / "journal")
            cookie = await s.pair("remote")
            assert (await s.http("/api/journal", {"Cookie": cookie})).status == 200
            client = await s.ws(cookie)
            assert (await client.request("privacy.set", {"on": True}))["ok"]
            await client.of_type("privacy.mode")
            assert (await s.http("/api/journal", {"Cookie": cookie})).status == 403
            other = await s.pair("remote")  # another device isn't affected
            assert (await s.http("/api/journal", {"Cookie": other})).status == 200

    run(go())
