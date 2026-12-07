"""``python -m atlas.egress``: run the CONNECT proxy (one loopback listener per caller)."""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import signal
import sys
from pathlib import Path

from atlas.audit.client import DEFAULT_SOCKET, AuditClient, AuditError
from atlas.audit.peercred import KernelPeerCredentials, PasswdDirectory
from atlas.egress.addresses import parse_networks
from atlas.egress.config import DEFAULT_CONFIG, ConfigError, load_config
from atlas.egress.gateway import (
    LocalResearchGateway,
    live_http_fetch_for,
    normalize_searx_base_url,
    searx_search,
)
from atlas.egress.proxy import EgressProxy
from atlas.egress.research_api import GatewayError, SearchHit
from atlas.egress.research_server import ResearchEgressServer
from atlas.service_runtime import ServiceError, systemd_socket

log = logging.getLogger("atlas.egress")
HEARTBEAT_EVERY_S = 30.0


async def _no_search(_query: str) -> list[SearchHit]:
    raise GatewayError("SEARCH_UNCONFIGURED", reason="limit")


async def _heartbeat_loop(audit: AuditClient, stop: asyncio.Event) -> None:
    """Tell atlas-audit the proxy is up (services.md 1.11.0). First beat is immediate after listeners bind."""
    while not stop.is_set():
        try:
            await audit.heartbeat()
        except AuditError as exc:
            log.warning("audit heartbeat refused: %s", exc.code)
        except Exception:
            log.exception("audit heartbeat failed")
        try:
            await asyncio.wait_for(stop.wait(), HEARTBEAT_EVERY_S)
            return
        except TimeoutError:
            continue


async def _run(config_path: Path, audit_socket: Path, research_socket: Path | None, searx_url: str | None) -> int:
    try:
        config = load_config(config_path)
    except ConfigError as exc:
        print(f"invalid egress configuration: {exc}", file=sys.stderr)
        return 2
    try:
        sock = systemd_socket()
    except ServiceError as exc:
        print(f"invalid systemd research socket: {exc}", file=sys.stderr)
        return 2
    audit = AuditClient(audit_socket)
    try:
        lan_prefixes = parse_networks(os.environ.get("ATLAS_EGRESS_LAN_PREFIXES", ""))
    except ValueError as exc:
        print(f"invalid ATLAS_EGRESS_LAN_PREFIXES: {exc}", file=sys.stderr)
        return 2
    proxy = EgressProxy(config, audit, extra_forbidden=lan_prefixes)
    try:
        ports = await proxy.start()
    except OSError as exc:
        print(f"cannot bind the proxy listeners: {exc}", file=sys.stderr)
        return 2
    logging.getLogger("atlas.egress").info("listening on %s", {caller: ports[caller] for caller in sorted(ports)})

    research_srv: ResearchEgressServer | None = None
    if sock is not None or research_socket is not None:
        raw_searx = searx_url or os.environ.get("ATLAS_SEARX_URL", "").strip()
        if raw_searx:
            try:
                searx_base = normalize_searx_base_url(raw_searx)
            except ValueError as exc:
                print(f"invalid SearXNG URL: {exc}", file=sys.stderr)
                await proxy.close()
                await audit.close()
                return 2
            search_fn = searx_search(searx_base)
        else:
            search_fn = _no_search
        raw_qlog = os.environ.get("ATLAS_RESEARCH_QUERY_LOG", "").strip()
        gateway = LocalResearchGateway(
            audit,
            search=search_fn,
            fetch=live_http_fetch_for(lan_prefixes),
            query_log_path=Path(raw_qlog) if raw_qlog else None,
        )
        research_srv = ResearchEgressServer(gateway, KernelPeerCredentials(), PasswdDirectory())
        if sock is not None:
            await research_srv.start(sock=sock)
        else:
            await research_srv.start(research_socket)

    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop.set)
    # Heartbeat starts once CONNECT listeners are bound (proposal 2026-12-07).
    beater = asyncio.create_task(_heartbeat_loop(audit, stop))
    await stop.wait()
    await beater
    if research_srv is not None:
        await research_srv.close()
    await proxy.close()
    await audit.close()
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m atlas.egress", description=__doc__)
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    parser.add_argument("--audit-socket", type=Path, default=DEFAULT_SOCKET)
    parser.add_argument("--research-socket", type=Path, default=None)
    parser.add_argument("--searx-url", default=None)
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(name)s %(levelname)s %(message)s")
    return asyncio.run(_run(args.config, args.audit_socket, args.research_socket, args.searx_url))


if __name__ == "__main__":
    sys.exit(main())
