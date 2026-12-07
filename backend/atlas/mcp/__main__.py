"""``python -m atlas.mcp``: Pi MCP tool bridge (weather + search enqueue)."""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import logging
import signal
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Final

from atlas.audit.peercred import KernelPeerCredentials, PasswdDirectory
from atlas.mcp.server import McpServer
from atlas.mcp.service import TOOLS, McpService
from atlas.service_runtime import DEFAULT_CONFIG_DIR, ServiceError, systemd_socket

log = logging.getLogger("atlas.mcp")

DEFAULT_SOCKET: Final = Path("/run/atlas/mcp.sock")
DEFAULT_WEATHER: Final = Path("/etc/atlas/weather.json")
DEFAULT_MCP_CONF: Final = Path("/etc/atlas/mcp.json")


def _allowlist(path: Path) -> frozenset[str] | None:
    if not path.is_file():
        return None
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        log.warning("mcp.json unreadable; allowing built-in tools only")
        return frozenset(t.name for t in TOOLS)
    if not isinstance(doc, dict):
        return frozenset(t.name for t in TOOLS)
    raw = doc.get("tools")
    if not isinstance(raw, list):
        return frozenset(t.name for t in TOOLS)
    names = {t.name for t in TOOLS}
    allowed = frozenset(x for x in raw if isinstance(x, str) and x in names)
    return allowed if allowed else frozenset(names)


async def _run(args: argparse.Namespace) -> int:
    sock = systemd_socket()
    if sock is None and args.socket is None:
        raise ServiceError("no socket from systemd and no --socket given")
    weather = Path(args.weather_json)
    service = McpService(weather_json=weather, allow=_allowlist(Path(args.config)))
    server = McpServer(service, KernelPeerCredentials(), PasswdDirectory())
    if sock is not None:
        await server.listen_path(sock=sock)
    else:
        await server.listen_path(Path(args.socket))

    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        with contextlib.suppress(NotImplementedError):
            loop.add_signal_handler(sig, stop.set)
    try:
        await stop.wait()
    finally:
        await server.close()
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m atlas.mcp")
    ap.add_argument("--socket", default=None)
    ap.add_argument("--weather-json", default=str(DEFAULT_WEATHER))
    ap.add_argument("--config", default=str(DEFAULT_MCP_CONF))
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
