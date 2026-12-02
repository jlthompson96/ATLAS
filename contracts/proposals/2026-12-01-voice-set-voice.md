# Proposal: `voice.sock` can switch the TTS voice (`set_voice`, optional `voice` on `tts`)

- **Date:** 2026-12-01 (the code). This file was written on 2026-12-02. No proposal was on file, and `services.md` was not edited.
- **Author:** not recorded. The change is commit `b42980a706b373c74f7aaf83e8110345c7496bc2` (`voice: Kokoro jarvis-deep/prime/classic + Piper alan, Settings TTS picker`).
- **Contract:** `contracts/services.md`, the `atlas-voice` socket row in §2 (revision **1.8.0**, unchanged by this commit). events.v1 was not changed. The HUD still receives speech as `tts.audio`.
- **Bump:** not applied. If the owner wants the row updated, the versioning rules make this a PATCH or a MINOR: one new operation and one optional field on an existing operation, and current `stt` / `tts` requests still work. The number cannot be chosen until open question 1 in [`2026-12-01-markets-refresh`](2026-12-01-markets-refresh.md) is settled, because that change's changelog already claims a services.md revision (1.7.3) that was never written into the header (still 1.8.0).
- **Status:** Code only. Filed for the owner to accept or leave out of the contract. This proposal does not edit `services.md`.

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

Ids `resolve_voice` accepts (`backend/atlas/voice/models.py`, `TTS_VOICES`): `lessac`, `alan`, `jarvis-prime`, `jarvis-classic`, `jarvis-deep`, `bm_lewis`, `bm_george`, `bm_fable`. `DEFAULT_TTS_VOICE` and the dev server's `--tts-voice` default are `lessac`. The HUD settings default is `jarvis-deep` (`frontend/hud/src/lib/state/settings.svelte.ts`); a saved `jarvis-prime` is rewritten to `jarvis-deep`. The commit message calls jarvis-deep the preferred British-butler voice and says the voices are open models, not a Marvel or Bettany clone.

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

## Who would be affected if the row is updated

| Component | What already changed in code | What the contract says today |
|---|---|---|
| atlas-voice | `set_voice`; optional `voice` on `tts`; `VoiceBank` | Row names `stt` and `tts` only |
| atlas-ui | `/api/tts-voice` (can_approve), then `set_voice` on `voice.sock` | HTTP paths are not in services.md. The open ui-server proposal does not list this path |
| HUD | Settings dropdown; generated event types unchanged | `tts.audio` unchanged |
| nftables, egress | None (Unix socket; model files are local) | None |

## Tests

- `backend/tests/test_voice.py::test_tts_voice_alan_is_british_male_piper` — `resolve_voice("jarvis")` raises `ModelError`.
- `backend/tests/test_voice.py::test_tts_voice_jarvis_prime_is_kokoro`
- `backend/tests/test_voice.py::test_tts_voice_jarvis_deep_and_stock_kokoro`
- Nothing in that file drives `set_voice` on the socket or `GET /api/tts-voice`. The file does exercise the older `voice.sock` server and client.

## Migration

None on the wire for existing `stt` and `tts` clients. There is no revision to migrate to until the owner applies one.

## Open questions for the owner

1. **Does this belong in `services.md`?** The approved voice row is a summary: it has never listed `ping`, which the code has sent since 2026-11-29. `set_voice` can stay in `link.py`, the way atlas-core's `voice.*` operations stayed out of the contract, or the row can name `set_voice` and the optional `voice` field. Which one do you want?
2. **Revision number,** if you do want the row updated. PATCH matches 1.7.1 / 1.7.2 (the `market.sock` row gained operations and stayed a patch). MINOR matches a new capability on a listener. The next free number also depends on the services.md header question in `2026-12-01-markets-refresh` (header 1.8.0, changelog 1.7.3).
3. **Is the id list part of the contract?** The code's list is the eight ids above. `services.md` does not name models today. Putting the ids in the contract means every new voice is a contract bump. Leaving them in `models.py` means the contract only says that an unknown id is `INVALID_MESSAGE`.
4. **`/api/tts-voice`.** It is Mac-only HTTP, gated on `can_approve`, and not an events.v1 message. Should it be added to the open proposal `2026-11-20-ui-server-surface`, recorded here, or left undocumented the way the code comment already marks it ("not in events.v1")?
5. **Two defaults.** `DEFAULT_TTS_VOICE` and `--tts-voice` default to `lessac`. The HUD settings default is `jarvis-deep`, and a saved `jarvis-prime` is replaced with `jarvis-deep`. The commit message calls jarvis-deep preferred. Nothing records which default the contract should state, if either.
