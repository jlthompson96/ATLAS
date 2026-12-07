"""atlas-voice command line.

    python -m atlas.voice fetch --models DIR        # download the pinned models, verify SHA-256
    python -m atlas.voice serve --models DIR --socket PATH [--tts-voice jarvis-deep] [--dev-peers]
    python -m atlas.voice selftest --models DIR [--tts-voice jarvis-deep]

Runs from the voice venv (``backend/.venv-voice`` from requirements-voice-mac.lock on the Mac, requirements-voice.lock
on the Pi): onnxruntime, Piper, and Kokoro live there.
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

from atlas.voice.models import (
    DEFAULT_TTS_VOICE,
    TTS_VOICES,
    ModelError,
    fetch,
    files_for_voice,
    resolve_voice,
    verify,
)


def _resample(pcm: bytes, src: int, dst: int) -> bytes:
    """Linear resampling for the self-test only (Piper's 22.05 kHz -> Moonshine's 16 kHz)."""
    import numpy as np

    x = np.frombuffer(pcm, dtype="<i2").astype(np.float32)
    n = int(len(x) * dst / src)
    y = np.interp(np.linspace(0, len(x) - 1, n), np.arange(len(x)), x)
    return bytes(np.clip(y, -32768, 32767).astype("<i2").tobytes())


async def _selftest(models: Path, voice_id: str) -> int:
    from atlas.voice.bank import VoiceBank
    from atlas.voice.moonshine import MoonshineSTT

    voice = resolve_voice(voice_id)
    sentence = "The weather in Boston is sunny and seventy two degrees."
    tts = VoiceBank(models, default_voice=voice.id)
    t0 = time.monotonic()
    pieces = [(rate, pcm) async for rate, pcm in tts.synthesize(sentence)]
    await tts.close()
    rate = pieces[0][0]
    audio = b"".join(p for _, p in pieces)
    print(f"tts ({voice.id}): {len(audio) / 2 / rate:.2f} s of audio at {rate} Hz in {time.monotonic() - t0:.2f} s")
    stt = MoonshineSTT(models)
    t0 = time.monotonic()
    text = stt.transcribe(_resample(audio, rate, 16_000))
    print(f"stt: {text!r} in {time.monotonic() - t0:.2f} s")

    def words(s: str) -> set[str]:
        return {w.strip(".,").lower() for w in s.split()}

    overlap = len(words(sentence) & words(text)) / len(words(sentence))
    print(f"word overlap {overlap:.0%}")
    return 0 if overlap >= 0.5 else 1  # Piper varies its delivery on purpose (noise_scale); 0.7 flaked


async def _serve(models: Path, socket_path: Path | None, dev_peers: bool, voice_id: str) -> int:
    from atlas.service_runtime import ServiceError, systemd_socket
    from atlas.voice.bank import VoiceBank
    from atlas.voice.moonshine import MoonshineSTT
    from atlas.voice.server import KernelPeer, PeerAuthenticator, SameUserPeer, VoiceServer

    log = logging.getLogger("atlas.voice")
    try:
        sock = systemd_socket()
    except ServiceError as exc:
        print(f"atlas-voice: {exc}", file=sys.stderr)
        return 2
    if sock is None and socket_path is None:
        print("atlas-voice: no socket from systemd and no --socket given", file=sys.stderr)
        return 2
    voice = resolve_voice(voice_id)
    t0 = time.monotonic()
    stt = MoonshineSTT(models)
    tts = VoiceBank(models, default_voice=voice.id)
    await tts.warm()
    log.info("models loaded in %.1f s (tts voice %s)", time.monotonic() - t0, voice.id)
    peers: PeerAuthenticator = SameUserPeer() if dev_peers else KernelPeer()
    server = VoiceServer(peers=peers, stt=stt, tts=tts)
    if sock is not None:
        await server.start(sock=sock)
    else:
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


def _add_voice_arg(p: argparse.ArgumentParser) -> None:
    p.add_argument(
        "--tts-voice",
        default=DEFAULT_TTS_VOICE,
        choices=sorted(TTS_VOICES),
        help=(
            "TTS voice id (default: jarvis-deep). "
            "'alan' is Piper British male; 'jarvis-prime' is Kokoro British butler "
            "(broduer/Jarvis, Apache-2.0 — not a Marvel/Bettany clone)."
        ),
    )


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m atlas.voice")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("fetch", "serve", "selftest"):
        p = sub.add_parser(name)
        p.add_argument("--models", type=Path, required=True)
        if name == "serve":
            p.add_argument("--socket", type=Path, default=None)
            p.add_argument("--dev-peers", action="store_true")
            _add_voice_arg(p)
        elif name == "selftest":
            _add_voice_arg(p)
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    try:
        if args.cmd == "fetch":
            fetch(args.models, progress=print)
            return 0
        voice_id = getattr(args, "tts_voice", DEFAULT_TTS_VOICE)
        verify(args.models, files_for_voice(voice_id))
    except ModelError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    if args.cmd == "selftest":
        return asyncio.run(_selftest(args.models, args.tts_voice))
    return asyncio.run(_serve(args.models, args.socket, args.dev_peers, args.tts_voice))


if __name__ == "__main__":
    sys.exit(main())
