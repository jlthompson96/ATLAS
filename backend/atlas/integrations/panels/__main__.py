"""``python -m atlas.integrations.panels``: Pi weather panel service (Open-Meteo via ``atlas-egress``)."""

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

from atlas.integrations.panels.poller import WeatherPoller
from atlas.integrations.panels.weather import Location
from atlas.service_runtime import DEFAULT_CONFIG_DIR, DEFAULT_CORE_SOCKET, CoreBridge, ServiceError

log = logging.getLogger("atlas.panels")

DEFAULT_STATE_DIR: Final = Path("/var/lib/atlas/panels")
WEATHER_FILE: Final = "weather.json"


def _load_location(config_dir: Path, state_dir: Path) -> Location | None:
    for path in (config_dir / WEATHER_FILE, state_dir / WEATHER_FILE):
        if not path.is_file():
            continue
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise ServiceError(f"{path} unreadable: {exc}") from None
        if not isinstance(doc, dict):
            raise ServiceError(f"{path} must be a JSON object")
        lat, lon = doc.get("lat"), doc.get("lon")
        label = doc.get("label", "")
        if not isinstance(lat, (int, float)) or not isinstance(lon, (int, float)):
            raise ServiceError(f"{path} must hold numeric lat and lon")
        if not isinstance(label, str):
            raise ServiceError(f"{path} label must be a string")
        try:
            return Location(float(lat), float(lon), label)
        except ValueError as exc:
            raise ServiceError(f"{path}: {exc}") from None
    return None


async def _run(args: argparse.Namespace) -> int:
    config_dir = Path(args.config_dir)
    state_dir = Path(args.state_dir)
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        with contextlib.suppress(NotImplementedError):
            loop.add_signal_handler(sig, stop.set)

    bridge = CoreBridge(Path(args.core_socket))
    await bridge.start()
    poller_task: asyncio.Task[None] | None = None
    active_location: Location | None = None
    warned_missing = False
    try:
        while not stop.is_set():
            loc = _load_location(config_dir, state_dir)
            if loc is None:
                if not warned_missing:
                    log.info(
                        'weather off: add %s (or %s) with {"lat": ..., "lon": ..., "label": "..."}',
                        config_dir / WEATHER_FILE,
                        state_dir / WEATHER_FILE,
                    )
                    warned_missing = True
                if poller_task is not None:
                    poller_task.cancel()
                    await asyncio.gather(poller_task, return_exceptions=True)
                    poller_task = None
                    active_location = None
            elif loc != active_location:
                warned_missing = False
                if poller_task is not None:
                    poller_task.cancel()
                    await asyncio.gather(poller_task, return_exceptions=True)
                active_location = loc
                poller = WeatherPoller(loc, bridge.publish_panel)
                poller_task = asyncio.create_task(poller.run(), name="weather-poller")
                log.info("weather poller started (label=%r)", loc.label)
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(stop.wait(), timeout=60.0)
    finally:
        if poller_task is not None:
            poller_task.cancel()
            await asyncio.gather(poller_task, return_exceptions=True)
        await bridge.stop()
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m atlas.integrations.panels")
    ap.add_argument("--core-socket", default=str(DEFAULT_CORE_SOCKET))
    ap.add_argument("--config-dir", default=str(DEFAULT_CONFIG_DIR))
    ap.add_argument("--state-dir", default=str(DEFAULT_STATE_DIR))
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(name)s %(levelname)s %(message)s")
    try:
        return asyncio.run(_run(args))
    except ServiceError as exc:
        print(f"atlas-panels: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
