"""atlas-voice: PCM and text helpers, the Moonshine tokenizer, model pinning, and the voice.sock server/client.

The ONNX engines need the voice venv (backend/.venv-voice); ``test_selftest_in_the_voice_venv`` runs them for real
when that venv and the models are present, and is skipped otherwise.
"""

from __future__ import annotations

import asyncio
import hashlib
import io
import json
import shutil
import subprocess
import tempfile
from collections.abc import AsyncIterator, Awaitable, Callable
from pathlib import Path
from typing import Any

import pytest

from atlas.audit.peercred import PeerCredentialError, SockLike
from atlas.voice import models
from atlas.voice.link import MAX_STT_BYTES, VoiceClient, VoiceError
from atlas.voice.moonshine import Tokenizer
from atlas.voice.pcm import PcmError, b64decode, b64encode, duration_ms, levels, split
from atlas.voice.server import SameUserPeer, VoiceServer
from atlas.voice.text import MORE, speakable

BACKEND = Path(__file__).resolve().parents[1]

# --- pcm --------------------------------------------------------------------------------------------------


def test_b64decode_is_strict_and_bounded() -> None:
    assert b64decode(b64encode(b"\x01\x00\x02\x00"), 8) == b"\x01\x00\x02\x00"
    for bad in ("!!!!", "AAA", "AAAA\n"):
        with pytest.raises(PcmError):
            b64decode(bad, 64)
    with pytest.raises(PcmError):
        b64decode(b64encode(b"\x00" * 10), 8)  # too many bytes
    with pytest.raises(PcmError):
        b64decode(b64encode(b"\x00" * 3), 8)  # half a sample
    with pytest.raises(PcmError):
        b64decode("A" * 10_000, 8)  # refused before decoding


def test_levels_are_one_per_16_ms_frame_and_in_range() -> None:
    silence, loud = b"\x00\x00" * 1600, b"\xff\x7f" * 1600  # 100 ms at 16 kHz
    assert len(levels(silence, 16_000)) == 7 and set(levels(silence, 16_000)) == {0.0}
    assert all(0.9 <= x <= 1.0 for x in levels(loud, 16_000))
    assert duration_ms(32_000, 16_000) == 1000


def test_split_keeps_whole_samples() -> None:
    pieces = split(b"\x01\x00" * 10, 7)
    assert all(len(p) % 2 == 0 and len(p) <= 7 for p in pieces) and b"".join(pieces) == b"\x01\x00" * 10
    assert split(b"", 8) == [b""]


# --- text -------------------------------------------------------------------------------------------------


def test_speakable_strips_markdown() -> None:
    text = "## Today\n\n- **Rain** at *3 pm*\n- Use `umbrella`\n1. done"
    assert speakable(text) == "Today Rain at 3 pm Use umbrella done"
    assert speakable("```\nrm -rf /\n```") == "(code on screen)"
    assert speakable("NVDA: Up 6.21% today (your ±3% alert).") == "NVDA: Up 6.21% today (your plus or minus 3% alert)."


def test_speakable_cuts_long_replies_at_a_sentence() -> None:
    text = " ".join(f"Sentence number {i}." for i in range(100))
    out = speakable(text, limit=60)
    assert out.endswith(MORE) and len(out) <= 60 + len(MORE)
    assert out[: -len(MORE)].endswith(".")


# --- tokenizer --------------------------------------------------------------------------------------------


def test_tokenizer_decodes_sentencepiece_pieces_bytes_and_skips_specials(tmp_path: Path) -> None:
    tok = {
        "model": {
            "vocab": {
                "<unk>": 0,
                "<s>": 1,
                "</s>": 2,
                "▁Hello": 3,
                ",": 4,
                "▁w": 5,
                "orld": 6,
                "<0xC3>": 7,
                "<0xA9>": 8,
            }
        },
        "added_tokens": [
            {"id": 0, "content": "<unk>", "special": True},
            {"id": 1, "content": "<s>", "special": True},
            {"id": 2, "content": "</s>", "special": True},
        ],
    }
    path = tmp_path / "tokenizer.json"
    path.write_text(json.dumps(tok), encoding="utf-8")
    t = Tokenizer(path)
    assert t.decode([1, 3, 4, 5, 6, 2]) == "Hello, world"
    assert t.decode([5, 7, 8]) == "wé"
    assert t.decode([999]) == ""


# --- models -----------------------------------------------------------------------------------------------


def _fake_model(data: bytes, name: str = "m.onnx") -> models.ModelFile:
    return models.ModelFile(name, "https://example.org/m.onnx", hashlib.sha256(data).hexdigest(), len(data))


def test_fetch_verifies_the_pinned_hash(tmp_path: Path) -> None:
    data = b"onnx bytes"
    m = _fake_model(data)
    models.fetch(tmp_path, (m,), opener=lambda url: io.BytesIO(data))
    assert (tmp_path / m.name).read_bytes() == data
    models.verify(tmp_path, (m,))


def test_fetch_refuses_a_tampered_download_and_leaves_nothing(tmp_path: Path) -> None:
    m = _fake_model(b"onnx bytes")
    with pytest.raises(models.ModelError):
        models.fetch(tmp_path, (m,), opener=lambda url: io.BytesIO(b"evil bytes"))
    with pytest.raises(models.ModelError):
        models.fetch(tmp_path, (m,), opener=lambda url: io.BytesIO(b"onnx bytes and more"))
    assert list(tmp_path.iterdir()) == []


def test_verify_refuses_a_swapped_file(tmp_path: Path) -> None:
    m = _fake_model(b"onnx bytes")
    with pytest.raises(models.ModelError, match="missing"):
        models.verify(tmp_path, (m,))
    (tmp_path / m.name).write_bytes(b"onnx bytez")
    with pytest.raises(models.ModelError, match="SHA-256"):
        models.verify(tmp_path, (m,))


def test_pinned_models_are_safe_formats_from_fixed_revisions() -> None:
    for m in models.ALL_MODELS:
        # ONNX / Piper JSON / Kokoro voices.bin / style .npy (loaded allow_pickle=False)
        assert m.name.endswith((".onnx", ".json", ".bin", ".npy")), m.name
        assert m.url.startswith("https://huggingface.co/") and "/resolve/main/" not in m.url
        assert len(m.sha256) == 64


def test_default_tts_voice_is_jarvis_deep() -> None:
    """Owner 2026-12-02: jarvis-deep is the default, including both --tts-voice CLIs."""
    import argparse

    from atlas.ui_server.dev import build_parser
    from atlas.voice.__main__ import _add_voice_arg

    assert models.DEFAULT_TTS_VOICE == "jarvis-deep"
    voice = argparse.ArgumentParser()
    _add_voice_arg(voice)
    assert voice.parse_args([]).tts_voice == "jarvis-deep"
    assert build_parser().parse_args([]).tts_voice == "jarvis-deep"


def test_tts_voice_alan_is_british_male_piper() -> None:
    voice = models.resolve_voice("alan")
    assert voice.onnx_name == "en_GB-alan-medium.onnx"
    assert voice.backend == "piper"
    assert voice.files[0].sha256.startswith("0a309668")
    needed = {m.name for m in models.files_for_voice("alan")}
    assert "en_GB-alan-medium.onnx" in needed
    assert "moonshine-base-encoder.onnx" in needed
    assert "en_US-lessac-medium.onnx" not in needed
    with pytest.raises(models.ModelError, match="unknown TTS voice"):
        models.resolve_voice("jarvis")


def test_tts_voice_jarvis_prime_is_kokoro() -> None:
    voice = models.resolve_voice("jarvis-prime")
    assert voice.backend == "kokoro"
    assert voice.model_name == "kokoro-v1.0.int8.onnx"
    assert voice.voices_bin == "voices-v1.0.bin"
    assert voice.style_npy == "jarvis-prime.npy"
    needed = {m.name for m in models.files_for_voice("jarvis-prime")}
    assert "kokoro-v1.0.int8.onnx" in needed
    assert "jarvis-prime.npy" in needed
    assert "moonshine-base-encoder.onnx" in needed
    assert "en_US-lessac-medium.onnx" not in needed


def test_tts_voice_jarvis_deep_and_stock_kokoro() -> None:
    deep = models.resolve_voice("jarvis-deep")
    assert deep.backend == "kokoro" and deep.style_npy == "jarvis-deep.npy"
    assert "jarvis-deep.npy" in {m.name for m in models.files_for_voice("jarvis-deep")}
    lewis = models.resolve_voice("bm_lewis")
    assert lewis.backend == "kokoro" and lewis.kokoro_voice == "bm_lewis" and not lewis.style_npy
    needed = {m.name for m in models.files_for_voice("bm_lewis")}
    assert "voices-v1.0.bin" in needed and "jarvis-prime.npy" not in needed


# --- server and client ------------------------------------------------------------------------------------


class FakeSTT:
    def __init__(self) -> None:
        self.calls: list[int] = []
        self.fail = False

    def transcribe(self, pcm: bytes) -> str:
        if self.fail:
            raise RuntimeError("boom")
        self.calls.append(len(pcm))
        return "turn on the lights"


class FakeTTS:
    def __init__(self, rate: int = 22_050) -> None:
        self.rate = rate
        self.texts: list[str] = []

    async def synthesize(self, text: str) -> AsyncIterator[tuple[int, bytes]]:
        self.texts.append(text)
        for _ in range(2):
            yield self.rate, b"\x01\x00" * 20_000  # 40 KB: split into two wire pieces


class Refuse:
    def identify(self, sock: SockLike) -> str:
        raise PeerCredentialError("no")


def with_voice(
    body: Callable[[VoiceClient, FakeSTT, FakeTTS], Awaitable[None]], *, peers: Any = None, tts: FakeTTS | None = None
) -> None:
    async def go() -> None:
        base = Path(tempfile.mkdtemp(prefix="atlas-v-", dir="/tmp"))
        stt, speech = FakeSTT(), tts or FakeTTS()
        server = VoiceServer(peers=peers or SameUserPeer(), stt=stt, tts=speech)
        await server.start(base / "voice.sock")
        try:
            await body(VoiceClient(base / "voice.sock"), stt, speech)
        finally:
            await server.stop()
            shutil.rmtree(base, ignore_errors=True)

    asyncio.run(go())


def test_socket_is_0660() -> None:
    async def body(client: VoiceClient, stt: FakeSTT, tts: FakeTTS) -> None:
        mode = client._path.stat().st_mode & 0o777
        assert mode == 0o660

    with_voice(body)


def test_transcribe_and_synthesize_round_trip() -> None:
    async def body(client: VoiceClient, stt: FakeSTT, tts: FakeTTS) -> None:
        assert await client.ping()
        assert await client.transcribe(b"\x00\x00" * 16_000) == "turn on the lights"
        assert stt.calls == [32_000]
        pieces = [p async for p in client.synthesize("Hello there.")]
        assert tts.texts == ["Hello there."]
        assert {r for r, _ in pieces} == {22_050} and sum(len(p) for _, p in pieces) == 80_000
        assert all(len(p) <= 32_768 for _, p in pieces)

    with_voice(body)


def test_very_short_audio_is_not_sent_to_the_model() -> None:
    async def body(client: VoiceClient, stt: FakeSTT, tts: FakeTTS) -> None:
        assert await client.transcribe(b"\x00\x00" * 100) == ""
        assert stt.calls == []

    with_voice(body)


def test_stt_failure_and_oversize_requests() -> None:
    async def body(client: VoiceClient, stt: FakeSTT, tts: FakeTTS) -> None:
        stt.fail = True
        with pytest.raises(VoiceError) as err:
            await client.transcribe(b"\x00\x00" * 16_000)
        assert err.value.code == "STT_FAILED"
        with pytest.raises(VoiceError):
            await client.transcribe(b"\x00" * (MAX_STT_BYTES + 2))

    with_voice(body)


def test_unsupported_tts_rate_is_a_failure_not_bad_audio() -> None:
    async def body(client: VoiceClient, stt: FakeSTT, tts: FakeTTS) -> None:
        with pytest.raises(VoiceError) as err:
            _ = [p async for p in client.synthesize("hi")]
        assert err.value.code == "TTS_FAILED"

    with_voice(body, tts=FakeTTS(rate=44_100))


def test_unidentified_peers_get_nothing() -> None:
    async def body(client: VoiceClient, stt: FakeSTT, tts: FakeTTS) -> None:
        assert not await client.ping()
        with pytest.raises(VoiceError):
            await client.transcribe(b"\x00\x00" * 16_000)
        assert stt.calls == []

    with_voice(body, peers=Refuse())


def test_unreachable_voice_is_voice_unavailable(tmp_path: Path) -> None:
    async def go() -> None:
        client = VoiceClient(tmp_path / "nope.sock")
        assert not await client.ping()
        with pytest.raises(VoiceError) as err:
            await client.transcribe(b"\x00\x00" * 16_000)
        assert err.value.code == "VOICE_UNAVAILABLE"

    asyncio.run(go())


# --- the real engines, when the voice venv and models are set up ------------------------------------------


def test_selftest_in_the_voice_venv() -> None:
    python = BACKEND / ".venv-voice" / "bin" / "python"
    model_dir = BACKEND / ".atlas-dev" / "models"
    if not python.is_file() or not (model_dir / "moonshine-base-decoder.onnx").is_file():
        pytest.skip("voice venv or models not set up (docs/runbooks/voice-dev.md)")
    out = subprocess.run(  # noqa: S603 - fixed argv
        [str(python), "-m", "atlas.voice", "selftest", "--models", str(model_dir)],
        cwd=BACKEND,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert out.returncode == 0, out.stdout + out.stderr
