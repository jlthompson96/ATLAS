# ATLAS — Forward Roadmap

**Status:** live forward track (2026-12-08; status updated 2026-12-30). Historical phases stay in [PLAN.md](PLAN.md) §7. Do not reopen §0.5 decisions. Open bugs: [known-issues.md](known-issues.md). Session pointer: [HANDOFF.md](../HANDOFF.md).

**Owner walkthrough:** [runbooks/forward-ops-guide.md](runbooks/forward-ops-guide.md) — detailed R1 → R2 → R3 steps with checkboxes. Short checklists: [r1](runbooks/r1-ops-hygiene.md) · [r2](runbooks/r2-health-enable.md) · [r3](runbooks/r3-phase56-close.md).

Secrets never enter chat or the repo. Store Pi credentials with `store-credential.sh` on the console only.

## Baseline

**Live on Pi (release 41, 2026-12-31, overlay on):** `atlas-audit`, `atlas-egress`, `atlas-core`, `atlas-ui`, `atlas-voice`, `atlas-panels`, `atlas-google`, `atlas-discord`, `atlas-market`, `atlas-executor`, `atlas-search`, `atlas-research` (interactive), `atlas-mcp`, `atlas-health`. Durable memory and the Memory tab (since release 17). Contracts: events.v1 1.25.1, services.md 1.25.0.

**Hermes-style memory:** Phases 1–5 are deployed (release 29), not yet tried on the Pi. Phase 1 history (#28), Phase 2 skills (#29), Phase 3 learning review (#30), Phase 4 jobs (#31), Phase 5.1 skill curation and 5.2 learning timeline (#32), Phase 5.3 private Discord channel (#33, #34; needs `discord-owner.json` on the Pi; the `/etc/atlas` copy is missing).

**System health:** deployed (release 29; the page loads since the release 30 fix, not yet confirmed on the Pi). Settings → Health and Discord break/recover alerts (proposal `2026-12-30-system-health`, events.v1 1.24.0). Checks never wake the desktop. Runbook: [system-health.md](runbooks/system-health.md).

**Conversation mode:** deployed (release 40), first turns answered on the Pi. Speech starts sooner since release 41 (measured on the Pi: 4.4 s instead of 15.4 s for 263 characters). Next: benchmark Qwen 3.5 9B on the desktop (B5) before any model change.

**Stock news jobs:** deployed (release 37), not yet run on the Pi. Proposal `2026-12-31-stock-news-jobs`, events.v1 1.25.0.

**On main, waiting for a provisioning window:** `atlas-market.service` `RuntimeDirectoryPreserve=restart` (the quote cache survives restarts). Releases do not install unit files.

**Partial:** Withings/Oura reconnect waits for an `https://` callback endpoint (Hevy live); overnight research unproven on Pi; backup / kiosk / fallback off.

## Locked choices

- One planner + tools + quarantine. No health or finance sub-agents.
- **Hevy:** personal API key → cred `hevy-api-key`; egress `api.hevyapp.com` on CONNECT **3138**; tool `get_hevy`; figures under `health.figures.hevy` (last-workout summary; read-only).
- **Withings / Oura:** OAuth client + HUD consent for refresh tokens. Daily summaries only (no ECG / continuous HR / Oura email).
- **Weather / search:** `atlas-mcp`; search only enqueues research.
- **Health HUD panel:** not in v1 (chat tools + figures only). Reauth uses HUD paste like Google.

```mermaid
flowchart LR
  R0[R0 Docs] --> R1[R1 Ops]
  R1 --> R2[R2 MCP Health]
  R2 --> R3[R3 Phase 5 6]
  R3 --> R4[R4 Hardware]
  R2 -.-> R5[R5 Cleanup]
```

---

## R0 — Document

- This file.
- HANDOFF “Next” points here.

**Done when:** `docs/ROADMAP.md` exists and HANDOFF links it.

---

## R1 — Ops hygiene (owner / Pi + desktop)

Little new code. **Guide:** [forward-ops-guide.md](runbooks/forward-ops-guide.md) Part B · short [r1-ops-hygiene.md](runbooks/r1-ops-hygiene.md).

**Done when:** overlay on, HUD voice+research smoke green, host status not UNKNOWN.

**Status (2026-12-14):** overlay on (B1, 2026-12-11); desktop firewall and HOST fixed (B3, 2026-12-11). Open: B2 HUD smoke, B4 wake spot-check.

---

## R2 — MCP + health

Code for R2a–R2d is in this wave. **Guide:** [forward-ops-guide.md](runbooks/forward-ops-guide.md) Part C · short [r2-health-enable.md](runbooks/r2-health-enable.md). Never paste keys into a session.

### R2a — Contracts (Hevy + health reauth)

Proposal `2026-12-08-hevy-and-health-reauth`; services.md **1.13.0+** / events.v1 **1.13.0**.

### R2b — Provision

`provision-pi.sh` for users/units/nftables **3137/3138**; `/etc/atlas/weather.json`.

### R2c — Hevy

`get_hevy` + `health.figures.hevy`; cred `hevy-api-key`; egress `api.hevyapp.com`.

### R2d — Withings / Oura

Consent URLs; `reauth.finish`; StateDirectory refresh tokens; HUD Settings → Reconnect Withings/Oura.

### R2e — Enable and ship

`services.conf`: both `yes`. Follow forward-ops guide Part C / [r2-health-enable.md](runbooks/r2-health-enable.md).

**Done when:** both units active; three health tools + weather/search work; no secrets in logs.

**Status (2026-12-14):** R2a–R2c and R2e done: both units active since 2026-12-11, Hevy live, weather confirmed (in the HUD's unit, events.v1 1.17.0). Open: R2d reconnect for Withings and Oura, which waits for the owner's `https://` callback endpoint and an overlay-off window (HANDOFF item 1).

---

## R3 — Close Phase 5 / 6

Default layouts now include `digest`. **Guide:** [forward-ops-guide.md](runbooks/forward-ops-guide.md) Part D · short [r3-phase56-close.md](runbooks/r3-phase56-close.md).

1. Overnight research: 7-night hostd/WoL trial.
2. Write path: allowlists + send/poster creds; supervised trial.
3. Typed speak-replies: works (owner, 2026-12-11, release 26: spoken, with the orb animating).
4. Portfolio digest: keep opt-in as today.

**Done when:** 7 clean overnight nights; writes with Approve+PIN on Pi; digest shows overnight notes.

---

## R4 — Hardware-gated

| Item | Trigger |
|---|---|
| [atlas-backup](runbooks/backup.md) | Two USB drives + `gen-backup-key.sh` |
| Chromium kiosk (`deploy/kiosk/`) | Attached display |
| RTC battery (P2) | Hardware fit |
| Room mic / wake word | Later (ADR 0003) |
| `atlas-fallback` | Only if grammar fallback needed in production |

---

## R5 — Cleanup (interleave; never blocks R2)

From [known-issues.md](known-issues.md). Done since 2026-12-08: PC-5, PC-7, DR-N7, PR-N8 (closed in known-issues).

- Deploy/egress: D4 socket-activate the proxy listeners (security-critical: review); PC-8 open TCP 80 only if needed.
- Core/integrations: DR-N6 index eviction (proposal on branch `proposal/index-retain`, now services.md 1.19.0; an alternative to the 2026-12-08 index-eviction draft, pick one); DR-N10 allowlist check in core if the allowlist moves there; PR-F11 step-up `action_id` (draft proposal 2026-12-08-stepup-action-id).
- Audit: N6 year-scale resume marker only if Pi measure says so.
- Accept/document: PC-3, PC-4, PR-F5b.
- Done 2026-12-14: background loops survive their own errors and a service whose loop ends exits for a restart (market, Google, Discord, panels, health); `PORTFOLIO_LOCKED` alert before the close (services.md 1.16.0); market quote cache kept across restarts (unit change, waits for provisioning).

---

## Deferred

Health/finance sub-agents; Hevy write APIs; calendar writes; VAD / wake word; full B1–B12 matrix; WebAuthn.

## Next concrete PRs / ops

1. Owner: `https://` callback endpoint, then one overlay-off window: re-store the Withings/Oura clients, `provision-pi.sh` (also installs the market unit), Reconnect both in the HUD (HANDOFF item 1)
2. Owner: R1 B2 HUD smoke and B4 wake spot-check
3. Owner: R3 overnight 7-night trial + Pi write allowlists
4. Owner decisions: `proposal/index-retain`, step-up `action_id` draft
5. Cleanup batches as bandwidth allows (D4 with a review); optional security review of health egress / reauth
