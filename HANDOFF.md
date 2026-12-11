# ATLAS — Session Handoff (2026-12-07, evening)

Start a new chat with: **"Read `HANDOFF.md`, `docs/ROADMAP.md`, and `docs/runbooks/forward-ops-guide.md`. Continue from the first unchecked step."**

## Read this first

**Release 10** is active (`8680dbf`). Research and **tap-to-talk voice** are live on the Pi. The read-only root **overlay is still OFF** (voice enable window); turn it back on and reboot before leaving the machine (Next Steps 1).

## Branch & Working Tree

- **`main` was `8680dbf` on 2026-12-07.** It has moved since. As of 2026-12-10, `main` is `a3bf5ad` (PR #22). After the live list below: `atlas-mcp` and `atlas-health` are in the tree and `services.conf` marks both `yes`; they are not in the 2026-12-07 active list. Durable memory merged 2026-12-10 (PRs #16–#22): remember/forget/list commands, learning from the owner's own lines, markdown export, Settings → Memory tab, and episode notes (off by default). Contracts now: services.md 1.15.0, events.v1 1.16.0, audit-record.v1 1.4.0. None of this is on the Pi yet; it ships with the R2 deploy of main (Guide C1). Recent ships that day: Release 9 (`5e2452a`, voice lock + audit status), Release 10 (`8680dbf`, HUD voice badge from atlas-ui ping).
- **Merged today (on main / on the Pi):**
  - Research on Pi (earlier window): `atlas-search`, `atlas-research`, KS-1 timed.
  - `feat/audit-status` (PR #13): `audit.sock` `status` / `heartbeat`, egress heartbeat, Pi `AuditPanelPoller`.
  - `feat/voice-pi-lock`: aarch64 `requirements-voice.lock`, MDWE kept, `ORT_DISABLE_TELEMETRY=1`.
  - Voice enable: ONNX models in `/var/lib/atlas/voice/models`, `atlas-voice yes`, provision drop-in; badge fix so HUD shows TAP TO TALK when the socket answers.
- **Cleanup when convenient:**

  | Branch | Action |
  | --- | --- |
  | `feat/audit-status`, `feat/voice-pi-lock`, `feat/egress-audit-panel` | Merged — delete local/remote. |
  | `feat/panels-on-pi` (worktree `.worktrees/panels`) | Diff vs `main`, salvage notes if any, delete branch + worktree. |
  | `feat/kiosk` | Leave until a display exists. |

- **Note for Windows `git`:** `core.autocrlf = true` locally. Never commit real LAN IPs, MACs, WireGuard keys, usernames, or secrets.

## Live System State (2026-12-07)

### Raspberry Pi (Debian Bookworm `aarch64`, **overlay OFF** — close the window)

- **Release 10** (`8680dbf`). Previous: 9 (`5e2452a`).
- **Enabled & `active`:** `atlas-audit`, `atlas-egress`, `atlas-core`, `atlas-ui`, `atlas-voice`, `atlas-panels`, `atlas-google`, `atlas-discord`, `atlas-market`, `atlas-executor`, `atlas-search`, `atlas-research` (+ `atlas-egress-research.socket`, `atlas-voice.socket`).
- **Voice:** SHA-verified models under `/var/lib/atlas/voice/models`; selftest passed; atlas-ui pings `voice.sock` for `host.status.voice` (core cannot open that socket).
- **Still off:** `atlas-fallback`, `atlas-kiosk`, `atlas-backup` (needs USB drives + `gen-backup-key.sh` + `/etc/atlas/backup.conf`).
- **sudo:** password required. Root work in tmux `clude` after `sudo -v`.

### Windows 11 Desktop (`10.77.0.2` on WireGuard `wg0` ↔ Pi `10.77.0.1`)

- **LM Studio:** `google/gemma-4-e4b` on `:1234`. If the HUD says link down, check the model is loaded.
- **Firewall: cleanup still open.** Remove `ATLAS-TEMP` if present; restore the ATLAS block rule; `hostd/scripts/desktop-firewall.ps1` check mode.
- **`atlas-hostd` / helper:** scheduled tasks on `:8770` / `:8771`.
- **Open: "HOST: UNKNOWN"** on the Pi HUD — diagnose badges / System panel vs core logs.

## Research & voice notes

- Research window earlier today: KS-1 ~241 ms; essays + citations; overlay was restored then, then taken off again for voice.
- Voice STT can return 0 chars on a quiet/mis-aimed mic; service itself is up.
- Follow-ups (not blocking): shorter write-ups than asked; broad topics thin on sources; "CORE: READY" with no model; TCP 80 closed (PC-8); Pi B1/B3 and `MemoryMax=` re-measure.

## Next Steps (Priority Order)

**Forward track:** [docs/ROADMAP.md](docs/ROADMAP.md). **Step-by-step owner guide:** [docs/runbooks/forward-ops-guide.md](docs/runbooks/forward-ops-guide.md) (R1 → R2 → R3 with checkboxes). Do not reopen PLAN §0.5. Never paste API keys into chat.

1. **R1** — Guide Part B: overlay on, HUD smoke, desktop firewall + HOST not UNKNOWN, wake spot-check.
2. **R2** — Guide Part C: ship `main` (≥ `9debb1e`), overlay-off provision, weather.json, store health creds, enable mcp/health, HUD Withings/Oura reconnect.
3. **R3** — Guide Part D: 7-night overnight trial; Pi write allowlists + email/Discord Approve+PIN.
4. **R4** — When hardware exists: backup USB, kiosk, RTC (guide Part E).

**Cleanup:** merged feature branches; known-issues batch in ROADMAP R5; optional security review of health egress/reauth.

## Useful Commands

### Windows (`C:\Users\Joey-PC\Dev\ATLAS`)

Bringing the desktop side up (WireGuard, LM Studio, hostd, firewall): [docs/runbooks/desktop-powershell.md](docs/runbooks/desktop-powershell.md).

```powershell
cd backend
.\.venv\Scripts\ruff.exe format --check .
.\.venv\Scripts\ruff.exe check .
.\.venv\Scripts\python.exe -m mypy --platform linux
cd ..\hostd
..\backend\.venv\Scripts\python.exe -m pytest -q
..\backend\.venv\Scripts\python.exe -m mypy
```

### Mac / Linux / CI

```sh
cd backend && .venv/bin/ruff check . && .venv/bin/ruff format --check . && .venv/bin/mypy && .venv/bin/pytest -q
cd ../hostd && ../backend/.venv/bin/pytest -q
```
