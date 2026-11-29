"""Moonshine speech-to-text on onnxruntime (PLAN §2.6 R-STT; English models and code are MIT).

Our own runner instead of ``useful-moonshine-onnx``, which pulls numba, librosa, tokenizers and huggingface-hub
(CLAUDE.md: minimal dependencies is a security control). The model is an encoder plus a merged decoder with a
KV cache; decoding is greedy. The tokenizer is only needed backwards (ids -> text), which is a table lookup, so
``Tokenizer`` reads ``tokenizer.json`` with the standard library.

Needs numpy and onnxruntime (the ``voice`` extra), imported lazily so the rest of the package stays stdlib-only.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Final

from atlas.voice.pcm import MIC_RATE

START_ID: Final = 1
EOS_ID: Final = 2
#: Per model size: (decoder layers, key/value heads, head dim). From the reference runner.
SHAPES: Final = {"tiny": (6, 8, 36), "base": (8, 8, 52)}
MIN_S: Final = 0.1
MAX_S: Final = 64.0
TOKENS_PER_S: Final = 6.5
_BYTE = re.compile(r"^<0x([0-9A-Fa-f]{2})>$")


class Tokenizer:
    """ids -> text for Moonshine's SentencePiece-style BPE (``tokenizer.json``): drop special tokens, turn
    ``<0xNN>`` pieces back into bytes, ``▁`` into spaces, and strip the single leading space."""

    def __init__(self, path: Path) -> None:
        data = json.loads(path.read_text(encoding="utf-8"))
        vocab: dict[str, int] = data["model"]["vocab"]
        self._pieces: dict[int, str] = {i: p for p, i in vocab.items()}
        self._special: frozenset[int] = frozenset(t["id"] for t in data.get("added_tokens", []) if t.get("special"))
        for t in data.get("added_tokens", []):
            self._pieces.setdefault(t["id"], t["content"])

    def decode(self, ids: list[int]) -> str:
        out = bytearray()
        for i in ids:
            if i in self._special:
                continue
            piece = self._pieces.get(i)
            if piece is None:
                continue
            m = _BYTE.match(piece)
            out += bytes([int(m.group(1), 16)]) if m else piece.replace("▁", " ").encode("utf-8")
        text = out.decode("utf-8", errors="replace")
        return text[1:] if text.startswith(" ") else text


class MoonshineSTT:
    def __init__(self, models_dir: Path, size: str = "base", *, threads: int = 4) -> None:
        import onnxruntime as ort

        if size not in SHAPES:
            raise ValueError(f"unknown Moonshine size {size!r}")
        opts = ort.SessionOptions()
        opts.intra_op_num_threads = threads
        providers = ["CPUExecutionProvider"]
        self._encoder = ort.InferenceSession(
            str(models_dir / f"moonshine-{size}-encoder.onnx"), opts, providers=providers
        )
        self._decoder = ort.InferenceSession(
            str(models_dir / f"moonshine-{size}-decoder.onnx"), opts, providers=providers
        )
        self._enc_inputs = {i.name for i in self._encoder.get_inputs()}
        self._dec_inputs = {i.name for i in self._decoder.get_inputs()}
        self._layers, self._heads, self._dim = SHAPES[size]
        self.tokenizer = Tokenizer(models_dir / "moonshine-tokenizer.json")

    def transcribe(self, pcm: bytes) -> str:
        import numpy as np

        audio = (np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768.0)[None, :]
        seconds = audio.shape[1] / MIC_RATE
        if not MIN_S < seconds < MAX_S:
            return ""
        return self.tokenizer.decode(self._generate(audio, int(seconds * TOKENS_PER_S) + 8)).strip()

    def _generate(self, audio: Any, max_len: int) -> list[int]:
        import numpy as np

        mask = np.ones_like(audio, dtype=np.int64)
        enc_in: dict[str, Any] = {"input_values": audio}
        if "attention_mask" in self._enc_inputs:
            enc_in["attention_mask"] = mask
        hidden = self._encoder.run(None, enc_in)[0]

        past = {
            f"past_key_values.{i}.{a}.{b}": np.zeros((0, self._heads, 1, self._dim), dtype=np.float32)
            for i in range(self._layers)
            for a in ("decoder", "encoder")
            for b in ("key", "value")
        }
        tokens: list[int] = []
        ids = [[START_ID]]
        for step in range(min(max_len, 192)):
            cached = step > 0
            dec_in: dict[str, Any] = {
                "input_ids": np.array(ids, dtype=np.int64),
                "encoder_hidden_states": hidden,
                "use_cache_branch": np.array([cached]),
                **past,
            }
            if "encoder_attention_mask" in self._dec_inputs:
                dec_in["encoder_attention_mask"] = mask
            logits, *present = self._decoder.run(None, dec_in)
            nxt = int(logits[0, -1].argmax())
            if nxt == EOS_ID:
                break
            tokens.append(nxt)
            ids = [[nxt]]
            for key, value in zip(past, present, strict=True):
                if not cached or "decoder" in key:  # the encoder's cross-attention cache is computed once
                    past[key] = value
        return tokens
