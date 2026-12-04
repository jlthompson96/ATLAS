# Proposal: Research task dispatch between `atlas-core` and `atlas-research`

**Date:** 2026-12-04
**Targets:** `contracts/services.md` (§2)
**Status:** Approved 2026-12-04 (applied in `contracts/services.md` 1.9.0 using `core.sock`, extending `PEER_OPS["atlas-research"]`)

## Motivation

`contracts/services.md` §2 defines:
- `/run/atlas/egress-research.sock` (`atlas-egress` → `atlas-research` only)
- `/run/atlas/core.sock` (`atlas-core` server; `atlas-research` currently permitted `ping` only)

On the Mac dev server (`atlas.ui_server.dev`), `atlas-core` runs `ResearchQueue` in-process against `LocalResearchGateway`. On the Pi, `atlas-core` cannot connect to `/run/atlas/egress-research.sock` (`SocketGroup=atlas-research`), and `atlas-research` runs with `PrivateNetwork=yes` (no access to LM Studio over `10.77.0.2`).

## Proposed Interface

1. Add `research.sock` (`/run/atlas/research.sock`, `SocketUser=atlas-research`, `SocketGroup=atlas-core`, `SocketMode=0660`) **or** extend `PEER_OPS["atlas-research"]` on `core.sock` with:
   - `research.subscribe` / `research.progress` (emit `task.progress` updates from `atlas-research` to `atlas-core` / HUD)
   - `research.summary_request` (or `atlas-research` returns verified `citations.Source` excerpts to `atlas-core` so `atlas-core` runs the untrusted `tools=None` summary call over WireGuard to LM Studio without giving `atlas-research` WireGuard access).
2. Add `atlas-research` `schedule_store` sync for approved `research.schedule` actions (`atlas-core` sends approved schedule payloads to `atlas-research` after human approval + PIN).

## Security Properties Preserved

- `atlas-research` keeps `PrivateNetwork=yes` and talks only to `egress-research.sock` and `core.sock`.
- `atlas-core` continues to hold no direct internet access and runs only the `tools=None` summarization call on verified quotes.
