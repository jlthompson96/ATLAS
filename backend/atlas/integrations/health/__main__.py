"""``python -m atlas.integrations.health``: Withings + Oura figures + health.sock."""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import logging
import signal
import sys
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Final

from atlas.integrations.health.figures import (
    fetch_oura_daily,
    fetch_withings_daily,
    refresh_oura_token,
    refresh_withings_token,
)
from atlas.integrations.health.server import HealthServer
from atlas.service_runtime import (
    DEFAULT_CONFIG_DIR,
    DEFAULT_CORE_SOCKET,
    CoreBridge,
    ServiceError,
    credentials_dir,
    read_secret_text,
    systemd_socket,
)
from atlas.uipeer import KernelPeer

log = logging.getLogger("atlas.health")

DEFAULT_SOCKET: Final = Path("/run/atlas/health.sock")
DEFAULT_STATE: Final = Path("/var/lib/atlas/health")
REFRESH_S: Final = 30 * 60


def _now_ms() -> int:
    return time.time_ns() // 1_000_000


def _client_json(creds: Path, name: str) -> dict[str, str] | None:
    if not (creds / name).is_file():
        return None
    try:
        doc = json.loads(read_secret_text(creds, name))
    except (OSError, ValueError, ServiceError):
        return None
    if not isinstance(doc, dict):
        return None
    cid, secret = doc.get("client_id"), doc.get("client_secret")
    if isinstance(cid, str) and isinstance(secret, str) and cid and secret:
        return {"client_id": cid, "client_secret": secret}
    return None


def _token(creds: Path, name: str) -> str | None:
    if not (creds / name).is_file():
        return None
    try:
        text = read_secret_text(creds, name).strip()
    except (OSError, ServiceError):
        return None
    return text or None


async def _refresh_loop(bridge: CoreBridge, creds: Path, stop: asyncio.Event) -> None:
    while not stop.is_set():
        as_of = _now_ms()
        payload: dict[str, object] = {"as_of": as_of}

        w_client = _client_json(creds, "withings-oauth-client")
        w_refresh = _token(creds, "withings-refresh-token")
        if w_client and w_refresh:
            try:
                tokens = await asyncio.to_thread(
                    refresh_withings_token, w_client["client_id"], w_client["client_secret"], w_refresh
                )
                daily = await asyncio.to_thread(fetch_withings_daily, tokens["access_token"])
                if daily:
                    payload["withings"] = daily
            except Exception:
                log.warning("withings refresh/fetch failed")

        o_client = _client_json(creds, "oura-oauth-client")
        o_refresh = _token(creds, "oura-refresh-token")
        if o_client and o_refresh:
            try:
                tokens = await asyncio.to_thread(
                    refresh_oura_token, o_client["client_id"], o_client["client_secret"], o_refresh
                )
                daily = await asyncio.to_thread(fetch_oura_daily, tokens["access_token"])
                if daily:
                    payload["oura"] = daily
            except Exception:
                log.warning("oura refresh/fetch failed")

        if "withings" in payload or "oura" in payload:
            try:
                await bridge.publish_health_figures(payload)
            except Exception:
                log.warning("health.figures publish failed")
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(stop.wait(), timeout=REFRESH_S)


async def _run(args: argparse.Namespace) -> int:
    sock = systemd_socket()
    if sock is None and args.socket is None:
        raise ServiceError("no socket from systemd and no --socket given")
    creds = credentials_dir(Path(args.credentials_dir) if args.credentials_dir else None)
    state_dir = Path(args.state_dir)
    await asyncio.to_thread(state_dir.mkdir, parents=True, exist_ok=True, mode=0o700)

    consent: dict[str, str] = {}
    connected = {
        "withings": _token(creds, "withings-refresh-token") is not None,
        "oura": _token(creds, "oura-refresh-token") is not None,
    }
    server = HealthServer(KernelPeer(), consent_urls=consent, connected=connected)
    if sock is not None:
        await server.listen_path(sock=sock)
    else:
        await server.listen_path(Path(args.socket))

    bridge = CoreBridge(Path(args.core_socket))
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        with contextlib.suppress(NotImplementedError):
            loop.add_signal_handler(sig, stop.set)

    refresh = asyncio.create_task(_refresh_loop(bridge, creds, stop))
    try:
        await stop.wait()
    finally:
        stop.set()
        refresh.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await refresh
        await server.close()
        await bridge.stop()
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m atlas.integrations.health")
    ap.add_argument("--socket", default=None)
    ap.add_argument("--core-socket", default=str(DEFAULT_CORE_SOCKET))
    ap.add_argument("--credentials-dir", default=None)
    ap.add_argument("--state-dir", default=str(DEFAULT_STATE))
    ap.add_argument("--config-dir", default=str(DEFAULT_CONFIG_DIR))
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(name)s %(levelname)s %(message)s")
    try:
        return asyncio.run(_run(args))
    except ServiceError as exc:
        log.error("%s", exc)
        return 1


if __name__ == "__main__":
    sys.exit(main())
