"""Kokoro TTS worker for jarvis-prime (Apache-2.0; runs in the voice venv process).

    python -m atlas.voice.kokoro_worker \\
        --model DIR/kokoro-v1.0.int8.onnx \\
        --voices DIR/voices-v1.0.bin \\
        --style DIR/jarvis-deep.npy
    # or: --voice bm_lewis   (built-in Kokoro British male; no .npy)

stdin: one JSON line per request, ``{"text": "..."}``. stdout: one line of PCM then done —
``{"sample_rate": 24000, "pcm": "<base64 s16le mono>"}``, then ``{"done": true}``
(or ``{"error": "<type>"}``). Nothing else on stdout; library logging goes to stderr.
Text is never logged.

Style vector is loaded with ``allow_pickle=False`` (CLAUDE.md: never pickle models).
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
from collections.abc import Callable, Iterator, Sequence
from typing import Any

from atlas.voice.pcm import b64encode

SAMPLE_RATE = 24_000
DEFAULT_SPEED = 0.95
DEFAULT_LANG = "en-gb"
STYLE_DIM = 256
LEAD_IN_MS = 60
CLAUSE_GAP_MS = 130
SENTENCE_GAP_MS = 240
MAX_SEGMENTS = 24  # the rest becomes one phrase; a long one delays the start (MAX_SPOKEN is 600 characters)
_FADE_S = 0.005
# Streaming (2026-12-31). The Pi speaks only a little faster than real time, so a phrase sent the moment it is ready
# can run out before the next one is. START_MARGIN is how much slower than measured the rest may turn out to be.
START_MARGIN = 1.15
# Every phrase costs, and lasts, more than its letters suggest. Measured on the Pi (2027-01-01, 41 phrases): 17 letters'
# worth to make, 14 to hear. Too low, and a short opener ("sir.") makes the Pi look slow and holds a short reply back.
UNIT_OVERHEAD_CHARS = 17

_SENTENCE_END = ".!?\u2026"
_CLAUSE_END = ",;:\u2014"
_WHITESPACE = re.compile(r"\s+")
_FENCED = re.compile(r"```.*?```", re.DOTALL)
_INLINE = re.compile(r"`([^`]+)`")
_LINK = re.compile(r"\[([^\]]+)\]\([^)]+\)")
_EMPH = re.compile(r"[*_]{1,3}([^*_\n]+)[*_]{1,3}")
_HEADING = re.compile(r"^[ \t]{0,3}#{1,6}[ \t]*", re.MULTILINE)
_BULLET = re.compile(r"^[ \t]{0,3}[-*+][ \t]+", re.MULTILINE)


def _out(msg: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(msg, separators=(",", ":")) + "\n")
    sys.stdout.flush()


def _normalize(text: str) -> str:
    text = _FENCED.sub(" ", text)
    text = _INLINE.sub(r"\1", text)
    text = _LINK.sub(r"\1", text)
    text = _EMPH.sub(r"\1", text)
    text = _HEADING.sub("", text)
    text = _BULLET.sub("", text)
    text = text.replace("&", " and ").replace("%", " percent")
    return _WHITESPACE.sub(" ", text).strip()


def _split_units(text: str) -> list[str]:
    units: list[str] = []
    start = index = 0
    length = len(text)
    while index < length:
        char = text[index]
        if char in _SENTENCE_END:
            end = index + 1
            while end < length and text[end] in _SENTENCE_END:
                end += 1
            if end >= length or text[end] == " ":
                units.append(text[start:end].strip())
                start = end
                index = end
                continue
        elif char in _CLAUSE_END and (index + 1 >= length or text[index + 1] == " "):
            units.append(text[start : index + 1].strip())
            start = index + 1
            index += 1
            continue
        index += 1
    tail = text[start:].strip()
    if tail:
        units.append(tail)
    if len(units) <= MAX_SEGMENTS:
        return [u for u in units if u]
    kept = units[: MAX_SEGMENTS - 1]
    kept.append(" ".join(units[MAX_SEGMENTS - 1 :]))
    return [u for u in kept if u]


def _plan(text: str, pace: float) -> list[tuple[str, float, int]]:
    cleaned = _normalize(text)
    if not cleaned:
        return []
    units = _split_units(cleaned)
    out: list[tuple[str, float, int]] = []
    n = len(units)
    for i, unit in enumerate(units):
        if n == 1:
            speed = pace * 0.98
        elif i == 0:
            speed = pace * 0.99
        elif i == n - 1:
            speed = pace * 0.96
        else:
            speed = pace
        speed = max(0.5, min(2.0, speed))
        gap = 0 if i == n - 1 else (SENTENCE_GAP_MS if unit[-1] in _SENTENCE_END else CLAUSE_GAP_MS)
        out.append((unit, speed, gap))
    return out


def _can_start(held_s: float, spent_s: float, spoken_s: float, done: Sequence[str], left: Sequence[str]) -> bool:
    """True when playback can begin now and, at the speed measured so far, never wait for a phrase.

    ``held_s`` is the sound ready to play; ``spent_s`` and ``spoken_s`` are the time taken and the sound made for
    ``done``. Each phrase in ``left`` must be finished before everything ahead of it has been heard."""
    size = sum(len(u) + UNIT_OVERHEAD_CHARS for u in done)
    if not left:
        return True
    if size == 0 or spoken_s <= 0:
        return False
    make, last = START_MARGIN * spent_s / size, spoken_s / size
    ready, heard = 0.0, held_s
    for unit in left:
        weight = len(unit) + UNIT_OVERHEAD_CHARS
        ready += make * weight
        if ready > heard:
            return False
        heard += last * weight
    return True


def _quiet(rate: int, ms: int) -> bytes:
    return bytes(2 * int(rate * max(0, ms) / 1000))


def _stream(
    plan: Sequence[tuple[str, float, int]],
    create: Callable[[str, float], tuple[int, bytes]],
    clock: Callable[[], float] = time.monotonic,
) -> Iterator[tuple[int, bytes]]:
    """``(rate, s16le PCM)`` pieces of one reply, as early as they can be played without a gap."""
    held = _quiet(SAMPLE_RATE, LEAD_IN_MS)
    units = [unit for unit, _, _ in plan]
    started, spent, spoken = False, 0.0, 0.0
    for i, (unit, speed, gap_ms) in enumerate(plan):
        t0 = clock()
        rate, pcm = create(unit, speed)
        spent += clock() - t0
        pcm += _quiet(rate, gap_ms)
        held += pcm
        spoken += len(pcm) / 2 / rate
        started = started or _can_start(len(held) / 2 / rate, spent, spoken, units[: i + 1], units[i + 1 :])
        if started and held:
            yield rate, held
            held = b""


def _load_style(path: str) -> Any:
    import numpy as np

    style = np.load(path, allow_pickle=False)
    if style.ndim == 2 and style.shape[-1] == STYLE_DIM:
        style = style[:, None, :]
    if style.ndim != 3 or style.shape[1] != 1 or style.shape[2] != STYLE_DIM or style.shape[0] < 1:
        raise ValueError(f"bad style shape {getattr(style, 'shape', None)}")
    style = np.asarray(style, dtype=np.float32)
    if not np.isfinite(style).all():
        raise ValueError("style has non-finite values")
    return style


def _pcm16(samples: Any) -> bytes:
    import numpy as np

    clipped = np.clip(np.asarray(samples, dtype=np.float32), -1.0, 1.0)
    out: bytes = (clipped * 32767.0).astype("<i2").tobytes()
    return out


def _trim(samples: Any, rate: int, threshold: float = 0.004, pad_ms: int = 12) -> Any:
    import numpy as np

    audio = np.asarray(samples, dtype=np.float32).reshape(-1)
    if audio.size == 0:
        return audio
    loud = np.flatnonzero(np.abs(audio) > threshold)
    if loud.size == 0:
        return np.zeros(0, dtype=np.float32)
    pad = int(rate * pad_ms / 1000)
    start = max(0, int(loud[0]) - pad)
    end = min(audio.size, int(loud[-1]) + pad + 1)
    return audio[start:end]


def _fade(samples: Any, rate: int) -> Any:
    import numpy as np

    audio = np.asarray(samples, dtype=np.float32).reshape(-1).copy()
    fade = min(int(rate * _FADE_S), audio.size // 2)
    if fade <= 0:
        return audio
    ramp = np.linspace(0.0, 1.0, fade, dtype=np.float32)
    audio[:fade] *= ramp
    audio[-fade:] *= ramp[::-1]
    return audio


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m atlas.voice.kokoro_worker")
    ap.add_argument("--model", required=True)
    ap.add_argument("--voices", required=True)
    ap.add_argument("--style", default="", help="optional .npy style vector (jarvis-* presets)")
    ap.add_argument("--voice", default="", help="built-in Kokoro voice id when --style is empty")
    args = ap.parse_args(argv)
    if not args.style and not args.voice:
        print("error: pass --style PATH or --voice NAME", file=sys.stderr)
        return 2

    from kokoro_onnx import Kokoro

    selected: Any = _load_style(args.style) if args.style else str(args.voice)
    kokoro = Kokoro(args.model, args.voices)

    def create(unit: str, speed: float) -> tuple[int, bytes]:
        samples, rate = kokoro.create(unit, voice=selected, speed=speed, lang=DEFAULT_LANG)
        return int(rate), _pcm16(_fade(_trim(samples, int(rate)), int(rate)))

    _out({"ready": True, "sample_rate": SAMPLE_RATE})

    for line in sys.stdin:
        try:
            text = json.loads(line)["text"]
            if not isinstance(text, str) or not text.strip():
                raise TypeError("text")
            for rate, pcm in _stream(_plan(text, DEFAULT_SPEED), create):
                _out({"sample_rate": rate, "pcm": b64encode(pcm)})
            _out({"done": True})
        except Exception as exc:  # one bad request must not kill the worker
            _out({"error": type(exc).__name__})
    return 0


if __name__ == "__main__":
    sys.exit(main())
