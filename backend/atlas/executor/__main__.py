"""``python -m atlas.executor``: Pi approved-write executor service.

Listens on ``/run/atlas/executor.sock`` (``atlas-core`` peer only), verifies Ed25519 approval signatures against
``/etc/atlas/approval-signing.pub``, claims single-use nonces in ``/var/lib/atlas/executor/nonces.sqlite3``, writes
durable ``write_ahead`` / ``write_result`` audit records to ``/run/atlas/audit.sock``, and dispatches ``email.send``
/ ``discord.post`` via ``$CREDENTIALS_DIRECTORY`` through CONNECT port 3133.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import logging
import signal
import sys
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Final

from atlas.audit.client import DEFAULT_SOCKET as AUDIT_SOCKET
from atlas.audit.client import AuditClient
from atlas.audit.peercred import KernelPeerCredentials, PasswdDirectory
from atlas.executor.approval_record import ApprovalKeyError, load_public_key
from atlas.executor.senders import DiscordPoster, GmailSender
from atlas.executor.server import ExecutorServer
from atlas.executor.service import Executor
from atlas.executor.verify import ApprovalVerifier, NonceStore
from atlas.service_runtime import (
    DEFAULT_CONFIG_DIR,
    ServiceError,
    SystemdCredsStore,
    credentials_dir,
    systemd_socket,
)

log = logging.getLogger("atlas.executor")

DEFAULT_STATE_DIR: Final = Path("/var/lib/atlas/executor")
DEFAULT_SOCKET: Final = Path("/run/atlas/executor.sock")
DEFAULT_PUBKEY: Final = Path("/etc/atlas/approval-signing.pub")


def _now_ms() -> int:
    return time.time_ns() // 1_000_000


async def _run(args: argparse.Namespace) -> int:
    sock = systemd_socket()
    if sock is None and args.socket is None:
        raise ServiceError("no socket from systemd and no --socket given")
    creds = credentials_dir(Path(args.credentials_dir) if args.credentials_dir else None)
    state_dir = Path(args.state_dir)
    await asyncio.to_thread(state_dir.mkdir, parents=True, exist_ok=True, mode=0o700)
    try:
        pubkey = load_public_key(Path(args.pubkey))
    except ApprovalKeyError as exc:
        raise ServiceError(str(exc)) from None

    store = SystemdCredsStore(creds, state_dir=state_dir, config_dir=Path(args.config_dir))
    nonces = NonceStore(state_dir / "nonces.sqlite3")
    audit = AuditClient(Path(args.audit_socket))
    verifier = ApprovalVerifier(pubkey, nonces, _now_ms)
    senders = {
        GmailSender.kind: GmailSender(store, clock_ms=_now_ms),
        DiscordPoster.kind: DiscordPoster(store),
    }
    executor = Executor(verifier, audit, senders, owner_config=Path(args.config_dir))
    server = ExecutorServer(executor, KernelPeerCredentials(), PasswdDirectory())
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
        await audit.close()
        nonces.close()
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m atlas.executor")
    ap.add_argument("--socket", default=None, help="listen path when not socket-activated")
    ap.add_argument("--pubkey", default=str(DEFAULT_PUBKEY))
    ap.add_argument("--audit-socket", default=str(AUDIT_SOCKET))
    ap.add_argument("--credentials-dir", default=None)
    ap.add_argument("--state-dir", default=str(DEFAULT_STATE_DIR))
    ap.add_argument("--config-dir", default=str(DEFAULT_CONFIG_DIR))
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(name)s %(levelname)s %(message)s")
    try:
        return asyncio.run(_run(args))
    except ServiceError as exc:
        print(f"atlas-executor: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
