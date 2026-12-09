# Proposal: Hevy on atlas-health + health reauth HUD

**Date:** 2026-12-08  
**Target:** `contracts/services.md` (MINOR), `contracts/events.v1.schema.json` (MINOR).  
**Affected:** `atlas-health`, `atlas-egress` allowlist, `atlas-core` tools, `atlas-ui` / HUD (security-critical: reviewer for health egress).  
**Status:** Approved by the owner via Forward Roadmap (2026-12-08).

## Why

The owner has a Hevy personal API key and Withings/Oura developer apps. Hevy is missing from services.md 1.12.0. Health OAuth `reauth.finish` needs a HUD paste path like Google.

## Locked decisions

1. **Hevy:** personal API key in systemd-cred `hevy-api-key` (header `api-key` → `https://api.hevyapp.com`). Read-only: last workout summary into `health.figures.hevy`. Tool `get_hevy` (READ, interactive only). No POST workouts, no webhooks in v1.
2. **Egress:** add `api.hevyapp.com` to the existing `atlas-health` CONNECT row (port **3138**).
3. **HUD reauth:** `health.reauth` / `health.reauth.state` mirror `google.reauth` / `google.reauth.state`, with `vendor`: `withings` | `oura`. atlas-ui → `health.sock` only, never through atlas-core. Finish needs step-up; paste redirect URL (sensitive).

## services.md changes (→ 1.13.0)

- Service row: `atlas-health` role text gains Hevy reader (API key).
- `health.sock` ops: reauth vendors stay `withings` | `oura` (Hevy is not OAuth).
- CONNECT hosts: `wbsapi.withings.net`, `api.ouraring.com`, `api.hevyapp.com`.
- Credentials: add `hevy-api-key`.
- `core.sock` / tools note: `get_hevy` beside `get_withings` / `get_oura`; figures may include `hevy`.

## events.v1 changes (→ 1.13.0)

- Client `health.reauth`: `{ step: start|finish|cancel, vendor: withings|oura, flow_id?, redirect_url?, step_up_token? }` — same device/step-up/rate rules as Google (`can_approve`, privacy, ≤ 5 starts / 10 min).
- Server `health.reauth.state`: `{ flow_id, vendor, state: consent|done|failed, consent_url?, expires_at?, code? }` to the starting device only; not in `sync.snapshot`.
- `request.result` codes reused: `REAUTH_INVALID`, `UNKNOWN_FLOW`, `EXPIRED`, `UNKNOWN_VENDOR`, `NOT_AVAILABLE`, plus existing device/step-up codes.
- README rule parallel to Google sign-in.

## Out of scope

- Health data panel in the HUD.
- Hevy OAuth / write APIs.
- ECG / continuous HR / Oura email scope.
