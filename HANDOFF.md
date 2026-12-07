# ATLAS — Session Handoff (2026-12-07, afternoon)

Start a new chat with: **"Read `HANDOFF.md` and let's pick up from Next Steps."**

## Read this first: the Pi research window is still open

The Pi's read-only root overlay is **off**. Research is live on the Pi, but the window isn't closed. Close it (Next Steps 1) before starting anything else that touches the Pi.

## Branch & Working Tree

- **`main` is at `ecc1b83`, pushed, and the working tree is clean.** The four backend checks last passed on these changes with 2,593 tests.
- **Merged and pushed on 2026-12-07:**
  - `fix/research-egress`, `feat/research-prerouter`, `feat/link-recovery` (`860686b`)
  - `fix/voice-socket-off` (`c37b106`) and `fix/voice-reset-failed` (`23b863f`): `atlas-ui` no longer pulls in the voice socket; provisioning adds it only when `atlas-voice yes`.
  - `feat/research-trail` (`7f787ee`): events.v1 1.12.0 and services.md 1.10.0. On a remote device, a research task's trail opens from the Research panel.
  - `feat/egress-audit-panel` (`946f9a1`): atlas-core publishes the Egress / audit panel. **Mac dev server only.**
  - Audit-status proposal approved and applied (`725dcf7`, `ecc1b83`): **services.md 1.11.0** adds `status` (atlas-core only) and `heartbeat` (atlas-egress only) to `audit.sock`. Defaults kept until measured on the Pi: hourly `verify_dir` (`--verify-every 3600`), and `heartbeat` carries no payload. **Contract only: no code yet.**
- **Unmerged branches:**

  | Branch | State | Action |
  | --- | --- | --- |
  | `feat/voice-pi-lock` (`862c917`, 4 commits) | Done and tested in the ARM64 VM, passes the suite. See [Voice](#voice-on-the-pi). | Merge **after** the window closes (Next Steps 3). |
  | `feat/egress-audit-panel` | Already merged | Delete the branch. |
  | `feat/panels-on-pi` (worktree `.worktrees/panels`) | 70 commits behind `main`. It has about 418 lines `main` lacks: an atlas-panels weather entrypoint, `docs/runbooks/panels-on-pi.md` and pi-verification notes. atlas-panels already runs on the Pi. | Diff it against `main`. Salvage anything missing, then delete the branch and worktree. |
  | `feat/kiosk` (`de40c9b`, WIP) | Paused until the Pi has a display (2 known test failures). | Leave it. |

- **Note for Windows `git`:** `core.autocrlf = true` is set locally. Do not include real LAN IPs, MAC addresses, WireGuard public keys, local usernames, or secrets in any committed file (`CLAUDE.md` public-repo rule).

## Live System State (2026-12-07)

### Raspberry Pi (Debian Bookworm `aarch64`, **overlay currently OFF**)

- **Release 8 is active,** deployed during today's window. It predates the research-trail merge (`7f787ee`), the Egress / audit panel and the services.md 1.11.0 contract, so none of that is on the Pi yet. The next deploy brings it.
- **Enabled & `active`:**
  - Stage 1: `atlas-audit`, `atlas-egress`, `atlas-core`, `atlas-ui` (HTTPS/WSS HUD on `:443`)
  - Stage 2: `atlas-panels`, `atlas-google`, `atlas-discord`, `atlas-market`, `atlas-executor`
  - **New today:** `atlas-search` (SearXNG venv, ADR 0005), `atlas-research`, `atlas-egress-research.socket`. Both services have run since 09:19 with no restarts.
- **`pi-verify.sh` passed** after provisioning and after the voice-socket fix. No failed units.
- **Disabled / pending:**
  - `atlas-voice`: `no` in `services.conf`, and `atlas-ui` no longer starts the voice socket.
  - `atlas-fallback`, `atlas-kiosk`
  - `atlas-backup`: the unit and timer are installed; it still needs two USB drives, `gen-backup-key.sh` and `/etc/atlas/backup.conf`.
- **sudo:** `sudo` asks for the owner's password. Agent sessions run root commands inside the owner's tmux session `clude` (`tmux attach -t clude`), after the owner runs `sudo -v` in it.

### Windows 11 Desktop (`10.77.0.2` on WireGuard `wg0` ↔ Pi `10.77.0.1`)

- **LM Studio:** serves `google/gemma-4-e4b` on port 1234 and is reachable from the Pi. **If the HUD says the link is down, first check that the model is loaded.**
- **Firewall: cleanup still open.** The `ATLAS-TEMP: LM Studio from the Mac` rule is probably still there, and the ATLAS block rule may still be off. Until that's fixed, LM Studio is open to the Mac.
- **`atlas-hostd` (`ATLAS-hostd` scheduled task)** on `10.77.0.2:8770`; **`atlas-hostd-helper`** at logon on `127.0.0.1:8771`.
- **Open question, "HOST: UNKNOWN" on the Pi HUD:** atlas-core logs show the desktop as up and fetch its GPU reading every round. So the value is either lost between atlas-core and the browser, or the HUD gets no host status at all. Unanswered: which other badges show (`LINK: WG ✓` or `LINK: UNKNOWN`, any `CORE:` badge), and is the System panel filled in? Desktop-side check:

  ```powershell
  Get-ScheduledTask -TaskName 'ATLAS-hostd','ATLAS-hostd-helper' | Select-Object TaskName, State
  netstat -ano | findstr :8770
  ```

- **Testing from the Mac:** once the firewall is cleaned up, it blocks the Mac. Mac runs use the Mac's own LM Studio (`lms server start`, `lms load google/gemma-4-e4b --context-length 16384`, then `--base-url http://127.0.0.1:1234`).

## Research on the Pi

**Done in today's window:**

- `provision-pi.sh`, `deploy.sh` (through `ship-to-pi.sh`) and `pi-verify.sh` all passed.
- **Essay (10:42):** a writing request went through the research queue on the Pi, and the summary came back with 8 of 8 statements cited.
- **Link recovery (10:41):** the orb went from `WAKE_FAILED` back to idle when the model answered again.

**Earlier (Mac dev server):** egress review of Phase C found nothing blocking (FI-11 denylist, 30-day query-log retention, `general.debug: false`). The rest is PC-3 to PC-8 in `docs/known-issues.md`. PC-5 needs a services.md proposal. Routing check: with the pre-router, 8 of 10 writing requests reach `queue_research`; without it, 0 of 10. The other two get the writing-claim guard's "I have not started that write-up …".

**Open follow-ups (not blocking):**

- Write-ups come out shorter than asked: 191–378 words for 500 or 700 requested.
- Broad topics ("technology") can end with no usable sources.
- The HUD says "CORE: READY" when LM Studio answers with no model loaded.
- Keep TCP 80 closed (PC-8).

## Voice on the Pi

`feat/voice-pi-lock` is finished, not merged:

- The `aarch64` lock is now `backend/requirements-voice.lock`, reproduced and installed in the ARM64 VM. The Mac lock is renamed `requirements-voice-mac.lock` and stays in `mac_only_locks`.
- `MemoryDenyWriteExecute=yes` stays. The selftest (Kokoro or Piper, then Moonshine) passes under the full `[Service]` sandbox, with a 620 MB peak against the 1300M cap.
- `ORT_DISABLE_TELEMETRY=1` is set in `atlas/voice/__init__.py` and in the unit (commit `154a537`). On Linux, onnxruntime otherwise queues telemetry. The Mac has no `~/.cache/Microsoft/DeveloperTools/.onnxruntime`.
- `ProcSubset=pid` hides `/proc/cpuinfo` from onnxruntime, at a possible speed cost (one Mac run: 0.59 s against about 0.8 s). Decide it from the Pi's B1/B3 numbers; it's unchanged for now.
- **Why it waits:** every release then builds `venv/atlas-voice`. The first such deploy carries about 80 MB of wheels, in a tarball capped at 128 MB.
- **Merge note:** the branch edits this file's old voice step. On a conflict, keep `main`'s HANDOFF.md, which already has the branch's facts.
- The Lima `atlas` VM may still be running, with `/opt/voicecheck` and a test `atlas-voice` user. Stop it with `limactl stop atlas`.

## Next Steps (Priority Order)

1. **Close the Pi research window.**
   1. **KS-1:** start a research task from the HUD and kill it while it fetches. It must stop within 2 s; time the stop from the Pi's logs.
   2. **Overlay back on**, then reboot. The owner runs `sudo -v` in the `clude` tmux session, then the agent re-runs `pi-verify.sh`.
   3. **Desktop firewall cleanup:** remove the `ATLAS-TEMP` rule, turn the ATLAS block rule back on, then run `hostd/scripts/desktop-firewall.ps1` in check mode. The three ATLAS rules should match.
   4. **Answer "HOST: UNKNOWN"** (questions above), then fix it.
   5. Update README's Pi status: research is live on the Pi.
2. **Build the audit `status` / `heartbeat` on the Pi** (services.md 1.11.0), on a feature branch: `status` and `heartbeat` in `atlas-audit`, the heartbeat sender in `atlas-egress`, and the `egress_audit` panel publisher in atlas-core on the Pi. `atlas-audit` and `atlas-egress` are **security-critical**: get one reviewer-agent pass before merging.
3. **Merge `feat/voice-pi-lock`**, then deploy in a window. Then provision the SHA-256-verified ONNX models into `/var/lib/atlas/voice/models` and set `atlas-voice yes` in `services.conf`. `provision-pi.sh` then adds the `atlas-ui` voice drop-in.
4. **Next deploy** (can share a window with 3): brings the research trail, the audit panel and 1.11.0 to the Pi. Then check from the HUD that a Pi research task's trail opens, and that the Egress / audit panel shows the chain state.
5. **Windows `hostd` / B6 sleep & WoL checks** (`hostd/README.md`): fullscreen detection, `PUT /v1/leases`, `POST /v1/sleep`, Wake-on-LAN (`mac` in `/etc/atlas/core-link.conf`), `last_resume_at` / `last_wake_source`, FI-9 at the sign-in screen, and the 30-trial cold-start matrix.
6. **Optional, in a window with the overlay off:** `/etc/atlas/allowlists.json` on the Pi if atlas-core should propose `email.send` / `discord.post` to atlas-executor.
7. **When hardware is attached** (monitor/keyboard, USB drives): rotate the step-up PIN (`sudo ~/atlas-deploy/provisioning/gen-ui-pin.sh --change`), set up `atlas-kiosk` (resume `feat/kiosk`) and `atlas-backup` ([`docs/runbooks/backup.md`](docs/runbooks/backup.md)), and `atlas-fallback`.

**Cleanup any time:** delete `feat/egress-audit-panel`; check `feat/panels-on-pi` and then delete it.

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
