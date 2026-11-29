"""atlas-voice: the ``voice.sock`` server (protocol in ``atlas.voice.link``).

Only atlas-ui may connect (contracts/services.md section 2); the peer is identified by the kernel, never by what
it sends. One STT and one TTS run at a time; a second request waits (atlas-ui allows one recording at a time
anyway). Logs carry sizes and timings only, never audio or text (CLAUDE.md, contracts/README.md voice rules).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import socket
import stat
import time
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any, Final, Protocol

from atlas.audit.peercred import KernelPeerCredentials, PasswdDirectory, PeerCredentialError, SockLike
from atlas.voice.link import MAX_LINE, MAX_STT_BYTES, MAX_TTS_PIECE, MAX_TTS_TEXT
from atlas.voice.pcm import TTS_RATES, PcmError, b64decode, b64encode, split

log = logging.getLogger("atlas.voice")
Json = dict[str, Any]

PEER: Final = "atlas-ui"
MIN_STT_BYTES: Final = 3200  # 100 ms: Moonshine needs more than 0.1 s


class PeerAuthenticator(Protocol):
    def identify(self, sock: SockLike) -> str:
        """The service name of the connecting process, or raise ``PeerCredentialError``."""
        ...


class KernelPeer:
    """Production: the kernel-reported uid must belong to the ``atlas-ui`` Unix user."""

    def __init__(self) -> None:
        self._creds = KernelPeerCredentials()
        self._users = PasswdDirectory()

    def identify(self, sock: SockLike) -> str:
        name = self._users.user_name(self._creds.peer_uid(sock))
        if name != PEER:
            raise PeerCredentialError("peer is not atlas-ui")
        return name


class SameUserPeer:
    """DEVELOPMENT FALLBACK (a Mac has no ``atlas-ui`` user): the peer must run as this process's uid, and the
    socket lives in a 0700 directory. Same reasoning as ``atlas.core.control.SameUserPeers``. Never on the Pi."""

    def __init__(self) -> None:
        self._creds = KernelPeerCredentials()

    def identify(self, sock: SockLike) -> str:
        if self._creds.peer_uid(sock) != os.getuid():
            raise PeerCredentialError("peer uid differs (dev fallback)")
        return PEER


class SpeechToText(Protocol):
    def transcribe(self, pcm: bytes) -> str:
        """16 kHz mono s16le -> text. Blocking; runs in a worker thread."""
        ...


class TextToSpeech(Protocol):
    def synthesize(self, text: str) -> AsyncIterator[tuple[int, bytes]]:
        """Text -> ``(sample_rate, s16le mono pcm)`` pieces, one sentence at a time."""
        ...


class VoiceServer:
    def __init__(self, *, peers: PeerAuthenticator, stt: SpeechToText, tts: TextToSpeech) -> None:
        self._peers = peers
        self._stt = stt
        self._tts = tts
        self._stt_lock = asyncio.Lock()
        self._tts_lock = asyncio.Lock()
        self._server: asyncio.Server | None = None
        self._writers: set[asyncio.StreamWriter] = set()

    async def start(self, path: Path | None = None, *, sock: socket.socket | None = None) -> None:
        if (path is None) == (sock is None):
            raise ValueError("give exactly one of path and sock")
        if sock is not None:
            self._server = await asyncio.start_unix_server(
                self._client, sock=sock, limit=MAX_LINE, cleanup_socket=False
            )
        elif path is not None:
            _remove_stale_socket(path)
            old = os.umask(0o117)  # 0660: the socket's group is the access control (contracts/services.md)
            try:
                self._server = await asyncio.start_unix_server(self._client, path=str(path), limit=MAX_LINE)
            finally:
                os.umask(old)
        log.info("voice socket listening on %s", path if path is not None else "the socket from systemd")

    async def stop(self) -> None:
        if self._server is None:
            return
        self._server.close()
        for writer in list(self._writers):
            writer.close()
        with contextlib.suppress(Exception):
            await self._server.wait_closed()
        self._server = None

    async def _client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            peer = self._peers.identify(writer.get_extra_info("socket"))
        except PeerCredentialError as exc:
            log.warning("refused voice connection: %s", exc)
            writer.close()
            return
        if peer != PEER:
            log.warning("refused voice connection from %s", peer)
            writer.close()
            return
        self._writers.add(writer)
        try:
            try:
                line = await reader.readline()
            except (ValueError, asyncio.LimitOverrunError):
                await _send(writer, {"ok": False, "code": "INVALID_MESSAGE"})
                return
            if line:
                await self._handle(line, writer)
        except (ConnectionError, asyncio.IncompleteReadError):
            pass
        finally:
            self._writers.discard(writer)
            writer.close()

    async def _handle(self, line: bytes, writer: asyncio.StreamWriter) -> None:
        try:
            req = json.loads(line)
        except ValueError:
            req = None
        op = req.get("op") if isinstance(req, dict) else None
        if op == "ping":
            await _send(writer, {"ok": True})
        elif op == "stt" and isinstance(req, dict):
            await _send(writer, await self._transcribe(req.get("pcm")))
        elif op == "tts" and isinstance(req, dict):
            await self._speak(req.get("text"), writer)
        else:
            await _send(writer, {"ok": False, "code": "INVALID_MESSAGE"})

    async def _transcribe(self, b64: object) -> Json:
        if not isinstance(b64, str):
            return {"ok": False, "code": "INVALID_MESSAGE"}
        try:
            pcm = b64decode(b64, MAX_STT_BYTES)
        except PcmError:
            return {"ok": False, "code": "INVALID_MESSAGE"}
        if len(pcm) < MIN_STT_BYTES:
            return {"ok": True, "text": ""}
        async with self._stt_lock:
            t0 = time.monotonic()
            try:
                text = await asyncio.to_thread(self._stt.transcribe, pcm)
            except Exception as exc:
                log.error("stt failed: %s", type(exc).__name__)
                return {"ok": False, "code": "STT_FAILED"}
            log.info("stt: %.1f s of audio in %d ms -> %d chars", len(pcm) / 32000, _ms(t0), len(text))
        return {"ok": True, "text": text}

    async def _speak(self, text: object, writer: asyncio.StreamWriter) -> None:
        if not isinstance(text, str) or not 1 <= len(text) <= MAX_TTS_TEXT:
            await _send(writer, {"ok": False, "code": "INVALID_MESSAGE"})
            return
        async with self._tts_lock:
            t0, first, total = time.monotonic(), None, 0
            try:
                async for rate, pcm in self._tts.synthesize(text):
                    if rate not in TTS_RATES:
                        raise ValueError("unsupported sample rate")
                    for piece in split(pcm, MAX_TTS_PIECE):
                        if piece:
                            await _send(writer, {"ok": True, "sample_rate": rate, "pcm": b64encode(piece)})
                            total += len(piece)
                            first = first if first is not None else _ms(t0)
            except (ConnectionError, OSError):
                return  # atlas-ui went away (barge-in): stop synthesizing
            except Exception as exc:
                log.error("tts failed: %s", type(exc).__name__)
                await _send(writer, {"ok": False, "code": "TTS_FAILED"})
                return
            log.info("tts: %d chars -> %d bytes, first audio %s ms, total %d ms", len(text), total, first, _ms(t0))
        await _send(writer, {"ok": True, "done": True})


def _remove_stale_socket(path: Path) -> None:
    if path.exists() or path.is_symlink():
        if not stat.S_ISSOCK(path.lstat().st_mode):
            raise RuntimeError(f"{path} exists and is not a socket")
        path.unlink()


async def _send(writer: asyncio.StreamWriter, msg: Json) -> None:
    writer.write(json.dumps(msg, separators=(",", ":")).encode() + b"\n")
    await writer.drain()


def _ms(t0: float) -> int:
    return int((time.monotonic() - t0) * 1000)
