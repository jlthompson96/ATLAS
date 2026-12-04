"""``python -m atlas.research``: Pi research sandbox entrypoint (``PrivateNetwork=yes``).

Connects to ``/run/atlas/core.sock`` and ``/run/atlas/egress-research.sock``
(``contracts/services.md`` 1.9.0).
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
from atlas.research.schedule_store import ScheduleStore
from atlas.research.service import ResearchService
from atlas.service_runtime import DEFAULT_CORE_SOCKET, ServiceError

log = logging.getLogger("atlas.research")

DEFAULT_STATE_DIR: Final = Path("/var/lib/atlas/research")


async def _run(args: argparse.Namespace) -> int:
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        with contextlib.suppress(NotImplementedError):
            loop.add_signal_handler(sig, stop.set)

    state_dir = Path(args.state_dir)
    schedules = ScheduleStore(state_dir / "research-schedules.sqlite3")
    gateway = RemoteResearchGateway(Path(args.egress_socket))
    service = ResearchService(
        gateway,
        schedules,
        core_socket=Path(args.core_socket),
    )
    await service.start()
    log.info("atlas-research sandbox ready (egress=%s, state=%s)", args.egress_socket, state_dir)
    try:
        await stop.wait()
    finally:
        await service.stop()
        schedules.close()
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
