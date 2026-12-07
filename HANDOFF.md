# ATLAS — Session Handoff (2026-12-07)

Start a new chat with: **"Read `HANDOFF.md` and let's pick up from Next Steps."**

## Branch & Working Tree

- **Active branch:** `main` at `860686b`, pushed. All four backend checks pass on the Mac (2,550 tests).
- **Merged 2026-12-07:**
  - `fix/research-egress` (`b64065a`): egress review fixes for Phase C (see [Research on the Pi](#research-on-the-pi-2026-12-07)).
  - `feat/research-prerouter` (`340d8f9`, `59a32b8`): writing requests go to `queue_research`, and replies can't claim a write-up that wasn't queued.
  - `feat/link-recovery` (`1486054`): the HUD leaves "link down" on its own when the model answers again.
- **Merged 2026-12-04:** `fix/research-writing` (Phases A and B), `deploy/pi-research` (ADR 0005, Phase C build).
- **Old worktrees** under `.worktrees/` (`research`, `pi-research`, `research-egress`, `research-router`, `link-recovery`) are all merged and can be removed.
- **Note for Windows `git`:** `core.autocrlf = true` is set locally. Do not include real LAN IPs, MAC addresses, WireGuard public keys, local usernames, or secrets in any committed file (`CLAUDE.md` public-repo rule).

## Live System State (2026-12-07)

### Raspberry Pi (Debian Bookworm `aarch64`, read-only root overlay enabled)

- **Enabled & `active` (Stage 1 + Stage 2):**
  - Stage 1: `atlas-audit`, `atlas-egress`, `atlas-core`, `atlas-ui` (HTTPS/WSS HUD on `:443`)
  - Stage 2: `atlas-panels`, `atlas-google` (`serve` + `google.sock`), `atlas-discord` (`serve`), `atlas-market` (`market.sock`, `requirements-market.lock`), `atlas-executor` (`executor.sock`)
  - The Pi still runs the release from 2026-12-04. Nothing merged since then is deployed.
- **On `main` but not yet on the Pi:** `atlas-research` and `atlas-search` are `yes` in `deploy/provisioning/services.conf`, with the SearXNG venv (ADR 0005), `requirements-search.lock`, `settings.pi.yml`, the engine hosts in the egress allowlist (services.md 1.9.1), and `atlas-egress-research.socket`. They go live in the [Pi research window](#next-steps-priority-order).
- **Disabled / Pending Future Phases:**
  - `atlas-voice` (service remains `no` in `services.conf`)
  - `atlas-fallback` (local `<1B` GGUF model on Pi)
  - `atlas-kiosk` (Chromium display kiosk on Pi HDMI)
  - `atlas-backup` (unit/timer installed; awaits two USB drives + console `gen-backup-key.sh` + `/etc/atlas/backup.conf`)
- **Checked 2026-12-07 (read-only, over SSH):** `wg0` is up and the desktop answers through it; `atlas-core` has run since 2026-12-04 with no errors.

### Windows 11 Desktop (`10.77.0.2` on WireGuard `wg0` ↔ Pi `10.77.0.1`)

- **LM Studio:** serves `google/gemma-4-e4b` on port 1234. "Serve on Local Network" is on, so it listens on every interface; the ATLAS firewall rules (`hostd/scripts/desktop-firewall.ps1`) admit ports 1234 and 8770 only from the Pi's tunnel address. **If the HUD says the link is down, first check that the model is loaded:** on 2026-12-07 the server was up with no model, and every request failed.
- **Firewall:** a temporary rule for a Mac test was added and should have been removed on 2026-12-07. Confirm with the script's check mode that the three ATLAS rules match and that no `ATLAS-TEMP` rule is left.
- **`atlas-hostd` (`ATLAS-hostd` scheduled task):** Launched via `hostd/scripts/desktop-hostd.ps1`, listening on `10.77.0.2:8770`.
- **`atlas-hostd-helper` (`ATLAS-hostd-helper` scheduled task):** Launched via `hostd/scripts/run_task.py` at logon, posting idle/fullscreen status to `127.0.0.1:8771`.
- **Testing from the Mac:** the desktop's firewall blocks the Mac, so Mac runs use the Mac's own LM Studio (`lms server start`, `lms load google/gemma-4-e4b --context-length 16384`, then `--base-url http://127.0.0.1:1234`).

## Research on the Pi (2026-12-07)

**Done and merged:**
- Phase A (honest failures) and Phase B (research, then write), 2026-12-04.
- Phase C build, 2026-12-04. ADR 0005 accepted: SearXNG as a native venv from a pinned commit, `requirements-search.lock` (35 deps, aarch64 cp313 wheels), the `atlas-search` unit and settings, engine hosts in the allowlist with services.md 1.9.1, the Wikipedia denylist exemption, `atlas-egress-research.socket`, and KS-1 and PT-14 tests.
- **Egress review of Phase C (2026-12-07): nothing blocking.** Fixed:
  - research can no longer fetch any search engine directly (FI-11), only SearXNG's four;
  - the plain-text query log (`/var/lib/atlas/egress/research-queries.jsonl*`) keeps one file per UTC day and deletes it after 30 days;
  - `general.debug: false` is stated in `settings.pi.yml`.

  The rest is PC-3 to PC-8 in `docs/known-issues.md`. PC-5 (drop `atlas-search` from the audit writers) needs a services.md proposal.
- **Routing check (2026-12-07, Mac dev server, Mac LM Studio, Gemma 4 E4B, JARVIS voice, real SearXNG).** The plan called this "B6"; it is not the PLAN's B6 sleep/WoL benchmark.
  - Without help, the model called `queue_research` for **0 of 10** writing requests: it wrote the call out as prose or claimed an essay was under way.
  - With the pre-router (`atlas/core/writing_route.py`): **8 of 10**, all through the normal dispatch (taint check, schema, policy, audit).
  - The other two ("a 300-word summary of …", "… walking every day") now get "I have not started that write-up …" from the writing-claim guard (`claims_unstarted_writing`) instead of a false claim.
  - Write-ups were cited (1–3 sources, no `[unverified]`), but came out short: 191–378 words for 500/700 asked.
  - The harness is not in the repo. It paired with the dev server and sent `text.input` frames, and the dev server does not write `tool_call` records to `.atlas-dev/audit`.

**Open follow-ups (not blocking the window):**
- Write-ups are shorter than asked (summarizer prompt or token budget).
- A broad topic ("technology") can end with no usable sources: SearXNG returns index and dictionary pages, which the fetcher skips.
- The HUD badge says "CORE: READY" when LM Studio answers with no model loaded.

## Next Steps (Priority Order)

1. **Deploy `main` & run live Stage 2 HUD smoke test (Pi + Desktop):**
   - Deploy `main` to the Pi (`deploy/provisioning/deploy.sh`), open the HUD (`https://<pi-lan-address>/`), unlock with the step-up PIN, verify a chat turn hits Desktop `google/gemma-4-e4b`, and confirm Weather, Email, Calendar, Discord, Markets, and Portfolio panels populate.
   - *(Optional, maintenance window with overlay off)*: Install `/etc/atlas/allowlists.json` on the Pi if `atlas-core` should propose outbound `email.send` and `discord.post` actions to `atlas-executor`.
2. **Complete Windows `hostd` / B6 Sleep & WoL checks (`hostd/README.md`):**
   - Verify remaining unchecked items in `hostd/README.md`: `fullscreen_app` detection with a fullscreen app, `PUT /v1/leases`, `POST /v1/sleep`, Wake-on-LAN (`hostd/atlas_hostd/wol.py` + `mac` in `/etc/atlas/core-link.conf` on Pi), `last_resume_at` / `last_wake_source` recovery, FI-9 behavior at the Windows sign-in screen, and the 30-trial cold-start latency matrix (B6).
3. **Pi research window (finishes Phase 5).** One window, overlay off. Have the owner's tmux session and `sudo -v` ready first:
   - `provision-pi.sh`: creates the `atlas-search` user, installs the unit changes, and enables `atlas-egress-research.socket`.
   - `deploy.sh`: ships `main`. The release builds the `atlas-search` venv from the pinned SearXNG wheel and `requirements-search.lock`.
   - `pi-verify.sh` must pass. Then check that `atlas-search` and `atlas-research` are `active`.
   - KS-1: kill a research task while it is fetching. It must stop within 2 s.
   - From the Pi HUD, ask "research heat pumps", then "write a 500 word essay about heat pumps". The essay must arrive cited.
   - Check link recovery: unload the model on the desktop, send a chat (the orb shows LINK DOWN), load the model. Within 30 s the orb must return to idle with "The core is back."
   - Turn the overlay back on and re-run `pi-verify.sh`.
   - Leave TCP 80 closed (PC-8) until the failure reasons show that `http://` pages matter.
4. **Phase 3 — `atlas-voice` on Pi:**
   - Done on `feat/voice-pi-lock` (2026-12-07): the `aarch64` lock is `backend/requirements-voice.lock` (reproduced and installed in the ARM64 VM, [vm.md](docs/runbooks/vm.md#results-so-far)); the Mac lock is now `requirements-voice-mac.lock`, still in `mac_only_locks`. Every release builds `venv/atlas-voice` from it, even while the service is `no`. The first such deploy carries 80 MB of voice wheels in an uncompressed tarball capped at 128 MB, so merge it after the research window has built the `atlas-search` venv.
   - Done (2026-12-07, ARM64 VM): `MemoryDenyWriteExecute=yes` stays. The selftest (Kokoro or Piper, then Moonshine) passes under the unit's full `[Service]` sandbox, peak 620 MB of the 1300M cap. Found on the way: onnxruntime queues telemetry unless `ORT_DISABLE_TELEMETRY=1` (now set in `atlas/voice/__init__.py` and the unit), and `ProcSubset=pid` hides `/proc/cpuinfo` from it (decide from Pi B1/B3 numbers).
   - Provision SHA-256-verified ONNX models into `/var/lib/atlas/voice/models` and enable `atlas-voice yes` in `deploy/provisioning/services.conf`.
5. **Hardware-attached Pi items (when monitor/keyboard & USB drives are connected):**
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
