# Proposal: tap-to-talk audio in `events.v1` and the `atlas-ui` ↔ `atlas-voice` socket

- **Date:** 2026-11-29
- **Author:** Claude Code session with the owner (Phase 3 start, [ADR 0003](../../docs/adr/0003-voice-from-client-device.md))
- **Contracts:** `contracts/events.v1.schema.json` (now 1.2.0), `contracts/services.md` (now 1.5.0), the rules and code catalogue in `contracts/README.md`
- **Bump:** events.v1 MINOR to **1.3.0** (one new client type, one new server type, one optional field each on `ptt.stop` and `Device`; old HUDs ignore all of it). services.md MINOR to **1.6.0** (one new listener).
- **Status:** Approved by the owner 2026-11-29, applied in events.v1 1.3.0 and services.md 1.6.0

## What

ADR 0003 decided that the HUD in a browser is the microphone and the speaker. It left the codec, the transport and the `atlas-ui` ↔ `atlas-voice` path for Phase 3. This proposal settles them in the simplest form that works on the home LAN.

### events.v1

1. **Client `ptt.audio`**, sent only between a successful `ptt.start` and the matching `ptt.stop`:

   ```json
   {"chunk": 0, "pcm": "<base64>"}
   ```

   - `chunk`: integer ≥ 0, counting from 0 within one recording, strictly increasing by 1.
   - `pcm`: base64 (`^[A-Za-z0-9+/]*={0,2}$`) of **16 kHz, mono, signed 16-bit little-endian PCM**, at most 8192 bytes decoded (256 ms). `maxLength` 10924. `x-atlas-sensitive`, so it is never logged.
   - No reply when accepted. Like `activity.ping`, an answer per 100–250 ms chunk would only add traffic. A refused chunk gets one `request.result` with `ok: false` (`NOT_LISTENING`, `INVALID_MESSAGE`, `RATE_LIMITED`), and the server ends that recording.

2. **`ptt.stop`** payload goes from `Empty` to `{"cancel"?: boolean}`. `cancel: true` throws the recording away (Escape, or the user changed their mind). An empty payload still means "done, transcribe it", so old clients are unaffected.

3. **Server `tts.audio`**, sent **only to the device that spoke**, and not while that device is in privacy mode:

   ```json
   {"utterance_id": "a7", "chunk": 0, "t_play": 1795900000150, "sample_rate": 22050, "pcm": "<base64>", "final": false}
   ```

   - `utterance_id`: the assistant utterance being spoken (matches its `transcript.final`).
   - `t_play`: server-clock epoch ms at which the first sample of this chunk should be heard. It is the same clock as the `audio.level` `tts` batches, so the orb and the voice line up (§4.4).
   - `sample_rate`: one of 16000, 22050, 24000 (Piper voices are 22050).
   - `pcm`: base64 of mono s16le, at most 65536 bytes decoded (about 1.5 s at 22.05 kHz). `maxLength` 87384.
   - `final: true` on the last chunk of the utterance.

4. **`Device.can_talk`**: optional boolean, the per-device voice permission ADR 0003 asked for. Absent means the server didn't say (old servers). The server refuses `ptt.start` from a device with `can_talk: false` (`FORBIDDEN_DEVICE`).

5. **Transcript source.** `source: "voice"` already exists. A user utterance that came from `ptt.audio` has `source: "voice"`; the assistant's reply to it has `source: "voice"` when it is spoken.

### Rules (contracts/README.md)

- **Audio is content.** `ptt.audio.pcm` and `tts.audio.pcm` are never logged and never written to disk anywhere. Only the transcript is kept, under the existing 7-day rule.
- **One recording at a time** across all devices. A `ptt.start` while another device is recording, or while ATLAS is thinking, gets `BUSY`. A `ptt.start` while ATLAS is speaking is allowed and interrupts the speech (barge-in, `speaking → listening` is already legal).
- **Limits, enforced by atlas-ui:** at most 30 s of audio per recording, and audio may not arrive faster than 1.5 × real time plus 1 s of slack. Over either limit: `RATE_LIMITED`, and the recording is dropped.
- **Voice can never approve** (unchanged). Nothing in this proposal touches `action.decide` or step-up.

### Code catalogue (README)

- `request.result`: add `VOICE_UNAVAILABLE` (atlas-ui already answers `ptt.start` with it while there is no voice service), `STT_FAILED`, and `NOT_HEARD` (the recording held no speech, or the transcript came back empty).

### services.md

New row in §2, Listeners:

| Listener | Bound to | Who connects | Notes |
|---|---|---|---|
| `atlas-voice` socket | `/run/atlas/voice.sock` | `atlas-ui` only | Newline JSON; peer identity from `SO_PEERCRED`. `stt` (one recording, base64 PCM, answered with the text) and `tts` (text in, a stream of PCM chunks out). Audio is held in memory only. |

`atlas-voice` stays a `core.sock` client with `ping` only. The voice turn reaches atlas-core through atlas-ui, which already knows which device asked.

## How a voice turn runs

```text
browser  ptt.start ─────────────▶ atlas-ui ── voice.start{device} ──▶ atlas-core   state: listening
browser  ptt.audio × n ─────────▶ atlas-ui (buffer, limits)
browser  ptt.stop ──────────────▶ atlas-ui ── stt ──▶ atlas-voice (Moonshine) ── text ──▶ atlas-ui
                                  atlas-ui ── voice.input{device,text} ──▶ atlas-core       state: thinking
                                  atlas-core: transcript.final (user, voice) … orchestrator … transcript.final (assistant, voice)
                                                                                             state: speaking
                                  atlas-ui ── tts{text} ──▶ atlas-voice (Piper) ── pcm chunks ──▶ atlas-ui
browser  ◀── tts.audio (that device only) + audio.level tts (every device) ── atlas-ui
                                  atlas-ui ── voice.spoken ──▶ atlas-core (after the last t_play + duration)   state: idle
```

The `voice.*` operations are new atlas-core control-socket operations for atlas-ui (`control.py` `UI_OPS`). They are code, not contract: the operation list lives in `control.py`'s docstring like the others.

## Why these choices

- **16 kHz PCM, not Opus.** Moonshine wants 16 kHz mono anyway. PCM is 32 KB/s, trivial on a LAN, and needs no codec on either side: no WebCodecs (not in every browser), no Opus decoder dependency on the Pi. Opus can come later as a new `format` field if remote use ever needs it.
- **JSON frames, not binary WebSocket frames.** The contract says every frame is one validated JSON envelope with a `seq`. Keeping audio inside that model keeps validation, sequencing, privacy filtering and rate limiting in one place. Base64 costs a third more bytes, which doesn't matter at 32 KB/s.
- **Whole-recording STT for now.** Moonshine (non-streaming) transcribes a short utterance in well under a second on the Pi-class CPU budget (vendor figures, B1 measures it). `transcript.partial` already exists for when a streaming model replaces it; nothing here blocks that.
- **atlas-ui runs the turn's audio, atlas-core runs the turn.** atlas-core stays device-agnostic for audio; atlas-ui is already the per-device router (privacy filter, step-up). atlas-voice never talks to a browser and holds no device state.

## Alternatives considered

- **Binary WebSocket frames:** smaller, but a second framing with no `seq` and no schema, and a second validation path. Rejected for now.
- **Browser speech APIs (`SpeechRecognition`, `speechSynthesis`):** Chrome sends the audio to Google. Breaks "audio never leaves the LAN". Rejected.
- **atlas-voice drives the turn** (as a `core.sock` client submitting text and asking for replies): it would need to know devices and privacy state. Rejected.

## Who is affected

| Component | Change |
|---|---|
| HUD | Regenerate types. Microphone capture (AudioWorklet, resample to 16 kHz), `ptt.audio` chunks, playback of `tts.audio` at `t_play`, local mic levels for the orb. |
| atlas-ui | `ptt.*` handling, per-device `can_talk`, one-recording lock, limits, voice socket client, TTS fan-out, `audio.level` for TTS. `Permissions-Policy` must allow `microphone=(self)` (today `microphone=()` blocks it). |
| atlas-core | `voice.start`, `voice.input`, `voice.cancel`, `voice.spoken` operations; `source: "voice"` on transcripts; `speaking` state. |
| atlas-voice | New: the socket server, Moonshine STT (ONNX), Piper TTS in a separate process. |
| Mock server | Accept `ptt.audio`; optionally a scenario that plays a short `tts.audio`. |
| Pi | Nothing until atlas-voice is deployed (a unit, a runtime lock, models with SHA-256 in config). |

## Migration

None. Every change is additive. A HUD built before 1.3.0 never sends `ptt.audio` and ignores `tts.audio`.
