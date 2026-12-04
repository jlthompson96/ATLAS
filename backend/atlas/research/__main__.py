"""``python -m atlas.research``: Pi research sandbox entrypoint (``PrivateNetwork=yes``).

Connects to ``/run/atlas/core.sock`` and ``/run/atlas/egress-research.sock``. Task dispatch from ``atlas-core``
to ``atlas-research`` awaits acceptance of ``contracts/proposals/2026-12-04-research-task-dispatch.md``.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import logging
import signal
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Final

from atlas.research.gateway_client import DEFAULT_RESEARCH_SOCKET, RemoteResearchGateway
from atlas.service_runtime import DEFAULT_CORE_SOCKET, CoreBridge, ServiceError

log = logging.getLogger("atlas.research")

DEFAULT_STATE_DIR: Final = Path("/var/lib/atlas/research")


async def _run(args: argparse.Namespace) -> int:
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        with contextlib.suppress(NotImplementedError):
            loop.add_signal_handler(sig, stop.set)

    bridge = CoreBridge(Path(args.core_socket))
    await bridge.start()
    _gateway = RemoteResearchGateway(Path(args.egress_socket))
    log.info("atlas-research sandbox ready (egress=%s)", args.egress_socket)
    try:
        await stop.wait()
    finally:
        await bridge.stop()
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m atlas.research")
    ap.add_argument("--core-socket", default=str(DEFAULT_CORE_SOCKET))
    ap.add_argument("--egress-socket", default=str(DEFAULT_RESEARCH_SOCKET))
    ap.add_argument("--state-dir", default=str(DEFAULT_STATE_DIR))
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(name)s %(levelname)s %(message)s")
    try:
        return asyncio.run(_run(args))
    except ServiceError as exc:
        print(f"atlas-research: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
