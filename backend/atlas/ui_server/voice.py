"""atlas-ui's half of tap-to-talk (ADR 0003; events.v1 1.3.0; contracts/README.md, voice rules).

``VoiceDesk`` is shared by every browser session:

* **One recording at a time** across devices. ``ptt.start`` asks atlas-core (``voice.start``), which also refuses
  while ATLAS is thinking; during ``speaking`` it is barge-in, and the reply being spoken stops here.
* **Limits:** at most 30 s of audio, arriving no faster than 1.5 x real time plus 1 s of slack, chunks numbered
  0, 1, 2, ... Over any of them the recording is dropped (``RATE_LIMITED`` / ``INVALID_MESSAGE``).
* **Audio stays in memory.** The recording is a ``bytearray`` that is cleared as soon as atlas-voice has
  transcribed it; nothing here logs audio or text (sizes and timings only).
* **Speaking.** Every assistant ``transcript.final`` with ``source: "voice"`` is spoken to the device that started
  the turn, and only to it (``tts.audio``; the session's privacy filter withholds it in privacy mode). When
  ``speak_text_replies`` is on, typed turns also arm that device as speaker and speak ``source: "text"``
  assistant lines the same way. Every device gets the ``audio.level`` envelope for the orb, on the same
  ``t_play`` clock. After the last sample has played, atlas-core hears ``voice.spoken`` and leaves ``speaking``
  (a no-op when the turn was typed and core was never in ``speaking``).
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, Final

from atlas.ui_server.protocol import now_ms
from atlas.voice.link import VoiceClient, VoiceError
from atlas.voice.models import DEFAULT_TTS_VOICE, TTS_VOICES, resolve_voice
from atlas.voice.pcm import (
    FRAME_MS,
    MAX_MIC_CHUNK,
    MAX_RECORDING_S,
    MAX_TTS_CHUNK,
    MIC_RATE,
    PcmError,
    b64decode,
    b64encode,
    duration_ms,
    levels,
    split,
)
from atlas.voice.text import speakable

log = logging.getLogger("atlas.ui.voice")
Json = dict[str, Any]

MAX_BYTES: Final = MAX_RECORDING_S * MIC_RATE * 2
RATE_FACTOR: Final = 1.5
RATE_SLACK_S: Final = 1.0
REPLY_UNITS: Final = frozenset({"metric", "imperial"})  # events.v1 1.17.0 ReplyUnits
MIN_SPEECH_BYTES: Final = MIC_RATE * 2 // 4  # 250 ms: shorter is a mis-tap
LEAD_MS: Final = 200  # tts.audio and audio.level are sent at least this far ahead of t_play (§4.4: >= 100 ms)
LEVELS_PER_BATCH: Final = 64
SPOKEN_GRACE_MS: Final = 250

CoreCall = Callable[..., Awaitable[Json | None]]
Deliver = Callable[[str, str, Json], Awaitable[None]]  # (device_id, type, payload) to that device's sessions
Broadcast = Callable[[str, Json], Awaitable[None]]  # (type, payload) to every session, outside the shared model


@dataclass(frozen=True)
class Outcome:
    ok: bool
    code: str | None = None
    message: str | None = None


@dataclass
class _Recording:
    device_id: str
    started: float
    buf: bytearray = field(default_factory=bytearray)
    next_chunk: int = 0
    units: str | None = None  # from ptt.start (events.v1 1.17.0), passed on with voice.input


class VoiceDesk:
    def __init__(
        self,
        client: VoiceClient,
        *,
        core_call: CoreCall,
        deliver: Deliver,
        broadcast: Broadcast,
        wall_ms: Callable[[], int] = now_ms,
        monotonic: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._client = client
        self._core = core_call
        self._deliver = deliver
        self._broadcast = broadcast
        self._wall = wall_ms
        self._mono = monotonic
        self._sleep = sleep
        self.recording: _Recording | None = None
        self.speaker: str | None = None  # the device a voice turn's replies are spoken to
        self._queue: list[tuple[str, str]] = []  # (utterance_id, text) waiting to be spoken
        self._tts: asyncio.Task[None] | None = None
        self.tts_voice: str = DEFAULT_TTS_VOICE
        #: When True, typed chat replies are spoken to the device that sent ``text.input``.
        self.speak_text_replies: bool = False
        self._apply_task: asyncio.Task[None] | None = None
        #: When this says the device is in privacy mode, the utterance is not learned from.
        self.privacy_on: Callable[[str], bool] | None = None
        #: Resource id the next spoken turn is about, or None (proposal 2026-12-23-hud-pin).
        self.pin_for: Callable[[str], str | None] | None = None

    def voice_catalog(self) -> list[dict[str, str]]:
        return [{"id": v.id, "label": v.label} for v in TTS_VOICES.values()]

    def set_tts_voice(self, voice_id: str) -> str:
        """Remember the preferred TTS voice and ask atlas-voice to warm it (Mac settings)."""
        applied = resolve_voice(voice_id).id
        self.tts_voice = applied
        try:
            self._apply_task = asyncio.get_running_loop().create_task(self._apply_voice(applied))
        except RuntimeError:
            self._apply_task = None  # no loop yet; next synthesize still passes tts_voice
        return applied

    async def _apply_voice(self, voice_id: str) -> None:
        try:
            await self._client.set_voice(voice_id)
        except Exception as exc:
            log.warning("could not apply tts voice %s: %s", voice_id, type(exc).__name__)

    # --- recording ------------------------------------------------------------------------------

    async def start(self, device_id: str, units: str | None = None) -> Outcome:
        if self.recording is not None:
            return Outcome(False, "BUSY", "Someone else is talking to ATLAS")
        if not await self._client.ping():
            return Outcome(False, "VOICE_UNAVAILABLE", "Voice isn't running; type instead")
        reply = await self._core("voice.start", device_id=device_id)
        if reply is None:
            return Outcome(False, "CORE_UNREACHABLE", "ATLAS core is offline")
        if not reply.get("ok"):
            return Outcome(False, str(reply.get("code") or "INTERNAL"))
        self._stop_speaking()  # barge-in: core already moved speaking -> listening
        self.speaker = None
        self.recording = _Recording(device_id, self._mono(), units=units if units in REPLY_UNITS else None)
        log.info("%s started recording", device_id)
        return Outcome(True)

    async def audio(self, device_id: str, chunk: int, pcm_b64: str) -> Outcome:
        rec = self.recording
        if rec is None or rec.device_id != device_id:
            return Outcome(False, "NOT_LISTENING")
        if chunk != rec.next_chunk:
            return await self._abort(rec, "INVALID_MESSAGE", "Audio chunks out of order")
        try:
            pcm = b64decode(pcm_b64, MAX_MIC_CHUNK)
        except PcmError:
            return await self._abort(rec, "INVALID_MESSAGE", "Bad audio chunk")
        total = len(rec.buf) + len(pcm)
        allowed_s = RATE_FACTOR * (self._mono() - rec.started) + RATE_SLACK_S
        if total > MAX_BYTES:
            return await self._abort(rec, "RATE_LIMITED", "Recordings stop at 30 seconds")
        if total / (MIC_RATE * 2) > allowed_s:
            return await self._abort(rec, "RATE_LIMITED", "Audio arrived faster than real time")
        rec.buf += pcm
        rec.next_chunk += 1
        return Outcome(True)

    async def stop(self, device_id: str, *, cancel: bool = False) -> Outcome:
        rec = self.recording
        if rec is None or rec.device_id != device_id:
            return Outcome(False, "NOT_LISTENING")
        self.recording = None
        pcm = bytes(rec.buf)
        rec.buf.clear()
        seconds = len(pcm) / (MIC_RATE * 2)
        if cancel:
            await self._core("voice.cancel", device_id=device_id)
            return Outcome(True)
        if len(pcm) < MIN_SPEECH_BYTES:
            await self._core("voice.cancel", device_id=device_id)
            return Outcome(False, "NOT_HEARD", "Hold the button while you speak")
        t0 = self._mono()
        try:
            text = (await self._client.transcribe(pcm)).strip()
        except VoiceError as exc:
            await self._core("voice.cancel", device_id=device_id)
            log.warning("%s: transcription failed (%s)", device_id, exc.code)
            return Outcome(False, exc.code, "Couldn't transcribe that; try again or type")
        finally:
            del pcm
        log.info(
            "%s: %.1f s transcribed in %d ms (%d chars)", device_id, seconds, (self._mono() - t0) * 1000, len(text)
        )
        if not text:
            await self._core("voice.cancel", device_id=device_id)
            return Outcome(False, "NOT_HEARD", "I didn't catch that")
        self.speaker = device_id
        private = self.privacy_on is not None and self.privacy_on(device_id)
        spoken = text[:2000]
        pin = self.pin_for(device_id) if self.pin_for is not None and not private else None
        if pin:
            from atlas.core.pin import attach_pin

            spoken = attach_pin(spoken, pin)
        fields: dict[str, Any] = {"device_id": device_id, "text": spoken}
        if private:
            fields["privacy"] = True
        if rec.units is not None:
            fields["units"] = rec.units
        reply = await self._core("voice.input", **fields)
        if reply is None or not reply.get("ok"):
            self.speaker = None
            if reply is not None and reply.get("code") != "NOT_LISTENING":
                await self._core("voice.cancel", device_id=device_id)
            code = "CORE_UNREACHABLE" if reply is None else str(reply.get("code") or "INTERNAL")
            return Outcome(False, code)
        return Outcome(True)

    async def drop(self, device_id: str) -> None:
        """A session closed: its recording (if any) goes away with it."""
        rec = self.recording
        if rec is not None and rec.device_id == device_id:
            self.recording = None
            rec.buf.clear()
            await self._core("voice.cancel", device_id=device_id)

    async def _abort(self, rec: _Recording, code: str, message: str) -> Outcome:
        if self.recording is rec:
            self.recording = None
        rec.buf.clear()
        await self._core("voice.cancel", device_id=rec.device_id)
        log.warning("%s: recording dropped (%s)", rec.device_id, code)
        return Outcome(False, code, message)

    # --- speaking -------------------------------------------------------------------------------

    def arm_text_speaker(self, device_id: str) -> bool:
        """Before a typed turn: if speak-text is on, route the next assistant reply to this device.

        True when armed: atlas-ui then sends ``speak`` with the ``text.input``, so core holds ``speaking`` (and the orb
        its voice animation) until ``voice.spoken``, as for a spoken turn.
        """
        if not self.speak_text_replies:
            log.debug("speak-text off; not arming %s", device_id)
            return False
        self._stop_speaking()
        self.speaker = device_id
        log.info("%s armed for typed reply TTS", device_id)
        return True

    def on_core_event(self, type_: str, payload: Json) -> None:
        """Called for every atlas-core event (``UiServer._apply``)."""
        if type_ != "transcript.final" or payload.get("role") != "assistant":
            return
        source = payload.get("source")
        if not (source == "voice" or (source == "text" and self.speak_text_replies)):
            return
        if self.speaker is None:
            log.debug("assistant %s final with no speaker; not speaking", source)
            return
        self._queue.append((str(payload["utterance_id"]), str(payload["text"])))
        if self._tts is None or self._tts.done():
            log.info("speaking %s reply to %s (%d chars)", source, self.speaker, len(str(payload.get("text") or "")))
            self._tts = asyncio.ensure_future(self._speak(self.speaker))

    def _stop_speaking(self) -> None:
        self._queue.clear()
        if self._tts is not None and not self._tts.done():
            self._tts.cancel()
        self._tts = None

    async def close(self) -> None:
        task = self._tts
        self._stop_speaking()
        if task is not None:
            await asyncio.gather(task, return_exceptions=True)

    async def _speak(self, device_id: str) -> None:
        end = float(self._wall())
        try:
            while self._queue:
                uid, text = self._queue.pop(0)
                spoken = speakable(text)
                if spoken:
                    end = await self._speak_one(device_id, uid, spoken, end)
        except VoiceError as exc:
            log.warning("speaking to %s failed (%s)", device_id, exc.code)
        except Exception as exc:  # the turn must still end: fall through to voice.spoken
            log.error("speaking to %s failed: %s", device_id, type(exc).__name__)
        wait_ms = end - self._wall() + SPOKEN_GRACE_MS
        if wait_ms > 0:
            await self._sleep(wait_ms / 1000)
        if self.speaker == device_id and self.recording is None:
            self.speaker = None
            await self._core("voice.spoken")

    async def _speak_one(self, device_id: str, uid: str, text: str, not_before: float) -> float:
        """Stream one utterance; returns the server-clock time its last sample finishes."""
        chunk, t_next, rate = 0, float(not_before), 22_050
        async for rate, pcm in self._client.synthesize(text, voice=self.tts_voice):
            for piece in split(pcm, MAX_TTS_CHUNK):
                if not piece:
                    continue
                t_play = max(t_next, float(self._wall() + LEAD_MS))
                await self._deliver(
                    device_id,
                    "tts.audio",
                    {
                        "utterance_id": uid,
                        "chunk": chunk,
                        "t_play": t_play,
                        "sample_rate": rate,
                        "pcm": b64encode(piece),
                        "final": False,
                    },
                )
                lv = levels(piece, rate)
                for i in range(0, len(lv), LEVELS_PER_BATCH):
                    await self._broadcast(
                        "audio.level",
                        {
                            "stream": "tts",
                            "t_play": t_play + i * FRAME_MS,
                            "frame_ms": FRAME_MS,
                            "levels": lv[i : i + LEVELS_PER_BATCH],
                        },
                    )
                chunk += 1
                t_next = t_play + duration_ms(len(piece), rate)
        final_t = max(t_next, float(self._wall() + LEAD_MS))
        with contextlib.suppress(Exception):
            await self._deliver(
                device_id,
                "tts.audio",
                {"utterance_id": uid, "chunk": chunk, "t_play": final_t, "sample_rate": rate, "pcm": "", "final": True},
            )
        return t_next
