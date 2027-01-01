"""Mock /ws/events server for HUD development (dev machine only, never deployed).

No TLS, no device tokens: it binds to loopback and accepts browser Origins from localhost only.
Each connection gets its own session, snapshot and scenario playback. The three ``/api`` settings the HUD writes on
every connect (pin, TTS voice, speak replies) answer as atlas-ui does; the other ``/api`` routes are not mocked.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from collections.abc import Sequence
from dataclasses import dataclass
from http import HTTPStatus
from urllib.parse import parse_qs, urlsplit

from websockets.asyncio.server import Server, ServerConnection, serve
from websockets.exceptions import ConnectionClosed
from websockets.http11 import Request, Response

from atlas.core.pin import valid_pin
from atlas.ui_server.mock import scenario as sc
from atlas.ui_server.mock.session import Session
from atlas.voice.models import DEFAULT_TTS_VOICE, TTS_VOICES

log = logging.getLogger("atlas.mock")

WS_PATH = "/ws/events"
INTERACTIVE = "interactive"
ALL = "all"
LOCAL_ORIGIN = re.compile(r"^https?://(localhost|127\.0\.0\.1|\[::1\])(:\d+)?$")


@dataclass(frozen=True)
class Options:
    host: str = "127.0.0.1"
    port: int = 8765
    scenario: str = INTERACTIVE
    loop: bool = False
    speed: float = 1.0
    device_role: str = "remote"


def playlist(name: str) -> list[str]:
    if name == ALL:
        return sc.available()
    if name == INTERACTIVE:
        return []
    sc.load(name)  # fail fast on a bad name
    return [name]


async def run_session(session: Session, names: Sequence[str], loop: bool) -> None:
    """Play each scenario after a fresh setup + snapshot. With no scenarios, just the baseline."""
    if not names:
        session.apply_setup(sc.load(sc.BASELINE))
        await session.snapshot()
        return
    while True:
        for name in names:
            scenario = sc.load(name)
            session.apply_setup(scenario)
            await session.snapshot()
            log.info("playing %s (%.1f s)", name, scenario.duration_ms / 1000 / session.speed)
            await session.play(scenario)
            await session.clock.sleep_ms(1500)
        if not loop:
            return


class HttpApi:
    """What atlas-ui keeps for a device outside events.v1 (``UiServer._hud_pin``, ``_tts_voice``, ``_speak_replies``)."""

    def __init__(self, device_role: str) -> None:
        self._remote = device_role == "remote"
        self._pin: str | None = None
        self._voice: str = DEFAULT_TTS_VOICE
        self._speak = False

    def process_request(self, connection: ServerConnection, request: Request) -> Response | None:
        if request.path == WS_PATH:
            return None
        status, body = self.answer(request.path)
        response = connection.respond(status, body)
        if status is HTTPStatus.OK:
            del response.headers["Content-Type"]
            response.headers["Content-Type"] = "application/json; charset=utf-8"
        return response

    def answer(self, target: str) -> tuple[HTTPStatus, str]:
        url = urlsplit(target)
        value = parse_qs(url.query, keep_blank_values=True).get("set", [None])[0]
        if url.path == "/api/pin":
            if value is not None:
                pin = valid_pin(value.strip()) if value.strip() else None
                if value.strip() and pin is None:
                    return HTTPStatus.BAD_REQUEST, "Unknown pin\n"
                self._pin = pin
            return HTTPStatus.OK, json.dumps({"ok": True, "pin": self._pin})
        if url.path not in ("/api/tts-voice", "/api/speak-replies"):
            return HTTPStatus.NOT_FOUND, f"Use {WS_PATH}\n"
        if not self._remote:
            return HTTPStatus.FORBIDDEN, "Remote device required\n"
        if url.path == "/api/tts-voice":
            if value is not None:
                if value not in TTS_VOICES:
                    return HTTPStatus.BAD_REQUEST, "Unknown voice\n"
                self._voice = value
            voices = [{"id": v.id, "label": v.label} for v in TTS_VOICES.values()]
            return HTTPStatus.OK, json.dumps({"ok": True, "current": self._voice, "voices": voices})
        if value:
            if value not in ("on", "off"):
                return HTTPStatus.BAD_REQUEST, "set must be on or off\n"
            self._speak = value == "on"
        return HTTPStatus.OK, json.dumps({"ok": True, "speak_text_replies": self._speak})


def build_server(opts: Options) -> Server:
    """The websockets server as an async context manager (port 0 picks a free port)."""
    names = playlist(opts.scenario)

    async def handler(ws: ServerConnection) -> None:
        session = Session(ws.send, device_role=opts.device_role, speed=opts.speed)
        log.info("client connected from %s", ws.remote_address)
        player = asyncio.create_task(run_session(session, names, opts.loop))
        try:
            async for raw in ws:
                await session.handle_raw(raw)
        except ConnectionClosed:
            pass
        finally:
            player.cancel()
            await session.close()
            log.info("client disconnected (%d frames sent)", session.frames_sent)

    return serve(
        handler,
        opts.host,
        opts.port,
        process_request=HttpApi(opts.device_role).process_request,
        origins=[None, LOCAL_ORIGIN],
        max_size=256 * 1024,
    )


async def serve_forever(opts: Options) -> None:
    async with build_server(opts) as server:
        log.info("mock event server on ws://%s:%d%s (scenario: %s)", opts.host, opts.port, WS_PATH, opts.scenario)
        await server.serve_forever()
