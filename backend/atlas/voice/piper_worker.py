"""Piper TTS in its own process (PLAN §2.6 R-TTS: Piper is GPL-3.0 and runs as a separate process).

    python -m atlas.voice.piper_worker --model DIR/en_US-lessac-medium.onnx

stdin: one JSON line per request, ``{"text": "..."}``. stdout: one line per sentence,
``{"sample_rate": N, "pcm": "<base64 s16le mono>"}``, then ``{"done": true}`` (or ``{"error": "<type>"}``).
Nothing else is ever written to stdout; Piper's own logging goes to stderr. Text is never logged.
"""

from __future__ import annotations

import argparse
import json
import sys
from typing import Any

from atlas.voice.pcm import b64encode


def _out(msg: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(msg, separators=(",", ":")) + "\n")
    sys.stdout.flush()


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m atlas.voice.piper_worker")
    ap.add_argument("--model", required=True)
    args = ap.parse_args(argv)

    from piper import PiperVoice  # the GPL code lives only in this process

    voice = PiperVoice.load(args.model)
    _out({"ready": True, "sample_rate": voice.config.sample_rate})
    for line in sys.stdin:
        try:
            text = json.loads(line)["text"]
            if not isinstance(text, str):
                raise TypeError("text")
            for chunk in voice.synthesize(text):
                _out({"sample_rate": chunk.sample_rate, "pcm": b64encode(chunk.audio_int16_bytes)})
            _out({"done": True})
        except Exception as exc:  # one bad request must not kill the worker
            _out({"error": type(exc).__name__})
    return 0


if __name__ == "__main__":
    sys.exit(main())
