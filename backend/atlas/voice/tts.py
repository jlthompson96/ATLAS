"""TTS workers: Piper (``piper_worker``, GPL) and Kokoro (``kokoro_worker``, Apache-2.0).

Each engine runs in its own subprocess. Workers start on first use and restart after a crash.
Requests are serialized by the server's TTS lock. If a caller stops reading mid-utterance
(barge-in), the rest of that utterance is drained and discarded so the next request starts clean.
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

MAX_LINE: Final = 16 * 1024 * 1024  # one sentence of 22-24 kHz audio as base64
MAX_SENTENCE_BYTES: Final = 12 * 1024 * 1024
START_TIMEOUT_S: Final = 60.0  # Kokoro INT8 cold start on CPU can exceed 30 s
LINE_TIMEOUT_S: Final = 60.0


class _JsonLineWorker:
    """Shared stdin/stdout JSON-line protocol used by Piper and Kokoro workers."""

    _module: str
    _label: str

    def __init__(self, *, python: str = sys.executable) -> None:
        self._python = python
        self._proc: asyncio.subprocess.Process | None = None
        self._dirty = False

    def _argv(self) -> list[str]:
        raise NotImplementedError

    async def _ensure(self) -> asyncio.subprocess.Process:
        if self._proc is not None and self._proc.returncode is None:
            return self._proc
        self._proc = await asyncio.create_subprocess_exec(
            self._python,
            *self._argv(),
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            limit=MAX_LINE,
        )
        self._dirty = False
        ready = await self._line(START_TIMEOUT_S)
        if not ready.get("ready"):
            raise RuntimeError(f"{self._label} worker did not start")
        log.info("%s worker started (pid %d)", self._label, self._proc.pid)
        return self._proc

    async def _line(self, wait_s: float) -> dict[str, Any]:
        assert self._proc is not None and self._proc.stdout is not None  # noqa: S101
        raw = await asyncio.wait_for(self._proc.stdout.readline(), wait_s)
        if not raw:
            raise RuntimeError(f"{self._label} worker exited")
        msg = json.loads(raw)
        if not isinstance(msg, dict):
            raise RuntimeError(f"{self._label} worker sent junk")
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
                    raise RuntimeError(f"{self._label}: {msg['error']}")
                yield int(msg["sample_rate"]), b64decode(str(msg["pcm"]), MAX_SENTENCE_BYTES)
        except (TimeoutError, RuntimeError, ValueError, OSError):
            await self.close()
            raise

    async def close(self) -> None:
        proc, self._proc = self._proc, None
        if proc is not None and proc.returncode is None:
            proc.kill()
            with contextlib.suppress(Exception):
                await proc.wait()


class PiperProcess(_JsonLineWorker):
    _module = "atlas.voice.piper_worker"
    _label = "piper"

    def __init__(self, model: Path, *, python: str = sys.executable) -> None:
        super().__init__(python=python)
        self._model = model

    def _argv(self) -> list[str]:
        return ["-m", self._module, "--model", str(self._model)]


class KokoroProcess(_JsonLineWorker):
    _module = "atlas.voice.kokoro_worker"
    _label = "kokoro"

    def __init__(
        self,
        model: Path,
        voices: Path,
        *,
        style: Path | None = None,
        voice_name: str = "",
        python: str = sys.executable,
    ) -> None:
        super().__init__(python=python)
        self._model = model
        self._voices = voices
        self._style = style
        self._voice_name = voice_name

    def _argv(self) -> list[str]:
        argv = [
            "-m",
            self._module,
            "--model",
            str(self._model),
            "--voices",
            str(self._voices),
        ]
        if self._style is not None:
            argv.extend(["--style", str(self._style)])
        if self._voice_name:
            argv.extend(["--voice", self._voice_name])
        return argv
