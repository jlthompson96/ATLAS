"""The speech models atlas-voice loads, pinned by URL (a fixed Hugging Face commit) and SHA-256.

CLAUDE.md (dependencies, threat T6): models are ONNX only, never pickle, and their SHA-256 is recorded here.
``fetch`` downloads into a models directory and refuses anything whose hash differs; ``verify`` runs at every
service start, so a swapped file on disk stops the service instead of being loaded.

Stdlib only: the dev server (which has no numpy or onnxruntime) uses it too.
"""

from __future__ import annotations

import hashlib
import os
import tempfile
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

_MOONSHINE: Final = "https://huggingface.co/moonshine-ai/moonshine/resolve/48b4e427b587bcf67797a5be706d6ddc4a298149"
_PIPER: Final = "https://huggingface.co/rhasspy/piper-voices/resolve/7d1912925c997866f80a3948d2122926c87a6058"


@dataclass(frozen=True)
class ModelFile:
    name: str  # file name inside the models directory
    url: str
    sha256: str
    size: int


#: Moonshine base, English, float ONNX (MIT). PLAN §2.6 R-STT; the streaming variant is a later B1 question.
MOONSHINE_BASE: Final = (
    ModelFile(
        "moonshine-base-encoder.onnx",
        f"{_MOONSHINE}/onnx/merged/base/float/encoder_model.onnx",
        "153e128e7abd64a74ee47f2c3f585c3171c4d46cbb368b032827934c4e01e779",
        80_818_781,
    ),
    ModelFile(
        "moonshine-base-decoder.onnx",
        f"{_MOONSHINE}/onnx/merged/base/float/decoder_model_merged.onnx",
        "58778763ca8438963190244d6b26572bdca2cedec56a4b91e828f3f2d69ef3c5",
        166_211_345,
    ),
    ModelFile(
        "moonshine-tokenizer.json",
        f"{_MOONSHINE}/onnx/merged/base/float/tokenizer.json",
        "ad3a2ceb0e84e4da57451d86fa337f8116dcff5f5d106434f8aa0b0de89718b9",
        3_761_751,
    ),
)

#: Piper voice en_US-lessac-medium, 22.05 kHz (model MIT; training data: Blizzard 2013 Lessac, non-commercial,
#: which PLAN A10 covers: personal use only). PLAN §2.6 R-TTS.
PIPER_LESSAC: Final = (
    ModelFile(
        "en_US-lessac-medium.onnx",
        f"{_PIPER}/en/en_US/lessac/medium/en_US-lessac-medium.onnx",
        "5efe09e69902187827af646e1a6e9d269dee769f9877d17b16b1b46eeaaf019f",
        63_201_294,
    ),
    ModelFile(
        "en_US-lessac-medium.onnx.json",
        f"{_PIPER}/en/en_US/lessac/medium/en_US-lessac-medium.onnx.json",
        "efe19c417bed055f2d69908248c6ba650fa135bc868b0e6abb3da181dab690a0",
        4_885,
    ),
)

#: Piper voice en_GB-alan-medium, 22.05 kHz (British male; open alternative to jarvis-prime).
#: Model MIT; training data terms are the Piper voice card's — personal use under PLAN A10.
PIPER_ALAN: Final = (
    ModelFile(
        "en_GB-alan-medium.onnx",
        f"{_PIPER}/en/en_GB/alan/medium/en_GB-alan-medium.onnx",
        "0a309668932205e762801f1efc2736cd4b0120329622adf62be09e56339d3330",
        63_201_294,
    ),
    ModelFile(
        "en_GB-alan-medium.onnx.json",
        f"{_PIPER}/en/en_GB/alan/medium/en_GB-alan-medium.onnx.json",
        "c0f0d124e5895c00e7c03b35dcc8287f319a6998a365b182deb5c8e752ee8c1e",
        4_888,
    ),
)

#: broduer/Jarvis (Apache-2.0): Kokoro-82M INT8 + style vectors. Not a Paul Bettany / Marvel clone —
#: measured British-butler cadence on an open Kokoro blend (PLAN A10 personal use).
_JARVIS: Final = "https://huggingface.co/broduer/Jarvis/resolve/9f93cee11e4b2420b13f80858be1ebb14274490c"
KOKORO_BASE: Final = (
    ModelFile(
        "kokoro-v1.0.int8.onnx",
        f"{_JARVIS}/models/kokoro-v1.0.int8.onnx",
        "6e742170d309016e5891a994e1ce1559c702a2ccd0075e67ef7157974f6406cb",
        92_361_271,
    ),
    ModelFile(
        "voices-v1.0.bin",
        f"{_JARVIS}/voices/voices-v1.0.bin",
        "bca610b8308e8d99f32e6fe4197e7ec01679264efed0cac9140fe9c29f1fbf7d",
        28_214_398,
    ),
)
KOKORO_STYLE_PRIME: Final = ModelFile(
    "jarvis-prime.npy",
    f"{_JARVIS}/voices/jarvis-prime.npy",
    "02cb0c7f09527a3e6f6fc8d1fdbce4dd8b51c0cb309e536d2247a7cd36bed0bd",
    522_368,
)
KOKORO_STYLE_CLASSIC: Final = ModelFile(
    "jarvis-classic.npy",
    f"{_JARVIS}/voices/jarvis-classic.npy",
    "3dfb704fed377720ae0c75c8f3122330a3973181ed7cfb5494d7fbe69a2bff50",
    522_368,
)
KOKORO_STYLE_DEEP: Final = ModelFile(
    "jarvis-deep.npy",
    f"{_JARVIS}/voices/jarvis-deep.npy",
    "13b1e8f3c82d1ed28c59ad0490ccf509c2d41ada576f8fef70f49cb64d0f7050",
    522_368,
)
# Back-compat alias used by older tests / docs.
KOKORO_JARVIS_PRIME: Final = (*KOKORO_BASE, KOKORO_STYLE_PRIME)


@dataclass(frozen=True)
class TtsVoice:
    """A selectable TTS voice: short id → backend + files under the models directory."""

    id: str
    label: str
    backend: str  # "piper" | "kokoro"
    model_name: str  # Piper .onnx, or Kokoro .onnx
    files: tuple[ModelFile, ...]
    voices_bin: str = ""  # Kokoro voices bundle (empty for Piper)
    style_npy: str = ""  # custom Kokoro style vector (.npy); empty → use kokoro_voice
    kokoro_voice: str = ""  # built-in Kokoro voice id when style_npy is empty

    @property
    def onnx_name(self) -> str:
        """Back-compat alias used by Piper paths."""
        return self.model_name


# Back-compat name used in older call sites / docs.
PiperVoice = TtsVoice


def _kokoro_style(voice_id: str, label: str, style: ModelFile) -> TtsVoice:
    return TtsVoice(
        voice_id,
        label,
        "kokoro",
        "kokoro-v1.0.int8.onnx",
        (*KOKORO_BASE, style),
        voices_bin="voices-v1.0.bin",
        style_npy=style.name,
    )


def _kokoro_stock(voice_id: str, label: str) -> TtsVoice:
    return TtsVoice(
        voice_id,
        label,
        "kokoro",
        "kokoro-v1.0.int8.onnx",
        KOKORO_BASE,
        voices_bin="voices-v1.0.bin",
        kokoro_voice=voice_id,
    )


TTS_VOICES: Final[dict[str, TtsVoice]] = {
    "lessac": TtsVoice(
        "lessac",
        "en_US Lessac (default)",
        "piper",
        "en_US-lessac-medium.onnx",
        PIPER_LESSAC,
    ),
    "alan": TtsVoice(
        "alan",
        "en_GB Alan (British male)",
        "piper",
        "en_GB-alan-medium.onnx",
        PIPER_ALAN,
    ),
    "jarvis-prime": _kokoro_style(
        "jarvis-prime",
        "Jarvis Prime (Kokoro blend, default butler)",
        KOKORO_STYLE_PRIME,
    ),
    "jarvis-classic": _kokoro_style(
        "jarvis-classic",
        "Jarvis Classic (Kokoro blend, brighter)",
        KOKORO_STYLE_CLASSIC,
    ),
    "jarvis-deep": _kokoro_style(
        "jarvis-deep",
        "Jarvis Deep (Kokoro blend, heaviest)",
        KOKORO_STYLE_DEEP,
    ),
    "bm_lewis": _kokoro_stock("bm_lewis", "Kokoro bm_lewis (deepest British male)"),
    "bm_george": _kokoro_stock("bm_george", "Kokoro bm_george (classic butler)"),
    "bm_fable": _kokoro_stock("bm_fable", "Kokoro bm_fable (dramatic British male)"),
}
PIPER_VOICES: Final[dict[str, TtsVoice]] = TTS_VOICES  # back-compat alias
DEFAULT_TTS_VOICE: Final = "jarvis-deep"  # owner 2026-12-02: the same default as the HUD and --tts-voice

ALL_MODELS: Final = (
    *MOONSHINE_BASE,
    *PIPER_LESSAC,
    *PIPER_ALAN,
    *KOKORO_BASE,
    KOKORO_STYLE_PRIME,
    KOKORO_STYLE_CLASSIC,
    KOKORO_STYLE_DEEP,
)
_CHUNK: Final = 1 << 20


class ModelError(Exception):
    """A model file is missing or its hash differs from the pinned one."""


def resolve_voice(voice_id: str) -> TtsVoice:
    key = voice_id.strip().casefold()
    voice = TTS_VOICES.get(key)
    if voice is None:
        known = ", ".join(sorted(TTS_VOICES))
        raise ModelError(f"unknown TTS voice {voice_id!r}; choose one of: {known}")
    return voice


def files_for_voice(voice_id: str = DEFAULT_TTS_VOICE) -> tuple[ModelFile, ...]:
    """Moonshine + the selected TTS voice (what ``serve`` / ``selftest`` must verify)."""
    return (*MOONSHINE_BASE, *resolve_voice(voice_id).files)


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while block := f.read(_CHUNK):
            h.update(block)
    return h.hexdigest()


def verify(models_dir: Path, files: tuple[ModelFile, ...] = ALL_MODELS) -> None:
    """Raise ``ModelError`` unless every file is present with its pinned size and SHA-256."""
    for m in files:
        path = models_dir / m.name
        if not path.is_file():
            raise ModelError(f"{m.name} is missing (python -m atlas.voice fetch --models {models_dir})")
        if path.stat().st_size != m.size or _sha256(path) != m.sha256:
            raise ModelError(f"{m.name} does not match its pinned SHA-256; delete it and fetch again")


def fetch(
    models_dir: Path,
    files: tuple[ModelFile, ...] = ALL_MODELS,
    *,
    opener: Callable[[str], Any] | None = None,
    progress: Callable[[str], None] = lambda _msg: None,
) -> None:
    """Download what is missing or wrong. Each file is hashed while streaming and only renamed into place if its
    size and SHA-256 match; a mismatch raises ``ModelError`` and leaves nothing behind."""
    models_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    open_url = opener or (lambda url: urllib.request.urlopen(url, timeout=60))  # noqa: S310 - fixed https URLs above
    for m in files:
        target = models_dir / m.name
        if target.is_file() and target.stat().st_size == m.size and _sha256(target) == m.sha256:
            progress(f"{m.name}: ok")
            continue
        progress(f"{m.name}: downloading {m.size / 1e6:.1f} MB")
        fd, tmp_name = tempfile.mkstemp(dir=models_dir, prefix="." + m.name + ".")
        tmp = Path(tmp_name)
        try:
            h, n = hashlib.sha256(), 0
            with os.fdopen(fd, "wb") as out, open_url(m.url) as resp:
                while block := resp.read(_CHUNK):
                    n += len(block)
                    if n > m.size:
                        raise ModelError(f"{m.name}: larger than the pinned size")
                    h.update(block)
                    out.write(block)
            if n != m.size or h.hexdigest() != m.sha256:
                raise ModelError(f"{m.name}: downloaded file does not match its pinned SHA-256")
            tmp.chmod(0o600)
            tmp.replace(target)
        finally:
            tmp.unlink(missing_ok=True)
        progress(f"{m.name}: verified")
