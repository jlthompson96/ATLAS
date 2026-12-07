"""atlas-audit's read-only ``status`` and in-memory ``heartbeat`` (services.md 1.11.0)."""

from __future__ import annotations

import asyncio
import json
import tempfile
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any, ClassVar

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from atlas.audit.client import AuditClient, AuditError
from atlas.audit.log import AuditLog
from atlas.audit.peercred import PeerCredentialError, SockLike
from atlas.audit.segments import list_segments
from atlas.audit.server import AuditServer
from atlas.audit.status import EGRESS_UP_MS, status_from_reply
from atlas.audit.status_store import HEARTBEAT_MIN_GAP_S, HeartbeatRateLimited, StatusStore
from tests.conftest import Clock, egress_body, tool_call

MakeLog = Callable[..., AuditLog]


class FakeCreds:
    def __init__(self) -> None:
        self.uid = 1001

    def peer_uid(self, sock: SockLike) -> int:
        if self.uid < 0:
            raise PeerCredentialError("no credentials")
        return self.uid


class FakeUsers:
    TABLE: ClassVar[dict[int, str]] = {
        1001: "atlas-core",
        1002: "atlas-executor",
        1003: "atlas-egress",
        1004: "atlas-panels",
    }

    def user_name(self, uid: int) -> str | None:
        return self.TABLE.get(uid)


@pytest.fixture
def sock_path() -> Iterator[Path]:
    with tempfile.TemporaryDirectory(prefix="atl") as directory:
        yield Path(directory) / "audit.sock"


def run(coro: Any) -> Any:
    return asyncio.run(coro)


def line(obj: Any) -> bytes:
    return json.dumps(obj).encode() + b"\n"


async def raw_exchange(path: Path, payload: bytes) -> dict[str, Any]:
    reader, writer = await asyncio.open_unix_connection(str(path))
    try:
        writer.write(payload)
        await writer.drain()
        raw = await asyncio.wait_for(reader.readline(), 2)
        return json.loads(raw)
    finally:
        writer.close()


def test_status_store_seeds_and_notes_the_last_day(make_log: MakeLog, clock: Clock, key: Ed25519PrivateKey) -> None:
    log = make_log()
    log.append("atlas-core", tool_call(1))
    clock.advance(60)
    log.append("atlas-egress", egress_body("allowed"))
    log.append("atlas-egress", egress_body("blocked"))
    store = StatusStore(log.data_dir, public_key=key.public_key(), wall_clock_ms=clock.wall, monotonic=clock.monotonic)
    reply = store.reply()
    assert reply["chain"] == "unverified"
    assert reply["records_24h"] >= 3  # genesis + the three appends (and any checkpoints)
    assert reply["egress_allowed_24h"] == 1
    assert reply["egress_blocked_24h"] == 1
    report, event, io_error = store.run_verify()
    assert report is not None and report.ok and event is None and not io_error
    assert store.reply()["chain"] == "ok" and store.reply()["last_verified_at"] == clock.ms


def test_status_store_emits_chain_broken_only_on_change(
    make_log: MakeLog, clock: Clock, key: Ed25519PrivateKey
) -> None:
    log = make_log()
    log.append("atlas-core", tool_call(1))
    store = StatusStore(log.data_dir, public_key=key.public_key(), wall_clock_ms=clock.wall, monotonic=clock.monotonic)
    report, event, _ = store.run_verify()
    assert report is not None and report.ok and event is None and store.chain == "ok"

    _, path = list_segments(log.data_dir)[0]
    text = path.read_text()
    path.write_text(text.replace('"status":"ok"', '"status":"denied"', 1))
    report, event, _ = store.run_verify()
    assert report is not None and not report.ok and event == "chain_broken" and store.chain == "broken"
    report, event, _ = store.run_verify()
    assert report is not None and not report.ok and event is None


def test_heartbeat_is_rate_limited_and_never_written(make_log: MakeLog, clock: Clock, key: Ed25519PrivateKey) -> None:
    log = make_log()
    before = list(log.data_dir.glob("*.jsonl"))
    sizes = {p: p.stat().st_size for p in before}
    store = StatusStore(log.data_dir, public_key=key.public_key(), wall_clock_ms=clock.wall, monotonic=clock.monotonic)
    store.heartbeat()
    assert store.reply()["egress_seen_at"] == clock.ms
    with pytest.raises(HeartbeatRateLimited):
        store.heartbeat()
    clock.advance(HEARTBEAT_MIN_GAP_S)
    store.heartbeat()
    assert store.reply()["egress_seen_at"] == clock.ms
    assert {p: p.stat().st_size for p in before} == sizes


def test_status_and_heartbeat_respect_peer_roles(
    make_log: MakeLog, sock_path: Path, clock: Clock, key: Ed25519PrivateKey
) -> None:
    async def scenario() -> None:
        log = make_log()
        status = StatusStore(
            log.data_dir, public_key=key.public_key(), wall_clock_ms=clock.wall, monotonic=clock.monotonic
        )
        creds = FakeCreds()
        server = AuditServer(log, creds, FakeUsers(), status=status, verify_every_s=0, tick_interval_s=3600)
        await server.listen_path(sock_path)
        try:
            creds.uid = 1001  # atlas-core
            reply = await raw_exchange(sock_path, line({"op": "status"}))
            assert reply["ok"] is True and reply["chain"] in ("ok", "broken", "unverified")
            assert "records_24h" in reply

            creds.uid = 1003  # atlas-egress may not read status
            denied = await raw_exchange(sock_path, line({"op": "status"}))
            assert denied == {"ok": False, "code": "FORBIDDEN"}

            creds.uid = 1003
            beat = await raw_exchange(sock_path, line({"op": "heartbeat"}))
            assert beat == {"ok": True}
            assert status.reply()["egress_seen_at"] == clock.ms

            creds.uid = 1001  # atlas-core may not heartbeat
            refused = await raw_exchange(sock_path, line({"op": "heartbeat"}))
            assert refused == {"ok": False, "code": "FORBIDDEN"}

            clock.advance(HEARTBEAT_MIN_GAP_S / 2)
            creds.uid = 1003
            limited = await raw_exchange(sock_path, line({"op": "heartbeat"}))
            assert limited == {"ok": False, "code": "RATE_LIMITED"}

            # Client helpers used by atlas-core / atlas-egress.
            creds.uid = 1001
            client = AuditClient(sock_path)
            got = await client.status()
            assert status_from_reply(got, clock.ms + EGRESS_UP_MS // 2).proxy == "up"
            await client.close()
            creds.uid = 1004
            other = AuditClient(sock_path)
            with pytest.raises(AuditError) as exc:
                await other.status()
            assert exc.value.code == "FORBIDDEN"
            await other.close()
        finally:
            await server.close()

    run(scenario())


def test_status_without_a_store_is_bad_request(make_log: MakeLog, sock_path: Path) -> None:
    async def scenario() -> None:
        log = make_log()
        creds = FakeCreds()
        server = AuditServer(log, creds, FakeUsers(), tick_interval_s=3600)
        await server.listen_path(sock_path)
        try:
            creds.uid = 1001
            reply = await raw_exchange(sock_path, line({"op": "status"}))
            assert reply == {"ok": False, "code": "BAD_REQUEST"}
            creds.uid = 1003
            beat = await raw_exchange(sock_path, line({"op": "heartbeat"}))
            assert beat == {"ok": False, "code": "BAD_REQUEST"}
        finally:
            await server.close()

    run(scenario())
