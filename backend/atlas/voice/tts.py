"""``TextToSpeech`` backed by the Piper worker process (``atlas.voice.piper_worker``).

The worker is started on first use and restarted after a crash. Requests are serialized by the server's TTS lock.
If a caller stops reading mid-utterance (barge-in), the rest of that utterance is drained and discarded so the
next request starts clean.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import sys
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any, Final

from atlas.voice.pcm import b64decode

log = logging.getLogger("atlas.voice")

MAX_LINE: Final = 16 * 1024 * 1024  # one sentence of 22 kHz audio as base64
MAX_SENTENCE_BYTES: Final = 12 * 1024 * 1024
START_TIMEOUT_S: Final = 30.0
LINE_TIMEOUT_S: Final = 30.0


class PiperProcess:
    def __init__(self, model: Path, *, python: str = sys.executable) -> None:
        self._model = model
        self._python = python
        self._proc: asyncio.subprocess.Process | None = None
        self._dirty = False  # an utterance was abandoned mid-stream; drain before the next one

    async def _ensure(self) -> asyncio.subprocess.Process:
        if self._proc is not None and self._proc.returncode is None:
            return self._proc
        self._proc = await asyncio.create_subprocess_exec(
            self._python,
            "-m",
            "atlas.voice.piper_worker",
            "--model",
            str(self._model),
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            limit=MAX_LINE,
        )
        self._dirty = False
        ready = await self._line(START_TIMEOUT_S)
        if not ready.get("ready"):
            raise RuntimeError("piper worker did not start")
        log.info("piper worker started (pid %d)", self._proc.pid)
        return self._proc

    async def _line(self, wait_s: float) -> dict[str, Any]:
        assert self._proc is not None and self._proc.stdout is not None  # noqa: S101
        raw = await asyncio.wait_for(self._proc.stdout.readline(), wait_s)
        if not raw:
            raise RuntimeError("piper worker exited")
        msg = json.loads(raw)
        if not isinstance(msg, dict):
            raise RuntimeError("piper worker sent junk")
        return msg

    async def _drain(self) -> None:
        while not (await self._line(LINE_TIMEOUT_S)).keys() & {"done", "error"}:
            pass
        self._dirty = False

    async def warm(self) -> None:
        await self._ensure()

    async def synthesize(self, text: str) -> AsyncIterator[tuple[int, bytes]]:
        try:
            proc = await self._ensure()
            if self._dirty:
                await self._drain()
            assert proc.stdin is not None  # noqa: S101
            proc.stdin.write(json.dumps({"text": text}).encode() + b"\n")
            await proc.stdin.drain()
            self._dirty = True
            while True:
                msg = await self._line(LINE_TIMEOUT_S)
                if msg.get("done"):
                    self._dirty = False
                    return
                if "error" in msg:
                    self._dirty = False
                    raise RuntimeError(f"piper: {msg['error']}")
                yield int(msg["sample_rate"]), b64decode(str(msg["pcm"]), MAX_SENTENCE_BYTES)
        except (TimeoutError, RuntimeError, ValueError, OSError):
            await self.close()  # a wedged or dead worker is replaced on the next request
            raise

    async def close(self) -> None:
        proc, self._proc = self._proc, None
        if proc is not None and proc.returncode is None:
            proc.kill()
            with contextlib.suppress(Exception):
                await proc.wait()
