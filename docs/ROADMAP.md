# ATLAS — Forward Roadmap

**Status:** live forward track (2026-12-08). Historical phases stay in [PLAN.md](PLAN.md) §7. Do not reopen §0.5 decisions. Open bugs: [known-issues.md](known-issues.md). Session pointer: [HANDOFF.md](../HANDOFF.md).

**Owner walkthrough:** [runbooks/forward-ops-guide.md](runbooks/forward-ops-guide.md) — detailed R1 → R2 → R3 steps with checkboxes. Short checklists: [r1](runbooks/r1-ops-hygiene.md) · [r2](runbooks/r2-health-enable.md) · [r3](runbooks/r3-phase56-close.md).

Secrets never enter chat or the repo. Store Pi credentials with `store-credential.sh` on the console only.

## Baseline

**Live on Pi:** `atlas-audit`, `atlas-egress`, `atlas-core`, `atlas-ui`, `atlas-voice`, `atlas-panels`, `atlas-google`, `atlas-discord`, `atlas-market`, `atlas-executor`, `atlas-search`, `atlas-research` (interactive).

**In the tree, not in the 2026-12-07 active list:** `atlas-mcp` and `atlas-health`. [`deploy/provisioning/services.conf`](../deploy/provisioning/services.conf) already marks both `yes`, so the next provision enables them. Credentials and the R2e check are still the owner's step.

**On main, not yet deployed:** durable memory (2026-12-10): commands, learning, export, Settings → Memory tab, episode notes (off by default); events.v1 1.16.0, services.md 1.15.0. Ships with the R2 deploy (C1); no new unit or credential.

**Partial:** health OAuth finish + Hevy (this wave); overnight research unproven on Pi; backup / kiosk / fallback off.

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

---

## R3 — Close Phase 5 / 6

Default layouts now include `digest`. **Guide:** [forward-ops-guide.md](runbooks/forward-ops-guide.md) Part D · short [r3-phase56-close.md](runbooks/r3-phase56-close.md).

1. Overnight research: 7-night hostd/WoL trial.
2. Write path: allowlists + send/poster creds; supervised trial.
3. Typed speak-replies: fix if silence still reproduces after R2.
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

From [known-issues.md](known-issues.md):

- Deploy/egress: D4 socket-activate proxies; PC-5 drop `atlas-search` from audit writers; PC-7 unused `RuntimeDirectory`; PC-8 open TCP 80 only if needed.
- Core/integrations: DR-N6 index eviction; DR-N7 Discord `Retry-After`; PR-N8 `to_thread` for journal/trafilatura; PR-F11 step-up `action_id`.
- Audit: N6 year-scale resume marker only if Pi measure says so.
- Accept/document: PC-3, PC-4, PR-F5b.

---

## Deferred

Health/finance sub-agents; Hevy write APIs; calendar writes; VAD / wake word; full B1–B12 matrix; WebAuthn.

## Next concrete PRs / ops

1. Owner: walk [forward-ops-guide.md](runbooks/forward-ops-guide.md) from R1 (overlay + HUD + hostd)  
2. Owner: R2 provision + store creds + enable mcp/health + HUD OAuth reconnect  
3. Owner: R3 overnight 7-night + Pi write allowlists  
4. Cleanup batches as bandwidth allows  
5. Optional: security review of health egress / reauth path  
