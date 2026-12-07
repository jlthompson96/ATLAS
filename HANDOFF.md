# ATLAS — Session Handoff (2026-12-07, evening)

Start a new chat with: **"Read `HANDOFF.md` and let's pick up from Next Steps."**

## Read this first

The Pi research window is **closed**: KS-1 passed, research is live, and the read-only root overlay is **on** again. **Release 9** is active (`5e2452a`). `atlas-voice` is still `no` until ONNX models are provisioned.

## Branch & Working Tree

- **`main` is at `5e2452a`, pushed.** Ship checks for release 9: backend 2605 passed / 23 skipped; HUD 288 passed.
- **Merged and pushed on 2026-12-07 (later):**
  - `feat/audit-status` (PR #13 → `e3dffc0`, impl `a350be6`): atlas-audit `status` / `heartbeat`, atlas-egress 30s heartbeat, atlas-core `AuditPanelPoller` on the Pi (services.md 1.11.0).
  - `feat/voice-pi-lock` (`5e2452a`): Pi `requirements-voice.lock` (aarch64), Mac lock renamed `requirements-voice-mac.lock`, `MemoryDenyWriteExecute=yes` kept, `ORT_DISABLE_TELEMETRY=1`.
- **Merged earlier today (still on main):** research-egress / prerouter / link-recovery, voice-socket-off / voice-reset-failed, research-trail (events.v1 1.12.0), egress-audit-panel (Mac path), audit-status **contract** (services.md 1.11.0).
- **Unmerged / cleanup:**

  | Branch | State | Action |
  | --- | --- | --- |
  | `feat/audit-status` | Merged via PR #13 | Delete local/remote when convenient. |
  | `feat/voice-pi-lock` | Merged into `main` | Delete local when convenient. |
  | `feat/egress-audit-panel` | Already merged | Delete the branch. |
  | `feat/panels-on-pi` (worktree `.worktrees/panels`) | Far behind `main`. Possible salvage: weather entrypoint notes / `panels-on-pi.md`. atlas-panels already runs on the Pi. | Diff vs `main`, salvage, delete branch + worktree. |
  | `feat/kiosk` (`de40c9b`, WIP) | Paused until the Pi has a display. | Leave it. |

- **Note for Windows `git`:** `core.autocrlf = true` is set locally. Do not include real LAN IPs, MAC addresses, WireGuard public keys, local usernames, or secrets in any committed file (`CLAUDE.md` public-repo rule).

## Live System State (2026-12-07)

### Raspberry Pi (Debian Bookworm `aarch64`, **overlay ON**)

- **Release 9 is active** (`5e2452a`, shipped 2026-12-07 ~14:48 local via `ship-to-pi.sh`). Release 8 is previous. Includes research trail, audit status/heartbeat, and the aarch64 voice lock / voice wheels in the release.
- **Enabled & `active`:** `atlas-audit`, `atlas-egress`, `atlas-core`, `atlas-ui`, `atlas-panels`, `atlas-google`, `atlas-discord`, `atlas-market`, `atlas-executor`, `atlas-search`, `atlas-research` (+ `atlas-egress-research.socket`).
- **No failed `atlas-*` units** after the release-9 verify.
- **Disabled / pending:**
  - `atlas-voice`: still `no` in `services.conf`. Lock and unit are on the release; **ONNX models are not provisioned** and the atlas-ui voice drop-in is not installed until `atlas-voice yes` + `provision-pi.sh`.
  - `atlas-fallback`, `atlas-kiosk`
  - `atlas-backup`: unit/timer installed; needs two USB drives, `gen-backup-key.sh`, `/etc/atlas/backup.conf`.
- **sudo:** password required. Agent root commands go in tmux session `clude` after the owner runs `sudo -v` there.

### Windows 11 Desktop (`10.77.0.2` on WireGuard `wg0` ↔ Pi `10.77.0.1`)

- **LM Studio:** `google/gemma-4-e4b` on port 1234. If the HUD says the link is down, first check that the model is loaded.
- **Firewall: cleanup still open.** Remove `ATLAS-TEMP: LM Studio from the Mac` if present; turn the ATLAS block rule back on; run `hostd/scripts/desktop-firewall.ps1` in check mode.
- **`atlas-hostd` / `atlas-hostd-helper`:** scheduled tasks on `:8770` / `:8771`.
- **Open: "HOST: UNKNOWN" on the Pi HUD.** atlas-core logs show the desktop up and GPU readings; unclear if the HUD is missing `host.status` or only the badge. Check other badges (`LINK:`, `CORE:`) and the System panel. Desktop:

  ```powershell
  Get-ScheduledTask -TaskName 'ATLAS-hostd','ATLAS-hostd-helper' | Select-Object TaskName, State
  netstat -ano | findstr :8770
  ```

- **Mac testing:** after firewall cleanup the desktop blocks the Mac; use the Mac's own LM Studio (`--base-url http://127.0.0.1:1234`).

## Research on the Pi

**Done in today's window (closed):**

- Provision / deploy / `pi-verify.sh` passed; overlay back on.
- **KS-1:** kill while fetching stopped in ~241 ms (audit).
- Essay + citation path worked; link recovery recovered from `WAKE_FAILED` to idle.

**Open follow-ups (not blocking):** write-ups shorter than asked; broad topics can yield no sources; "CORE: READY" with no model loaded; keep TCP 80 closed (PC-8). See `docs/known-issues.md` PC-3–PC-8.

## Voice on the Pi

**Merged and on Release 9; service still off:**

- `requirements-voice.lock` is the Pi aarch64 lock; Mac uses `requirements-voice-mac.lock` (`mac_only_locks`).
- `MemoryDenyWriteExecute=yes` kept (ARM64 VM selftest peak ~620 MB / 1300M).
- `ORT_DISABLE_TELEMETRY=1` in `atlas/voice/__init__.py` and the unit.
- `ProcSubset=pid` still hides `/proc/cpuinfo` from onnxruntime; revisit from Pi B1/B3 if needed.
- **Still needed to turn voice on:** SHA-256-verified models in `/var/lib/atlas/voice/models`, `atlas-voice yes` in `services.conf`, then `provision-pi.sh` (atlas-ui voice drop-in + socket).
- Lima `atlas` VM may still be running from the lock work — `limactl stop atlas` if so.

## Next Steps (Priority Order)

1. **HUD smoke on Release 9.** From a paired HUD: open a research task's trail; confirm the Egress / audit panel shows chain/proxy (not “Waiting for audit status”).
2. **Enable `atlas-voice` on the Pi** (needs `sudo -v` in `clude`; models land under `/var/lib/atlas`):
   1. Fetch/verify ONNX models into `/var/lib/atlas/voice/models` (SHA-256 per `backend/atlas/voice/models.py` / `python -m atlas.voice fetch`).
   2. Set `atlas-voice yes` in `services.conf`.
   3. Re-run `provision-pi.sh` so atlas-ui gets the voice drop-in.
   4. Confirm `atlas-voice` / socket active and tap-to-talk from the HUD.
3. **Desktop firewall cleanup** + diagnose/fix **HOST: UNKNOWN**.
4. **Windows `hostd` / B6** (`hostd/README.md`): fullscreen, leases, sleep, WoL (`mac` in `/etc/atlas/core-link.conf`), `last_resume_at` / `last_wake_source`, FI-9 at sign-in, 30-trial cold-start matrix.
5. **Optional, overlay-off window:** `/etc/atlas/allowlists.json` if atlas-core should propose `email.send` / `discord.post`.
6. **When hardware is attached:** PIN rotate (`gen-ui-pin.sh --change`), `feat/kiosk`, `atlas-backup`, `atlas-fallback`.

**Cleanup any time:** delete `feat/egress-audit-panel`, `feat/audit-status`, `feat/voice-pi-lock`; salvage/delete `feat/panels-on-pi` + worktree; `limactl stop atlas` if still up.

## Useful Commands

### Windows (`C:\Users\Joey-PC\Dev\ATLAS`)

Backend `pytest` cannot collect on Windows because `atlas.audit` imports POSIX-only `fcntl`/`pwd`. Run `ruff` + Linux-targeted `mypy` for `backend/`, and full `pytest` for `hostd/`:

```powershell
# backend lint + Linux type-check
cd backend
.\.venv\Scripts\ruff.exe format --check .
.\.venv\Scripts\ruff.exe check .
.\.venv\Scripts\python.exe -m mypy --platform linux

# hostd tests + type-check (from hostd\)
cd ..\hostd
..\backend\.venv\Scripts\python.exe -m pytest -q
..\backend\.venv\Scripts\python.exe -m mypy
..\backend\.venv\Scripts\ruff.exe format --check .
```

### Mac / Linux / CI

```sh
cd backend && .venv/bin/ruff check . && .venv/bin/ruff format --check . && .venv/bin/mypy && .venv/bin/pytest -q
cd ../hostd && ../backend/.venv/bin/pytest -q
```
