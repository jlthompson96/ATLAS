"""KS-1 end to end (PLAN §8, Phase 5/6 acceptance): the kill switch stops a task within 2 s and revokes its token.

The path is the real one: a paired HUD client sends ``task.kill`` or ``killswitch.all`` over TLS to atlas-ui, which
forwards it on ``core.sock`` to core's control server, which calls ``ResearchQueue.kill``. The task is stuck inside
a live fetch (``live_http_fetch_for``, a blocking socket read in a worker thread) from a local server that drips one
byte every 50 ms, so no per-socket timeout ever fires. The test measures from the HUD frame to the moment the
server sees the peer go, and checks that the task's gateway token no longer works.
"""

from __future__ import annotations

import asyncio
import contextlib
import shutil
import socket
import tempfile
import threading
import time
import urllib.parse
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import pytest

from atlas.core.auditing import RecordingAuditSink
from atlas.egress.gateway import LocalResearchGateway, live_http_fetch_for
from atlas.egress.research_api import GatewayError, SearchHit, SearchRequest
from tests.ui_support import Stack, WsClient

KS1_LIMIT_S = 2.0


class DripServer:
    """Sends headers, then one byte every 50 ms until the peer goes (bounded at 10 s so a regression fails)."""

    def __init__(self) -> None:
        self.server = socket.socket()
        self.server.bind(("127.0.0.1", 0))
        self.server.listen(1)
        self.port = self.server.getsockname()[1]
        self.connected = threading.Event()
        self.peer_gone = threading.Event()
        self.gone_at = 0.0
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self) -> None:
        conn, _ = self.server.accept()
        self.connected.set()
        with conn:
            conn.recv(4096)
            try:
                conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: text/html\r\nContent-Length: 100000\r\n\r\n")
                stop = time.monotonic() + 10.0
                while time.monotonic() < stop:
                    conn.sendall(b"x")
                    time.sleep(0.05)
            except OSError:
                self.gone_at = time.monotonic()
                self.peer_gone.set()

    @property
    def url(self) -> str:
        return f"http://drip.example:{self.port}/page"


def _parse_any_port(url: str) -> Any:
    parts = urllib.parse.urlsplit(url)
    return SimpleNamespace(
        url=url, scheme=parts.scheme, host=parts.hostname, port=parts.port, path=parts.path, query=""
    )


@contextlib.contextmanager
def _route_to(drip: DripServer) -> Iterator[None]:
    """``drip.example`` resolves to the local drip server; nothing else about the gateway changes."""

    def fake_getaddrinfo(host: str, port: int, *args: object, **kwargs: object) -> list[Any]:
        return [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("127.0.0.1", port))]

    with (
        patch("atlas.egress.gateway.socket.getaddrinfo", side_effect=fake_getaddrinfo),
        patch("atlas.egress.gateway.is_public_address", return_value=True),
        patch("atlas.egress.gateway.parse_http_url", side_effect=_parse_any_port),
    ):
        yield


def _gateway(drip: DripServer) -> LocalResearchGateway:
    async def search(query: str) -> list[SearchHit]:
        return [SearchHit(drip.url, "A slow page", "drips forever")]

    return LocalResearchGateway(RecordingAuditSink("atlas-egress"), search=search, fetch=live_http_fetch_for())


async def _start_stuck_task(s: Stack, drip: DripServer) -> tuple[str, str]:
    queue = s.core.runtime.research
    task = await queue.enqueue("how do slow pages behave", unattended=False)
    token = queue._active[task.task_id].token
    for _ in range(200):  # up to 10 s for the runner to search and start the fetch
        if drip.connected.is_set():
            break
        await asyncio.sleep(0.05)
    assert drip.connected.is_set(), "the research task never reached the fetch"
    await asyncio.sleep(0.3)  # well inside the blocking read
    return task.task_id, token


async def _assert_killed(s: Stack, client: WsClient, task_id: str, token: str, pressed: float) -> float:
    await client.wait_for(
        lambda f: (
            f["type"] == "task.progress" and f["payload"]["task_id"] == task_id and f["payload"]["status"] == "killed"
        ),
        KS1_LIMIT_S,
    )
    hud_saw_killed = time.monotonic() - pressed
    with pytest.raises(GatewayError) as revoked:
        await s.core.runtime.research._gateway.search(SearchRequest(task_id, "anything", token))  # type: ignore[union-attr]
    assert revoked.value.reason == "kill_switch"
    assert task_id not in s.core.runtime.research._active
    return hud_saw_killed


@pytest.mark.parametrize("frame", ["killswitch.all", "task.kill"])
def test_ks1_kill_from_the_hud_stops_a_stuck_fetch_within_2_s(frame: str) -> None:
    drip = DripServer()

    async def body() -> None:
        with _route_to(drip):
            async with Stack(research_gateway=_gateway(drip)) as s:
                client = await s.ws(await s.pair("remote"))
                task_id, token = await _start_stuck_task(s, drip)
                pressed = time.monotonic()
                ref = await client.send(frame, {"task_id": task_id} if frame == "task.kill" else {})
                result = await client.result(ref)
                assert result["ok"] is True, result
                hud_saw_killed = await _assert_killed(s, client, task_id, token, pressed)
                assert hud_saw_killed < KS1_LIMIT_S
                # The fetch thread must stop reading too, not just the asyncio task (no lingering download).
                remaining = KS1_LIMIT_S - (time.monotonic() - pressed)
                assert await asyncio.to_thread(drip.peer_gone.wait, max(remaining, 0.0)), "the fetch kept reading"
                assert drip.gone_at - pressed < KS1_LIMIT_S
                if frame == "killswitch.all":
                    await client.wait_for(lambda f: f["type"] == "alert" and f["payload"]["code"] == "KILLSWITCH")

    asyncio.run(body())


def test_ks1_revoke_over_research_socket_cancels_inflight_fetch_within_2_s() -> None:
    """KS-1 over /run/atlas/egress-research.sock: revoking a token aborts an in-flight live fetch in <2 s."""
    from atlas.audit.peercred import SockLike
    from atlas.egress.research_api import FetchRequest
    from atlas.egress.research_server import ResearchEgressServer
    from atlas.research.gateway_client import RemoteResearchGateway

    class _ResearchCreds:
        def peer_uid(self, sock: SockLike) -> int:
            return 999

    class _ResearchUsers:
        def user_name(self, uid: int) -> str | None:
            return "atlas-research" if uid == 999 else None

    drip = DripServer()
    sock_dir = Path(tempfile.mkdtemp(prefix="atlas-ks1-", dir="/tmp"))
    sock_path = sock_dir / "egress-research.sock"

    async def body() -> None:
        audit = RecordingAuditSink("atlas-egress")

        async def search(query: str) -> list[SearchHit]:
            return [SearchHit(drip.url, "A slow page", "drips forever")]

        gateway = LocalResearchGateway(audit, search=search, fetch=live_http_fetch_for())
        srv = ResearchEgressServer(gateway, _ResearchCreds(), _ResearchUsers())
        await srv.start(sock_path)
        client = RemoteResearchGateway(sock_path)
        try:
            with _route_to(drip):
                token = await asyncio.to_thread(client.issue, "task-ks1-sock")
                await asyncio.to_thread(client.allow_url, "task-ks1-sock", drip.url)
                fetch_task = asyncio.create_task(client.fetch(FetchRequest("task-ks1-sock", drip.url, token)))
                for _ in range(200):
                    if drip.connected.is_set():
                        break
                    await asyncio.sleep(0.05)
                assert drip.connected.is_set(), "the socket fetch never reached the drip server"
                await asyncio.sleep(0.2)
                pressed = time.monotonic()
                await asyncio.to_thread(client.revoke, token)
                with pytest.raises(GatewayError) as exc:
                    await asyncio.wait_for(fetch_task, KS1_LIMIT_S)
                elapsed = time.monotonic() - pressed
                assert exc.value.code == "KILLED"
                assert exc.value.reason == "kill_switch"
                assert elapsed < KS1_LIMIT_S
                remaining = KS1_LIMIT_S - elapsed
                assert await asyncio.to_thread(drip.peer_gone.wait, max(remaining, 0.0)), "the fetch kept reading"
                assert drip.gone_at - pressed < KS1_LIMIT_S
                assert any(r.get("egress", {}).get("block_reason") == "kill_switch" for r in audit.records)
        finally:
            await srv.close()

    try:
        asyncio.run(body())
    finally:
        shutil.rmtree(sock_dir, ignore_errors=True)


def test_ks1_revoke_over_research_socket_cancels_inflight_search_within_2_s() -> None:
    """KS-1 over /run/atlas/egress-research.sock: revoking a token cancels an in-flight search in <2 s."""
    from atlas.audit.peercred import SockLike
    from atlas.egress.research_api import SearchRequest
    from atlas.egress.research_server import ResearchEgressServer
    from atlas.research.gateway_client import RemoteResearchGateway

    class _ResearchCreds:
        def peer_uid(self, sock: SockLike) -> int:
            return 999

    class _ResearchUsers:
        def user_name(self, uid: int) -> str | None:
            return "atlas-research" if uid == 999 else None

    sock_dir = Path(tempfile.mkdtemp(prefix="atlas-ks1s-", dir="/tmp"))
    sock_path = sock_dir / "egress-research.sock"

    async def body() -> None:
        audit = RecordingAuditSink("atlas-egress")
        started = asyncio.Event()

        async def slow_search(query: str) -> list[SearchHit]:
            started.set()
            await asyncio.sleep(10.0)
            return []

        gateway = LocalResearchGateway(audit, search=slow_search)
        srv = ResearchEgressServer(gateway, _ResearchCreds(), _ResearchUsers())
        await srv.start(sock_path)
        client = RemoteResearchGateway(sock_path)
        try:
            token = await asyncio.to_thread(client.issue, "task-ks1-search")
            search_task = asyncio.create_task(client.search(SearchRequest("task-ks1-search", "slow query", token)))
            await asyncio.wait_for(started.wait(), 2.0)
            pressed = time.monotonic()
            await asyncio.to_thread(client.revoke, token)
            with pytest.raises(GatewayError) as exc:
                await asyncio.wait_for(search_task, KS1_LIMIT_S)
            assert exc.value.code == "KILLED"
            assert exc.value.reason == "kill_switch"
            assert time.monotonic() - pressed < KS1_LIMIT_S
            assert any(r.get("egress", {}).get("block_reason") == "kill_switch" for r in audit.records)
        finally:
            await srv.close()

    try:
        asyncio.run(body())
    finally:
        shutil.rmtree(sock_dir, ignore_errors=True)
