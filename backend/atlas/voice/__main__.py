"""atlas-voice command line.

    python -m atlas.voice fetch --models DIR        # download the pinned models, verify SHA-256
    python -m atlas.voice serve --models DIR --socket PATH [--dev-peers]
    python -m atlas.voice selftest --models DIR     # Piper says a sentence, Moonshine transcribes it

Runs from the voice venv (``backend/.venv-voice``, requirements-voice.lock): onnxruntime and Piper live there.
``--dev-peers`` accepts any process of the same user (a Mac has no ``atlas-ui`` user); never on the Pi.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import logging
import signal
import sys
import time
from pathlib import Path

from atlas.voice.models import ModelError, fetch, verify


def _resample(pcm: bytes, src: int, dst: int) -> bytes:
    """Linear resampling for the self-test only (Piper's 22.05 kHz -> Moonshine's 16 kHz)."""
    import numpy as np

    x = np.frombuffer(pcm, dtype="<i2").astype(np.float32)
    n = int(len(x) * dst / src)
    y = np.interp(np.linspace(0, len(x) - 1, n), np.arange(len(x)), x)
    return bytes(np.clip(y, -32768, 32767).astype("<i2").tobytes())


async def _selftest(models: Path) -> int:
    from atlas.voice.moonshine import MoonshineSTT
    from atlas.voice.tts import PiperProcess

    sentence = "The weather in Boston is sunny and seventy two degrees."
    tts = PiperProcess(models / "en_US-lessac-medium.onnx")
    t0 = time.monotonic()
    pieces = [(rate, pcm) async for rate, pcm in tts.synthesize(sentence)]
    await tts.close()
    rate = pieces[0][0]
    audio = b"".join(p for _, p in pieces)
    print(f"tts: {len(audio) / 2 / rate:.2f} s of audio at {rate} Hz in {time.monotonic() - t0:.2f} s")
    stt = MoonshineSTT(models)
    t0 = time.monotonic()
    text = stt.transcribe(_resample(audio, rate, 16_000))
    print(f"stt: {text!r} in {time.monotonic() - t0:.2f} s")

    def words(s: str) -> set[str]:
        return {w.strip(".,").lower() for w in s.split()}

    overlap = len(words(sentence) & words(text)) / len(words(sentence))
    print(f"word overlap {overlap:.0%}")
    return 0 if overlap >= 0.5 else 1  # Piper varies its delivery on purpose (noise_scale); 0.7 flaked


async def _serve(models: Path, socket_path: Path, dev_peers: bool) -> int:
    from atlas.voice.moonshine import MoonshineSTT
    from atlas.voice.server import KernelPeer, PeerAuthenticator, SameUserPeer, VoiceServer
    from atlas.voice.tts import PiperProcess

    log = logging.getLogger("atlas.voice")
    t0 = time.monotonic()
    stt = MoonshineSTT(models)
    tts = PiperProcess(models / "en_US-lessac-medium.onnx")
    await tts.warm()
    log.info("models loaded in %.1f s", time.monotonic() - t0)
    peers: PeerAuthenticator = SameUserPeer() if dev_peers else KernelPeer()
    server = VoiceServer(peers=peers, stt=stt, tts=tts)
    await server.start(socket_path)
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        with contextlib.suppress(NotImplementedError):
            loop.add_signal_handler(sig, stop.set)
    await stop.wait()
    await server.stop()
    await tts.close()
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m atlas.voice")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("fetch", "serve", "selftest"):
        p = sub.add_parser(name)
        p.add_argument("--models", type=Path, required=True)
        if name == "serve":
            p.add_argument("--socket", type=Path, required=True)
            p.add_argument("--dev-peers", action="store_true")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    try:
        if args.cmd == "fetch":
            fetch(args.models, progress=print)
            return 0
        verify(args.models)
    except ModelError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    if args.cmd == "selftest":
        return asyncio.run(_selftest(args.models))
    return asyncio.run(_serve(args.models, args.socket, args.dev_peers))


if __name__ == "__main__":
    sys.exit(main())
