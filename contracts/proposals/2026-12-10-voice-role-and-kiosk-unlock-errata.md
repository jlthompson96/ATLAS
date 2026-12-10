# Proposal: errata for the atlas-voice role and kiosk portfolio unlock

- **Date:** 2026-12-10
- **Contracts:** `contracts/services.md` (now 1.14.0), `contracts/events.v1.schema.json` (now 1.14.0), the portfolio note in `contracts/README.md`
- **Bumps:** services.md PATCH to **1.14.1**; events.v1 PATCH to **1.14.1**. Wording only. No field, enum, listener or code change.
- **Status:** Applied for review. No behavior change.

## Why

Two contract sentences still describe an older design. The code does not.

1. services.md §1 says `atlas-voice` is "Wake word, VAD, STT, TTS, AEC routing". [ADR 0003](../../docs/adr/0003-voice-from-client-device.md) replaced that path with tap-to-talk. `backend/atlas/voice/server.py` answers `ping`, `stt` (Moonshine), `tts` and `set_voice` (Piper or Kokoro). The recording ends when Talk or Space is released. There is no wake-word detector, no VAD and no AEC in the service. Echo cancellation is the browser's (`echoCancellation: true`). The `voice.sock` row in §2 already matches this; the role cell did not.

2. events.v1 says `can_unlock_portfolio` is "False for the kiosk unless allowed in settings (§4.5)" and that `portfolio.unlock` is "refused from the kiosk unless allowed". `Device.can_unlock_portfolio` in `backend/atlas/ui_server/devices.py` is `role == "remote"`, with no settings flag. `Session._on_portfolio_unlock` (and import and alert-rule changes, which use the same flag) answers `FORBIDDEN_DEVICE` ("This device can't unlock the portfolio"). The mock server does the same.

## Change

- services.md role cell for `atlas-voice`, and the header to 1.14.1.
- `Device.can_unlock_portfolio` and `PortfolioUnlock` descriptions, and `x-atlas-schema-revision` to 1.14.1. Regenerated `frontend/hud/src/lib/generated/events.ts` (descriptions and `SCHEMA_REVISION` only).
- `contracts/README.md`: a portfolio-unlock rule that states the kiosk is always `FORBIDDEN_DEVICE`.
- Living docs that repeated the old sentences: `docs/PLAN.md` §1.2 diagram label, §3.1 budget note, §4.5 `portfolio.unlock` row, Phase 3 `atlas-voice` deliverable; `CLAUDE.md` current-revision line.
- Historical proposals that still say "unless allowed" get a one-line errata note. Their approved text stays as the record of what was proposed.

## Out of scope

Removing the `wake_word` enum (`active` / `suppressed` / `off`). The server sends `off` on this path; the other values stay for a later room microphone. `can_approve` stays "false for the kiosk by default": core's `DeviceDirectory.add` still accepts an explicit override, and this errata does not change that.
