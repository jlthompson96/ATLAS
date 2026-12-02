# Proposal: `voice.sock` can switch the TTS voice (`set_voice`, optional `voice` on `tts`)

- **Date:** 2026-12-01 (the code). This file was written on 2026-12-02. No proposal was on file, and `services.md` was not edited.
- **Author:** not recorded. The change is commit `b42980a706b373c74f7aaf83e8110345c7496bc2` (`voice: Kokoro jarvis-deep/prime/classic + Piper alan, Settings TTS picker`).
- **Contract:** `contracts/services.md`, the `atlas-voice` socket row in §2. events.v1 was not changed. The HUD still receives speech as `tts.audio`.
- **Bump:** services.md PATCH to **1.8.1**, the same revision as `markets.refresh` on `market.sock` ([`2026-12-01-markets-refresh`](2026-12-01-markets-refresh.md)). The row gains `set_voice` and `ping`. Current `stt` and `tts` requests still work.
- **Status:** Approved by the owner 2026-12-02, with the decisions below. The `voice.sock` row is updated in services.md 1.8.1.

## What the code changed

`contracts/services.md` still says the socket does `stt` (one recording of base64 PCM, answered with the text) and `tts` (text in, a stream of PCM chunks out). Audio stays in memory only (ADR 0003). That wording is the one applied with proposal [`2026-11-29-voice-tap-to-talk`](2026-11-29-voice-tap-to-talk.md) (services.md 1.6.0).

`backend/atlas/voice/link.py`, after `b42980a`, documents four operations:

| `op` | Request | Reply |
|---|---|---|
| `ping` | no fields | `{"ok": true}` |
| `stt` | `pcm` (base64) | `{"ok": true, "text": "..."}` |
| `tts` | `text`, optional `voice` | a stream of `{"ok": true, "sample_rate", "pcm"}`, then `{"ok": true, "done": true}` |
| `set_voice` | `voice` | `{"ok": true, "voice": "<applied id>"}` |

`ping`, `stt` and `tts` without `voice` were already in `link.py` on 2026-11-29 (commit `6a29316`). The approved services.md row never listed `ping`. The 2026-12-01 delta is `set_voice` and the optional `voice` field on `tts`.

`VoiceServer._handle` (`backend/atlas/voice/server.py`):

- `set_voice` requires `voice` to be a string and the TTS engine to be a `VoiceBank`. Otherwise `INVALID_MESSAGE`. `VoiceBank.set_voice` resolves the id through `resolve_voice` and answers the applied id. An unknown id is `ModelError`, answered `INVALID_MESSAGE`. Any other failure is `TTS_FAILED`.
- `tts` passes `voice` through when it is a string. `VoiceBank.synthesize` resolves that id, or the current default when the field is absent. A non-`VoiceBank` engine ignores the field and synthesizes as before.

Ids `resolve_voice` accepts (`backend/atlas/voice/models.py`, `TTS_VOICES`): `lessac`, `alan`, `jarvis-prime`, `jarvis-classic`, `jarvis-deep`, `bm_lewis`, `bm_george`, `bm_fable`. As landed on 2026-12-01, `DEFAULT_TTS_VOICE` and `--tts-voice` were `lessac` and the HUD default was `jarvis-deep`. The owner decision below makes `jarvis-deep` the default in all three. A saved HUD preference of `jarvis-prime` is still rewritten to `jarvis-deep`. The commit message calls the voices open models, not a Marvel or Bettany clone.

Failures stay the codes `link.py` already lists: `STT_FAILED`, `TTS_FAILED`, `INVALID_MESSAGE`, `BUSY`. No new code.

### How the HUD reaches it

This path is not an events.v1 message.

- Settings stores the id in the browser (`atlas.hud.settings.v1`) and calls `GET /api/tts-voice?set=<id>` (`applyTtsVoice`). `App.svelte` sends the saved id once the WebSocket is open and the device `can_approve`.
- `backend/atlas/ui_server/app.py` (`_tts_voice`) is marked "Mac-only: list / switch TTS voices for the Settings dropdown (not in events.v1)". A device without `can_approve` gets HTTP 403. No voice service: HTTP 404. An id `resolve_voice` rejects: HTTP 400. The reply is `{"ok": true, "current", "voices"}`.
- atlas-ui then calls `voice.sock` `set_voice` (`VoiceSession.set_tts_voice`) and passes the same id on later `tts` requests.

`/api/tts-voice` is the same kind of atlas-ui HTTP path as `/api/journal`: present in the dev server, absent from events.v1. Documenting those paths is the still-open proposal [`2026-11-20-ui-server-surface`](2026-11-20-ui-server-surface.md), which does not mention `/api/tts-voice`.

## Why

The commit message is the record: a `VoiceBank` that can hot-swap, Kokoro jarvis-deep / prime / classic plus Piper alan, and a HUD Settings picker. `docs/runbooks/voice-dev.md` lists the same voices and points at `atlas/voice/models.py` for the pinned files.

No ADR, PLAN section, or earlier proposal says the socket should grow a `set_voice` operation, or that the voice id belongs in `services.md`. Proposal `2026-11-29-voice-tap-to-talk` put `stt` and `tts` in the services.md row and left atlas-core's `voice.*` operations as code ("the operation list lives in `control.py`'s docstring").

## Compatibility

An old `tts` request with only `text` still matches. `set_voice` is a new `op`. An atlas-voice from before `b42980a` answers `INVALID_MESSAGE` for an unknown `op` (the final branch of `_handle` was already that). events.v1 consumers see the same `tts.audio` frames. Sample rates stay the ones the voice proposal already allowed (16000, 22050, 24000); Kokoro is 24 kHz in the runbook.

## Who is affected

| Component | What the code does | What services.md 1.8.1 says |
|---|---|---|
| atlas-voice | `set_voice`; optional `voice` on `tts`; `VoiceBank`; default id `jarvis-deep` | Row names `ping`, `stt`, `tts` (optional `voice` id) and `set_voice`. Ids stay in `models.py`. |
| atlas-ui | `/api/tts-voice` (can_approve), then `set_voice` on `voice.sock` | HTTP paths are not in services.md. Noted on the open proposal `2026-11-20-ui-server-surface`. |
| HUD | Settings dropdown; generated event types unchanged | `tts.audio` unchanged |
| nftables, egress | None (Unix socket; model files are local) | None |

## Tests

- `backend/tests/test_voice.py::test_tts_voice_alan_is_british_male_piper` — `resolve_voice("jarvis")` raises `ModelError`.
- `backend/tests/test_voice.py::test_tts_voice_jarvis_prime_is_kokoro`
- `backend/tests/test_voice.py::test_tts_voice_jarvis_deep_and_stock_kokoro`
- `backend/tests/test_voice.py::test_default_tts_voice_is_jarvis_deep` — `DEFAULT_TTS_VOICE` and both `--tts-voice` parsers default to `jarvis-deep`.
- Nothing in that file drives `set_voice` on the socket or `GET /api/tts-voice`. The file does exercise the older `voice.sock` server and client.

## Migration

None on the wire for existing `stt` and `tts` clients. services.md is 1.8.1.

## Owner decisions (2026-12-02)

The owner accepted this proposal and decided the questions that were open:

1. **`set_voice` and `ping` are in the `voice.sock` row**, in services.md **1.8.1**, the same PATCH as the `market.sock` command. The row also says `tts` may carry an optional `voice` id. An unknown id is `INVALID_MESSAGE`.
2. **The eight voice ids stay in `backend/atlas/voice/models.py`.** They are not listed in the contract.
3. **`/api/tts-voice` stays with the open proposal** [`2026-11-20-ui-server-surface`](2026-11-20-ui-server-surface.md), which now notes the path. It is not part of services.md 1.8.1 and not an events.v1 message.
4. **The default voice is `jarvis-deep` everywhere.** `DEFAULT_TTS_VOICE`, the HUD settings default, and both `--tts-voice` flags (`python -m atlas.ui_server.dev` and `python -m atlas.voice`) use it. A saved HUD preference of `jarvis-prime` is still rewritten to `jarvis-deep`.
