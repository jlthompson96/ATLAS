"""The atlas-voice socket protocol (``/run/atlas/voice.sock``, contracts/services.md section 2) and its client.

Newline-delimited JSON, one request per connection:

    {"op": "ping"}                       -> {"ok": true}
    {"op": "stt", "pcm": "<base64>"}     -> {"ok": true, "text": "..."}         16 kHz mono s16le, <= 30 s
    {"op": "tts", "text": "...", "voice"?: "alan"}
                                                 -> {"ok": true, "sample_rate": N, "pcm": "<base64>"} ... {"ok": true, "done": true}
    {"op": "set_voice", "voice": "alan"} -> {"ok": true, "voice": "alan"}

Failures: {"ok": false, "code": "STT_FAILED" | "TTS_FAILED" | "INVALID_MESSAGE" | "BUSY"}.

Audio is held in memory only, never logged or written to disk (contracts/README.md, voice rules). Stdlib only:
atlas-ui imports this module.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any, Final

from atlas.voice.pcm import MAX_RECORDING_S, MIC_RATE, b64decode, b64encode

MAX_LINE: Final = 4 * 1024 * 1024  # an stt request: 30 s of 16 kHz s16 is 960 KB, 1.28 MB as base64
MAX_STT_BYTES: Final = MAX_RECORDING_S * MIC_RATE * 2
MAX_TTS_TEXT: Final = 2000
MAX_TTS_PIECE: Final = 32768  # bytes of PCM per tts reply line
STT_TIMEOUT_S: Final = 30.0
TTS_IDLE_TIMEOUT_S: Final = 30.0
CONNECT_TIMEOUT_S: Final = 2.0


class VoiceError(Exception):
    """atlas-voice is unreachable or refused; ``code`` is the contract code to show."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class VoiceClient:
    def __init__(self, path: Path) -> None:
        self._path = path

    async def _open(self) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
        try:
            return await asyncio.wait_for(
                asyncio.open_unix_connection(str(self._path), limit=MAX_LINE), CONNECT_TIMEOUT_S
            )
        except (OSError, TimeoutError):
            raise VoiceError("VOICE_UNAVAILABLE") from None

    @staticmethod
    async def _send(writer: asyncio.StreamWriter, req: dict[str, Any]) -> None:
        writer.write(json.dumps(req, separators=(",", ":")).encode() + b"\n")
        await writer.drain()

    @staticmethod
    async def _reply(reader: asyncio.StreamReader, wait_s: float, fail: str) -> dict[str, Any]:
        try:
            line = await asyncio.wait_for(reader.readline(), wait_s)
        except (TimeoutError, ValueError, asyncio.LimitOverrunError, ConnectionError):
            raise VoiceError(fail) from None
        if not line:
            raise VoiceError("VOICE_UNAVAILABLE")
        try:
            reply = json.loads(line)
        except ValueError:
            raise VoiceError(fail) from None
        if not isinstance(reply, dict):
            raise VoiceError(fail)
        if not reply.get("ok"):
            raise VoiceError(str(reply.get("code") or fail))
        return reply

    async def ping(self) -> bool:
        try:
            reader, writer = await self._open()
        except VoiceError:
            return False
        try:
            await self._send(writer, {"op": "ping"})
            await self._reply(reader, CONNECT_TIMEOUT_S, "VOICE_UNAVAILABLE")
            return True
        except (VoiceError, OSError):
            return False
        finally:
            writer.close()

    async def transcribe(self, pcm: bytes) -> str:
        if not pcm or len(pcm) > MAX_STT_BYTES:
            raise VoiceError("INVALID_MESSAGE")
        reader, writer = await self._open()
        try:
            await self._send(writer, {"op": "stt", "pcm": b64encode(pcm)})
            reply = await self._reply(reader, STT_TIMEOUT_S, "STT_FAILED")
            text = reply.get("text")
            if not isinstance(text, str):
                raise VoiceError("STT_FAILED")
            return text
        except OSError:
            raise VoiceError("VOICE_UNAVAILABLE") from None
        finally:
            writer.close()

    async def set_voice(self, voice: str) -> str:
        """Switch the server's default Piper voice (Mac settings dropdown). Returns the applied id."""
        reader, writer = await self._open()
        try:
            await self._send(writer, {"op": "set_voice", "voice": voice})
            reply = await self._reply(reader, CONNECT_TIMEOUT_S, "TTS_FAILED")
            applied = reply.get("voice")
            if not isinstance(applied, str):
                raise VoiceError("TTS_FAILED")
            return applied
        except OSError:
            raise VoiceError("VOICE_UNAVAILABLE") from None
        finally:
            writer.close()
            with contextlib.suppress(Exception):
                await writer.wait_closed()

    async def synthesize(self, text: str, *, voice: str | None = None) -> AsyncIterator[tuple[int, bytes]]:
        """Yield ``(sample_rate, pcm)`` pieces as Piper produces them (one sentence at a time, split for the wire)."""
        reader, writer = await self._open()
        try:
            req: dict[str, Any] = {"op": "tts", "text": text[:MAX_TTS_TEXT]}
            if voice:
                req["voice"] = voice
            await self._send(writer, req)
            while True:
                reply = await self._reply(reader, TTS_IDLE_TIMEOUT_S, "TTS_FAILED")
                if reply.get("done"):
                    return
                rate = reply.get("sample_rate")
                pcm = reply.get("pcm")
                if not isinstance(rate, int) or not isinstance(pcm, str):
                    raise VoiceError("TTS_FAILED")
                yield rate, b64decode(pcm, MAX_TTS_PIECE)
        except OSError:
            raise VoiceError("VOICE_UNAVAILABLE") from None
        finally:
            writer.close()
            with contextlib.suppress(Exception):
                await writer.wait_closed()
