"""Lazy TTS voice bank: Piper and Kokoro engines, one active default (Mac settings dropdown)."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from pathlib import Path

from atlas.voice.models import DEFAULT_TTS_VOICE, ModelError, resolve_voice
from atlas.voice.tts import KokoroProcess, PiperProcess

log = logging.getLogger("atlas.voice")

Engine = PiperProcess | KokoroProcess


class VoiceBank:
    """``TextToSpeech`` that can switch voices without restarting atlas-voice."""

    def __init__(self, models_dir: Path, *, default_voice: str = DEFAULT_TTS_VOICE) -> None:
        self._dir = models_dir
        self._default = resolve_voice(default_voice).id
        self._engines: dict[str, Engine] = {}

    @property
    def voice_id(self) -> str:
        return self._default

    async def set_voice(self, voice_id: str) -> str:
        voice = resolve_voice(voice_id)
        await self._engine(voice.id).warm()
        self._default = voice.id
        log.info("tts voice set to %s", voice.id)
        return voice.id

    async def synthesize(self, text: str, *, voice: str | None = None) -> AsyncIterator[tuple[int, bytes]]:
        vid = resolve_voice(voice or self._default).id
        async for piece in self._engine(vid).synthesize(text):
            yield piece

    async def warm(self) -> None:
        await self._engine(self._default).warm()

    async def close(self) -> None:
        for eng in self._engines.values():
            await eng.close()
        self._engines.clear()

    def _engine(self, voice_id: str) -> Engine:
        eng = self._engines.get(voice_id)
        if eng is not None:
            return eng
        voice = resolve_voice(voice_id)
        if voice.backend == "kokoro":
            model = self._dir / voice.model_name
            voices = self._dir / voice.voices_bin
            for path in (model, voices):
                if not path.is_file():
                    raise ModelError(
                        f"{path.name} is missing (python -m atlas.voice fetch --models {self._dir})"
                    )
            style_path: Path | None = None
            if voice.style_npy:
                style_path = self._dir / voice.style_npy
                if not style_path.is_file():
                    raise ModelError(
                        f"{style_path.name} is missing (python -m atlas.voice fetch --models {self._dir})"
                    )
            eng = KokoroProcess(
                model,
                voices,
                style=style_path,
                voice_name=voice.kokoro_voice,
            )
        else:
            path = self._dir / voice.model_name
            if not path.is_file():
                raise ModelError(
                    f"{voice.model_name} is missing (python -m atlas.voice fetch --models {self._dir})"
                )
            eng = PiperProcess(path)
        self._engines[voice_id] = eng
        return eng
