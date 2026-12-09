# Proposal: Bind step-up tokens to action_id (PR-F11)

**Date:** 2026-12-08  
**Target:** `contracts/events.v1.schema.json` (MINOR).  
**Affected:** atlas-ui, atlas-core step-up registry, HUD.  
**Status:** Draft for Forward Roadmap R5 (known-issues PR-F11). Not applied in this wave.

## Why

A step-up token is single-use, device-bound, 60 s, and payload-hash checked, but `stepup.verify` has no `action_id`. Binding would stop a stolen token from approving a different pending action within the window.

## Change (when applied)

- Optional `action_id` on `StepupVerify` / grant metadata.
- Registry already supports binding; wire verify + `action.decide` / `google.reauth` / `health.reauth` as needed.
- Bump events.v1 MINOR.

## Out of scope

WebAuthn.
