# ATLAS — Session Handoff (2026-12-04)

Start a new chat with: **"Read `HANDOFF.md` and let's pick up from Next Steps."**

## Branch & Working Tree

- **Active branch:** `feat/pi-stage2-services` (latest pushed commit: `067f4a5`)
- **Uncommitted working-tree edits:** Documentation updates (`README.md`, `CLAUDE.md`, `hostd/README.md`, `docs/known-issues.md`, `docs/runbooks/wireguard.md`, `docs/runbooks/core-link.md`, `docs/runbooks/provisioning.md`, `docs/runbooks/pi-verification.md`, `docs/runbooks/ui-on-pi.md`) plus this `HANDOFF.md`. Review `git diff` and commit/push when ready.
- **Note for Windows `git`:** `core.autocrlf = true` is set locally. Do not include real LAN IPs, MAC addresses, WireGuard public keys, local usernames, or secrets in any committed file (`CLAUDE.md` public-repo rule).

## Live System State (2026-12-04)

### Raspberry Pi (Debian Bookworm `aarch64`, read-only root overlay enabled)

- **Enabled & `active` (Stage 1 + Stage 2):**
  - Stage 1: `atlas-audit`, `atlas-egress`, `atlas-core`, `atlas-ui` (HTTPS/WSS HUD on `:443`)
  - Stage 2: `atlas-panels`, `atlas-google` (`serve` + `google.sock`), `atlas-discord` (`serve`), `atlas-market` (`market.sock`, `requirements-market.lock`), `atlas-executor` (`executor.sock`)
  - Verification: all 9 services report `active`; `base-os.sh apply` applied R2 (`dev.tty.legacy_tiocsti = 0`); `pi-verify.sh` printed `all checks passed` after rebooting back into the read-only overlay.
- **Disabled / Pending Future Phases:**
  - `atlas-voice` (socket unit updated with `systemd_socket()`, service remains `no` in `deploy/provisioning/services.conf`)
  - `atlas-research`, `atlas-search` (`ResearchEgressServer` / `egress-research.sock` + `RemoteResearchGateway` implemented; core dispatch awaiting proposal review)
  - `atlas-fallback` (local `<1B` GGUF model on Pi)
  - `atlas-kiosk` (Chromium display kiosk on Pi HDMI)
  - `atlas-backup` (unit/timer installed; awaits two USB drives + console `gen-backup-key.sh` + `/etc/atlas/backup.conf`)

### Windows 11 Desktop (`10.77.0.2` on WireGuard `wg0` ↔ Pi `10.77.0.1`)

- **LM Studio:** Headless server on `127.0.0.1:1234` serving `google/gemma-4-e4b`.
- **`atlas-hostd` (`ATLAS-hostd` scheduled task):** Launched via `hostd/scripts/desktop-hostd.ps1`, listening on `10.77.0.2:8770`. Verified `403 FORBIDDEN_SOURCE` from localhost and `200 OK` from Pi `atlas-core` over `wg0`.
- **`atlas-hostd-helper` (`ATLAS-hostd-helper` scheduled task):** Launched via `hostd/scripts/run_task.py` at logon, posting idle/fullscreen status (`204`) to `127.0.0.1:8771`.

## Next Steps (Priority Order)

1. **Commit & merge `feat/pi-stage2-services`:**
   - Review `git status` / `git diff`, commit and push doc updates + `HANDOFF.md`, open a PR into `main`, and merge once GitHub Actions CI passes.
2. **Live Stage 2 HUD smoke test (Pi + Desktop):**
   - Open the HUD (`https://<pi-lan-address>/`), unlock with the step-up PIN, verify a chat turn hits Desktop `google/gemma-4-e4b`, and confirm Weather, Email, Calendar, Discord, Markets, and Portfolio panels populate.
   - *(Optional, maintenance window with overlay off)*: Install `/etc/atlas/allowlists.json` on the Pi if `atlas-core` should propose outbound `email.send` and `discord.post` actions to `atlas-executor`.
3. **Complete Windows `hostd` / B6 Sleep & WoL checks (`hostd/README.md`):**
   - Verify remaining unchecked items in `hostd/README.md`: `fullscreen_app` detection with a fullscreen app, `PUT /v1/leases`, `POST /v1/sleep`, Wake-on-LAN (`hostd/scripts/wol.py` + `mac` in `/etc/atlas/core-link.conf` on Pi), `last_resume_at` / `last_wake_source` recovery, FI-9 behavior at the Windows sign-in screen, and the 30-trial cold-start latency matrix (B6).
4. **Phase 3 — `atlas-voice` on Pi:**
   - Build an `aarch64` lock for `onnxruntime` / voice packages in the Lima ARM64 VM and reconcile `requirements-voice.lock` in `deploy/deploy.sh` (`mac_only_locks`) and `backend/tests/test_core_deps.py`.
   - Measure whether `onnxruntime` requires dropping `MemoryDenyWriteExecute` in the VM (`docs/runbooks/pi-verification.md`).
   - Provision SHA-256-verified ONNX models into `/var/lib/atlas/voice/models` and enable `atlas-voice yes` in `deploy/provisioning/services.conf`.
5. **Phase 5 — `atlas-research` + `atlas-search` on Pi:**
   - Review and decide on [`contracts/proposals/2026-12-04-research-task-dispatch.md`](contracts/proposals/2026-12-04-research-task-dispatch.md).
   - Wire `atlas-core` ↔ `atlas-research` task dispatch, add `aarch64` `trafilatura` lock, configure SearXNG (`deploy/searxng/`), and enable `atlas-egress-research.socket`.
6. **Hardware-attached Pi items (when monitor/keyboard & USB drives are connected):**
   - Rotate HUD step-up PIN at the local console if desired (`sudo ~/atlas-deploy/provisioning/gen-ui-pin.sh --change`).
   - Configure `atlas-kiosk` (HDMI display) and `atlas-backup` (two USB drives + `gen-backup-key.sh` + `/etc/atlas/backup.conf` per [`docs/runbooks/backup.md`](docs/runbooks/backup.md)).
   - Configure `atlas-fallback` (`<1B` GGUF model for desktop-offline resilience).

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
cd backend && pytest -q
cd ../hostd && pytest -q
```
