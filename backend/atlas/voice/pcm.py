"""PCM helpers shared by atlas-ui and atlas-voice (stdlib only: atlas-ui has no numpy).

Wire format (events.v1 1.3.0, ADR 0003): mono, signed 16-bit little-endian. Microphone audio is 16 kHz.
"""

from __future__ import annotations

import binascii
import math
import sys
from array import array
from typing import Final

MIC_RATE: Final = 16_000
BYTES_PER_SAMPLE: Final = 2
MAX_MIC_CHUNK: Final = 8192  # bytes per ptt.audio frame (256 ms)
MAX_TTS_CHUNK: Final = 65536  # bytes per tts.audio frame
MAX_RECORDING_S: Final = 30
TTS_RATES: Final = frozenset({16_000, 22_050, 24_000})
FRAME_MS: Final = 16  # audio.level frames


class PcmError(ValueError):
    pass


def b64decode(text: str, max_bytes: int) -> bytes:
    """Strict base64 -> bytes, refusing more than ``max_bytes`` or an odd byte count (s16 samples)."""
    if len(text) > (max_bytes + 2) // 3 * 4:
        raise PcmError("too long")
    try:
        data = binascii.a2b_base64(text, strict_mode=True)
    except binascii.Error:
        raise PcmError("not base64") from None
    if len(data) > max_bytes or len(data) % BYTES_PER_SAMPLE:
        raise PcmError("bad length")
    return data


def b64encode(data: bytes) -> str:
    return binascii.b2a_base64(data, newline=False).decode("ascii")


def samples(pcm: bytes) -> array[int]:
    a = array("h")
    a.frombytes(pcm[: len(pcm) - len(pcm) % BYTES_PER_SAMPLE])
    if sys.byteorder == "big":
        a.byteswap()
    return a


def duration_ms(nbytes: int, rate: int) -> float:
    return nbytes / BYTES_PER_SAMPLE / rate * 1000.0


def levels(pcm: bytes, rate: int, frame_ms: int = FRAME_MS) -> list[float]:
    """One loudness value in 0..1 per ``frame_ms`` frame (RMS, square-root scaled so speech sits mid-range)."""
    s = samples(pcm)
    step = max(1, rate * frame_ms // 1000)
    out = []
    for i in range(0, len(s), step):
        frame = s[i : i + step]
        rms = math.sqrt(sum(x * x for x in frame) / len(frame)) / 32768.0
        out.append(round(min(1.0, math.sqrt(rms) * 1.6), 3))
    return out


def split(pcm: bytes, max_bytes: int) -> list[bytes]:
    """Split on sample boundaries into pieces of at most ``max_bytes``."""
    step = max_bytes - max_bytes % BYTES_PER_SAMPLE
    return [pcm[i : i + step] for i in range(0, len(pcm), step)] or [b""]
