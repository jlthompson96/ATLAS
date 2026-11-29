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

ALL_MODELS: Final = (*MOONSHINE_BASE, *PIPER_LESSAC)
_CHUNK: Final = 1 << 20


class ModelError(Exception):
    """A model file is missing or its hash differs from the pinned one."""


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
