"""``python -m atlas.integrations.health``: Withings + Oura + Hevy figures + health.sock."""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import logging
import os
import signal
import sys
import tempfile
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Final

from atlas.integrations.health.figures import (
    fetch_hevy_last_workout,
    fetch_oura_daily,
    fetch_withings_daily,
    refresh_oura_token,
    refresh_withings_token,
)
from atlas.integrations.health.server import DEFAULT_REDIRECT_URI, HealthServer, valid_redirect_uri
from atlas.service_runtime import (
    DEFAULT_CONFIG_DIR,
    DEFAULT_CORE_SOCKET,
    CoreBridge,
    ServiceError,
    credentials_dir,
    log_crash,
    read_secret_text,
    systemd_socket,
    until_stopped,
)
from atlas.uipeer import KernelPeer

log = logging.getLogger("atlas.health")

DEFAULT_SOCKET: Final = Path("/run/atlas/health.sock")
DEFAULT_STATE: Final = Path("/var/lib/atlas/health")
REFRESH_S: Final = 30 * 60
REFRESH_FILE: Final = {
    "withings": "withings-refresh-token.txt",
    "oura": "oura-refresh-token.txt",
}


def _now_ms() -> int:
    return time.time_ns() // 1_000_000


def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=str(path.parent))
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        tmp.chmod(0o600)
        tmp.replace(path)
    except Exception:
        with contextlib.suppress(OSError):
            tmp.unlink()
        raise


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
    if not (isinstance(cid, str) and isinstance(secret, str) and cid and secret):
        return None
    client = {"client_id": cid, "client_secret": secret}
    # Optional: the callback registered with this vendor's app. Withings refuses localhost and IP addresses,
    # so its app cannot register the default http://127.0.0.1 address (rotate-credentials.md).
    redirect = doc.get("redirect_uri")
    if redirect is not None:
        if not valid_redirect_uri(redirect):
            log.warning("%s: redirect_uri ignored (not an http(s) URL)", name)
        else:
            client["redirect_uri"] = redirect
    return client


def _token_from_cred(creds: Path, name: str) -> str | None:
    if not (creds / name).is_file():
        return None
    try:
        text = read_secret_text(creds, name).strip()
    except (OSError, ServiceError):
        return None
    return text or None


def _refresh_token(creds: Path, state_dir: Path, vendor: str) -> str | None:
    """Prefer a StateDirectory copy written after HUD reauth; else the seeded systemd-cred."""
    mutable = state_dir / REFRESH_FILE[vendor]
    if mutable.is_file():
        try:
            text = mutable.read_text(encoding="utf-8").strip()
            if text:
                return text
        except OSError:
            pass
    cred_name = f"{vendor}-refresh-token"
    return _token_from_cred(creds, cred_name)


def _store_refresh(state_dir: Path, vendor: str, token: str) -> None:
    if vendor not in REFRESH_FILE:
        raise OSError("unknown vendor")
    cleaned = token.strip()
    if not cleaned or len(cleaned) > 4096:
        raise OSError("bad refresh token")
    _atomic_write_text(state_dir / REFRESH_FILE[vendor], cleaned + "\n")


async def _refresh_loop(bridge: CoreBridge, creds: Path, state_dir: Path, stop: asyncio.Event) -> None:
    """Refresh every ``REFRESH_S`` until stopped. An unexpected error in one round is logged and the loop goes on."""
    while not stop.is_set():
        try:
            await _refresh_once(bridge, creds, state_dir)
        except Exception as exc:
            log_crash(log, "health refresh", exc)
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(stop.wait(), timeout=REFRESH_S)


async def _refresh_once(bridge: CoreBridge, creds: Path, state_dir: Path) -> None:
    as_of = _now_ms()
    payload: dict[str, object] = {"as_of": as_of}

    w_client = _client_json(creds, "withings-oauth-client")
    w_refresh = _refresh_token(creds, state_dir, "withings")
    if w_client and w_refresh:
        try:
            tokens = await asyncio.to_thread(
                refresh_withings_token, w_client["client_id"], w_client["client_secret"], w_refresh
            )
            if tokens["refresh_token"] != w_refresh:
                with contextlib.suppress(OSError):
                    _store_refresh(state_dir, "withings", tokens["refresh_token"])
            daily = await asyncio.to_thread(fetch_withings_daily, tokens["access_token"])
            if daily:
                payload["withings"] = daily
        except Exception:
            log.warning("withings refresh/fetch failed")

    o_client = _client_json(creds, "oura-oauth-client")
    o_refresh = _refresh_token(creds, state_dir, "oura")
    if o_client and o_refresh:
        try:
            tokens = await asyncio.to_thread(
                refresh_oura_token, o_client["client_id"], o_client["client_secret"], o_refresh
            )
            if tokens["refresh_token"] != o_refresh:
                with contextlib.suppress(OSError):
                    _store_refresh(state_dir, "oura", tokens["refresh_token"])
            daily = await asyncio.to_thread(fetch_oura_daily, tokens["access_token"])
            if daily:
                payload["oura"] = daily
        except Exception:
            log.warning("oura refresh/fetch failed")

    hevy_key = _token_from_cred(creds, "hevy-api-key")
    if hevy_key:
        try:
            daily = await asyncio.to_thread(fetch_hevy_last_workout, hevy_key)
            if daily:
                payload["hevy"] = daily
        except Exception:
            log.warning("hevy fetch failed")

    if any(k in payload for k in ("withings", "oura", "hevy")):
        try:
            await bridge.publish_health_figures(payload)
        except Exception:
            log.warning("health.figures publish failed")


async def _run(args: argparse.Namespace) -> int:
    sock = systemd_socket()
    if sock is None and args.socket is None:
        raise ServiceError("no socket from systemd and no --socket given")
    creds = credentials_dir(Path(args.credentials_dir) if args.credentials_dir else None)
    state_dir = Path(args.state_dir)
    await asyncio.to_thread(state_dir.mkdir, parents=True, exist_ok=True, mode=0o700)

    def client_for(vendor: str) -> dict[str, str] | None:
        return _client_json(creds, f"{vendor}-oauth-client")

    def store_refresh(vendor: str, token: str) -> None:
        _store_refresh(state_dir, vendor, token)

    connected = {
        "withings": _refresh_token(creds, state_dir, "withings") is not None,
        "oura": _refresh_token(creds, state_dir, "oura") is not None,
        "hevy": _token_from_cred(creds, "hevy-api-key") is not None,
    }
    redirect = str(args.redirect_uri) if args.redirect_uri else DEFAULT_REDIRECT_URI
    server = HealthServer(
        KernelPeer(),
        client_for=client_for,
        store_refresh=store_refresh,
        connected=connected,
        redirect_uri=redirect,
    )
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

    await bridge.start()
    refresh = asyncio.create_task(_refresh_loop(bridge, creds, state_dir, stop), name="health-refresh")
    try:
        return await until_stopped(stop, refresh, service="atlas-health", logger=log)
    finally:
        stop.set()
        await server.close()
        await bridge.stop()


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m atlas.integrations.health")
    ap.add_argument("--socket", default=None)
    ap.add_argument("--core-socket", default=str(DEFAULT_CORE_SOCKET))
    ap.add_argument("--credentials-dir", default=None)
    ap.add_argument("--state-dir", default=str(DEFAULT_STATE))
    ap.add_argument("--config-dir", default=str(DEFAULT_CONFIG_DIR))
    ap.add_argument(
        "--redirect-uri",
        default=DEFAULT_REDIRECT_URI,
        help="Must match the URI registered with Withings/Oura (paste flow)",
    )
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(name)s %(levelname)s %(message)s")
    try:
        return asyncio.run(_run(args))
    except ServiceError as exc:
        log.error("%s", exc)
        return 1


if __name__ == "__main__":
    sys.exit(main())
