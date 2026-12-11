"""atlas-ui's half of tap-to-talk: recording limits, the STT hand-off, speaking to the right device, and the
session rules (permission, no reply on accepted chunks, audio never logged, privacy withholds tts.audio)."""

from __future__ import annotations

import asyncio
import itertools
import logging
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest

from atlas.ui_server import privacy
from atlas.ui_server.devices import DeviceRegistry
from atlas.ui_server.security import SECURITY_HEADERS
from atlas.ui_server.voice import LEAD_MS, VoiceDesk
from atlas.voice.link import VoiceError
from atlas.voice.pcm import b64decode, b64encode

Json = dict[str, Any]
SECOND = b"\x10\x00" * 16_000  # 1 s of 16 kHz audio


class FakeVoice:
    def __init__(self) -> None:
        self.up = True
        self.text = "what time is it"
        self.stt_error: str | None = None
        self.heard: list[int] = []
        self.said: list[str] = []
        self.voices: list[str | None] = []

    async def ping(self) -> bool:
        return self.up

    async def transcribe(self, pcm: bytes) -> str:
        if self.stt_error:
            raise VoiceError(self.stt_error)
        self.heard.append(len(pcm))
        return self.text

    async def synthesize(self, text: str, *, voice: str | None = None) -> AsyncIterator[tuple[int, bytes]]:
        self.said.append(text)
        self.voices.append(voice)
        yield 22_050, b"\x01\x00" * 22_050  # 1 s
        yield 22_050, b"\x01\x00" * 11_025  # 0.5 s


class Clock:
    def __init__(self) -> None:
        self.wall = 1_800_000_000_000
        self.mono = 100.0


class Rig:
    def __init__(self) -> None:
        self.voice = FakeVoice()
        self.clock = Clock()
        self.core: list[tuple[str, Json]] = []
        self.core_reply: Json | None = {"ok": True}
        self.delivered: list[tuple[str, str, Json]] = []
        self.broadcast: list[tuple[str, Json]] = []
        self.slept: list[float] = []
        self.desk = VoiceDesk(
            self.voice,  # type: ignore[arg-type]
            core_call=self._core,
            deliver=self._deliver,
            broadcast=self._broadcast,
            wall_ms=lambda: self.clock.wall,
            monotonic=lambda: self.clock.mono,
            sleep=self._sleep,
        )

    async def _core(self, op: str, **fields: Any) -> Json | None:
        self.core.append((op, fields))
        return self.core_reply

    async def _deliver(self, device_id: str, type_: str, payload: Json) -> None:
        self.delivered.append((device_id, type_, payload))

    async def _broadcast(self, type_: str, payload: Json) -> None:
        self.broadcast.append((type_, payload))

    async def _sleep(self, s: float) -> None:
        self.slept.append(s)

    def ops(self) -> list[str]:
        return [op for op, _ in self.core]

    async def record(self, device: str, pcm: bytes, chunk_bytes: int = 3200) -> None:
        for i in range(0, len(pcm), chunk_bytes):
            self.clock.mono += chunk_bytes / 32_000
            out = await self.desk.audio(device, i // chunk_bytes, b64encode(pcm[i : i + chunk_bytes]))
            assert out.ok, out


def run(coro: Any) -> Any:
    return asyncio.run(coro)


def test_a_recording_is_transcribed_and_handed_to_core() -> None:
    async def go() -> None:
        r = Rig()
        assert (await r.desk.start("dev-a")).ok
        await r.record("dev-a", SECOND * 2)
        assert (await r.desk.stop("dev-a")).ok
        assert r.voice.heard == [64_000]
        assert r.core == [
            ("voice.start", {"device_id": "dev-a"}),
            ("voice.input", {"device_id": "dev-a", "text": "what time is it"}),
        ]
        assert r.desk.recording is None and r.desk.speaker == "dev-a"

    run(go())


def test_privacy_mode_is_told_to_core_with_the_transcript() -> None:
    async def go() -> None:
        r = Rig()
        r.desk.privacy_on = lambda _device: True
        assert (await r.desk.start("dev-a")).ok
        await r.record("dev-a", SECOND * 2)
        assert (await r.desk.stop("dev-a")).ok
        assert r.core[-1] == ("voice.input", {"device_id": "dev-a", "text": "what time is it", "privacy": True})

    run(go())


def test_one_recording_at_a_time() -> None:
    async def go() -> None:
        r = Rig()
        assert (await r.desk.start("dev-a")).ok
        assert (await r.desk.start("dev-b")).code == "BUSY"
        assert (await r.desk.audio("dev-b", 0, b64encode(b"\x00\x00"))).code == "NOT_LISTENING"
        assert (await r.desk.stop("dev-b")).code == "NOT_LISTENING"

    run(go())


def test_voice_down_or_core_refusal_starts_nothing() -> None:
    async def go() -> None:
        r = Rig()
        r.voice.up = False
        assert (await r.desk.start("dev-a")).code == "VOICE_UNAVAILABLE" and r.core == []
        r.voice.up = True
        r.core_reply = {"ok": False, "code": "BUSY"}
        assert (await r.desk.start("dev-a")).code == "BUSY" and r.desk.recording is None
        r.core_reply = None
        assert (await r.desk.start("dev-a")).code == "CORE_UNREACHABLE"

    run(go())


@pytest.mark.parametrize(
    ("chunk", "pcm", "code"),
    [
        (1, b64encode(b"\x00\x00"), "INVALID_MESSAGE"),  # out of order
        (0, "not base64!", "INVALID_MESSAGE"),
        (0, b64encode(b"\x00" * 8194), "INVALID_MESSAGE"),  # over 256 ms
    ],
)
def test_bad_chunks_drop_the_recording(chunk: int, pcm: str, code: str) -> None:
    async def go() -> None:
        r = Rig()
        await r.desk.start("dev-a")
        assert (await r.desk.audio("dev-a", chunk, pcm)).code == code
        assert r.desk.recording is None and r.ops()[-1] == "voice.cancel"

    run(go())


def test_audio_faster_than_real_time_is_rate_limited() -> None:
    async def go() -> None:
        r = Rig()
        await r.desk.start("dev-a")
        results = [await r.desk.audio("dev-a", i, b64encode(b"\x00" * 8192)) for i in range(8)]  # 2 s at once
        codes = [x.code for x in results]
        assert codes[:3] == [None] * 3 and codes[3] == "RATE_LIMITED"  # 1 s of slack, then dropped
        assert set(codes[4:]) == {"NOT_LISTENING"}
        assert r.desk.recording is None and r.ops()[-1] == "voice.cancel"

    run(go())


def test_recordings_stop_at_thirty_seconds() -> None:
    async def go() -> None:
        r = Rig()
        await r.desk.start("dev-a")
        await r.record("dev-a", SECOND * 30, chunk_bytes=8000)
        r.clock.mono += 1
        assert (await r.desk.audio("dev-a", 120, b64encode(b"\x00" * 8000))).code == "RATE_LIMITED"

    run(go())


def test_cancel_short_empty_and_failed_recordings_never_reach_the_model() -> None:
    async def go() -> None:
        r = Rig()
        for setup, expect in [
            ("cancel", True),
            ("short", "NOT_HEARD"),
            ("empty", "NOT_HEARD"),
            ("stt", "STT_FAILED"),
        ]:
            r.voice.text, r.voice.stt_error = (
                ("" if setup == "empty" else "hi"),
                ("STT_FAILED" if setup == "stt" else None),
            )
            await r.desk.start("dev-a")
            await r.record("dev-a", SECOND[:3200] if setup == "short" else SECOND)
            out = await r.desk.stop("dev-a", cancel=setup == "cancel")
            assert out.ok if expect is True else out.code == expect, (setup, out)
            assert r.ops()[-1] == "voice.cancel"
        assert "voice.input" not in r.ops()

    run(go())


def test_a_closed_session_drops_its_recording() -> None:
    async def go() -> None:
        r = Rig()
        await r.desk.start("dev-a")
        await r.desk.drop("dev-b")
        assert r.desk.recording is not None
        await r.desk.drop("dev-a")
        assert r.desk.recording is None and r.ops()[-1] == "voice.cancel"

    run(go())


def _assistant(uid: str, text: str, source: str = "voice") -> Json:
    return {"utterance_id": uid, "role": "assistant", "text": text, "source": source}


def test_voice_replies_are_spoken_to_the_device_that_asked_only() -> None:
    async def go() -> None:
        r = Rig()
        await r.desk.start("dev-a")
        await r.record("dev-a", SECOND)
        await r.desk.stop("dev-a")
        r.desk.on_core_event("transcript.final", _assistant("a1", "It's **3 pm**."))
        await asyncio.gather(r.desk._tts)  # type: ignore[arg-type]
        assert r.voice.said == ["It's 3 pm."]
        assert r.voice.voices == [r.desk.tts_voice]
        audio = [p for d, t, p in r.delivered if t == "tts.audio"]
        assert {d for d, t, _ in r.delivered} == {"dev-a"}
        assert [p["chunk"] for p in audio] == [0, 1, 2] and [p["final"] for p in audio] == [False, False, True]
        assert audio[-1]["pcm"] == ""
        assert sum(len(b64decode(p["pcm"], 65536)) for p in audio) == 3 * 22_050
        assert audio[0]["t_play"] >= r.clock.wall + LEAD_MS
        for a, b in itertools.pairwise(audio):  # gapless: each chunk starts where the last ended
            assert b["t_play"] == pytest.approx(a["t_play"] + len(b64decode(a["pcm"], 65536)) / 2 / 22.05)
        assert r.broadcast and all(t == "audio.level" and p["stream"] == "tts" for t, p in r.broadcast)
        assert r.ops()[-1] == "voice.spoken" and r.desk.speaker is None
        assert r.slept and r.slept[0] > 1.4  # waits for playback to end before telling core

    run(go())


def test_typed_replies_and_user_lines_are_not_spoken() -> None:
    async def go() -> None:
        r = Rig()
        r.desk.speaker = "dev-a"
        r.desk.on_core_event("transcript.final", _assistant("a1", "typed", source="text"))
        r.desk.on_core_event("transcript.final", {**_assistant("u1", "me"), "role": "user"})
        r.desk.speaker = None
        r.desk.on_core_event("transcript.final", _assistant("a2", "nobody asked"))
        await asyncio.sleep(0)
        assert r.voice.said == [] and r.delivered == []

    run(go())


def test_typed_replies_are_spoken_when_speak_text_is_on() -> None:
    async def go() -> None:
        r = Rig()
        r.desk.speak_text_replies = True
        r.desk.arm_text_speaker("dev-a")
        r.desk.on_core_event("transcript.final", _assistant("a1", "Hello from typing.", source="text"))
        await asyncio.gather(r.desk._tts)  # type: ignore[arg-type]
        assert r.voice.said == ["Hello from typing."]
        assert {d for d, t, _ in r.delivered if t == "tts.audio"} == {"dev-a"}

    run(go())


def test_arm_text_speaker_is_a_no_op_when_speak_text_is_off() -> None:
    r = Rig()
    r.desk.arm_text_speaker("dev-a")
    assert r.desk.speaker is None


def test_barge_in_stops_the_reply_being_spoken() -> None:
    async def go() -> None:
        r = Rig()
        r.desk.speaker = "dev-a"
        r.desk.on_core_event("transcript.final", _assistant("a1", "a long answer"))
        assert (await r.desk.start("dev-b")).ok
        await asyncio.sleep(0.01)
        assert r.desk._tts is None
        assert "voice.spoken" not in r.ops()

    run(go())


def test_tts_failure_still_ends_the_turn() -> None:
    async def go() -> None:
        r = Rig()

        async def broken(text: str) -> AsyncIterator[tuple[int, bytes]]:
            raise VoiceError("TTS_FAILED")
            yield  # pragma: no cover

        r.voice.synthesize = broken  # type: ignore[method-assign]
        r.desk.speaker = "dev-a"
        r.desk.on_core_event("transcript.final", _assistant("a1", "hello"))
        await asyncio.gather(r.desk._tts)  # type: ignore[arg-type]
        assert r.ops() == ["voice.spoken"]

    run(go())


# --- session and server rules ----------------------------------------------------------------------------


def test_privacy_mode_withholds_spoken_audio_but_not_the_envelope() -> None:
    p = {"utterance_id": "a1", "chunk": 0, "t_play": 1.0, "sample_rate": 22050, "pcm": "AAAA", "final": False}
    assert privacy.filter_outgoing("tts.audio", p, True, 0) is None
    lv = {"stream": "tts", "t_play": 1.0, "frame_ms": 16, "levels": [0.5]}
    assert privacy.filter_outgoing("audio.level", lv, True, 0) == lv


def test_the_microphone_is_allowed_for_this_origin_only() -> None:
    policy = SECURITY_HEADERS["Permissions-Policy"]
    assert "microphone=(self)" in policy and "camera=()" in policy


def test_voice_permission_is_per_device_and_live(tmp_path: Path) -> None:
    reg = DeviceRegistry(tmp_path, b"k" * 32)
    device, _ = reg.add("remote")
    assert reg.can_talk(device.device_id)
    assert reg.set_voice(device.device_id, False) and not reg.can_talk(device.device_id)
    assert reg.set_voice(device.device_id, True) and reg.can_talk(device.device_id)
    reg.revoke(device.device_id)
    assert not reg.can_talk(device.device_id) and not reg.set_voice(device.device_id, True)


def test_session_ptt_flow_no_reply_per_chunk_and_audio_never_logged(caplog: pytest.LogCaptureFixture) -> None:
    from tests.test_ui_session import Rig as SessionRig

    async def go() -> None:
        s = SessionRig()
        n = iter(range(1, 1000))

        async def send(type_: str, payload: Json) -> None:
            await s.client(next(n), type_, payload)

        desk_rig = Rig()
        s.backend.voice = desk_rig.desk
        desk_rig.core_reply = {"ok": True}
        await s.session.snapshot()
        assert s.frames[-1]["payload"]["device"]["can_talk"] is True
        before = len(s.frames)
        await send("ptt.start", {})
        assert s.frames[-1]["payload"]["ok"] is True
        secret_audio = b64encode(b"\x41\x42" * 1600)
        for i in range(10):
            desk_rig.clock.mono += 0.1
            await send("ptt.audio", {"chunk": i, "pcm": secret_audio})
        assert len(s.frames) == before + 1  # no reply for accepted chunks
        await send("ptt.stop", {})
        assert s.frames[-1]["payload"]["ok"] is True
        assert ("voice.input", {"device_id": "dev-1", "text": "what time is it"}) in desk_rig.core
        s.backend.talk = False
        await send("ptt.start", {})
        assert s.frames[-1]["payload"]["code"] == "FORBIDDEN_DEVICE"

    with caplog.at_level(logging.DEBUG):
        asyncio.run(go())
    assert "QUJB" not in caplog.text  # base64 of the audio bytes


def test_session_without_voice_says_so() -> None:
    from tests.test_ui_session import Rig as SessionRig

    async def go() -> None:
        s = SessionRig()
        n = iter(range(1, 1000))

        async def send(type_: str, payload: Json) -> None:
            await s.client(next(n), type_, payload)

        await s.session.snapshot()
        assert s.frames[-1]["payload"]["device"]["can_talk"] is False
        await send("ptt.start", {})
        assert s.frames[-1]["payload"]["code"] == "VOICE_UNAVAILABLE"
        await send("ptt.audio", {"chunk": 0, "pcm": "AAAA"})
        assert s.frames[-1]["payload"]["code"] == "NOT_LISTENING"

    asyncio.run(go())


def test_atlas_ui_overwrites_host_voice_from_its_own_ping(tmp_path: Path) -> None:
    """Core can't open voice.sock on the Pi; atlas-ui patches host.status.voice for the HUD badge."""
    from atlas.ui_server.app import build_server
    from atlas.ui_server.config import UiConfig

    cfg = UiConfig(
        port=443,
        tls_cert=tmp_path / "c.pem",
        tls_key=tmp_path / "k.pem",
        device_key=b"k" * 32,
        pin_hash="$argon2id$v=19$m=16,t=2,p=1$c2FsdHNhbHQ$dummy",
        state_dir=tmp_path,
        voice_socket=tmp_path / "voice.sock",
    )
    server = build_server(cfg)
    core_host = {
        "pi": {"cpu_pct": 1, "ram_pct": 2, "temp_c": 3, "disk_write_mb_24h": 0},
        "llm": {"power": "unknown", "link": "down", "service": "unknown"},
        "voice": {"status": "unavailable", "wake_word": "off"},
    }
    assert server._with_voice_status(core_host)["voice"]["status"] == "unavailable"
    server._voice_reachable = True
    assert server._with_voice_status(core_host)["voice"] == {"status": "ok", "wake_word": "off"}
    server._publish_host(core_host)
    assert server.model.host["voice"]["status"] == "ok"
    bare = UiConfig(
        port=443,
        tls_cert=tmp_path / "c.pem",
        tls_key=tmp_path / "k.pem",
        device_key=b"k" * 32,
        pin_hash="$argon2id$v=19$m=16,t=2,p=1$c2FsdHNhbHQ$dummy",
        state_dir=tmp_path / "novoice",
    )
    (tmp_path / "novoice").mkdir()
    no_voice = build_server(bare)
    assert no_voice._with_voice_status(core_host)["voice"]["status"] == "unavailable"


def test_arm_text_speaker_says_whether_it_armed() -> None:
    r = Rig()
    assert r.desk.arm_text_speaker("dev-a") is False
    r.desk.speak_text_replies = True
    assert r.desk.arm_text_speaker("dev-a") is True and r.desk.speaker == "dev-a"


@pytest.mark.parametrize(
    ("speak_text", "privacy_on", "forwarded"),
    [(True, False, True), (False, False, None), (True, True, None)],
)
def test_atlas_ui_tells_core_a_typed_reply_will_be_spoken(
    speak_text: bool, privacy_on: bool, forwarded: bool | None
) -> None:
    from tests.test_ui_session import Rig as SessionRig

    async def go() -> None:
        s = SessionRig()
        desk = Rig()
        desk.desk.speak_text_replies = speak_text
        s.backend.voice = desk.desk
        s.session.privacy = {"on": privacy_on, "reason": "user"}
        await s.session.snapshot()
        await s.client(1, "text.input", {"text": "what time is it"})
        op, fields = s.backend.calls[-1]
        assert op == "text.input"
        assert fields.get("speak") is forwarded

    asyncio.run(go())
