# Proposal: Integration index eviction (DR-N6)

**Date:** 2026-12-08  
**Target:** `contracts/services.md` (MINOR).  
**Affected:** atlas-core, atlas-discord, atlas-google.  
**Status:** Draft for Forward Roadmap R5 (known-issues DR-N6). Not applied in this wave.

## Why

Items stay in atlas-core's index after a Discord channel leaves the allowlist, a message is deleted, or `revoke` runs, until eviction or restart. Same gap for Gmail.

## Change (when applied)

- A `core.sock` op for integrations to retain/remove their own items (scoped by `PEER_ITEM_KINDS`).
- services.md note for the op and peers.
- Until then: restart after narrowing the allowlist (runbook).
