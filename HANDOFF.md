# ATLAS — Session Handoff (2026-12-04)

Start a new chat with: **"Read `HANDOFF.md` and let's pick up from Next Steps."**

## Branch & Working Tree

- **Active branch:** `main` (merged PR #11 `feat/pi-stage2-services` at `3b8d7f5` and PR #12 `feat/phase5-research` at `4a314e2`, GitHub Actions CI green).
- **Research work in progress (not merged; see [Research fixes](#research-fixes-in-progress-2026-12-04)):**
  - `fix/research-writing` (worktree `.worktrees/research`): `149366d`, `0ae42b7`. All four backend checks pass (2,451 tests).
  - `deploy/pi-research` (worktree `.worktrees/pi-research`): `4fa763a`, ADR 0005 draft only.
- **Note for Windows `git`:** `core.autocrlf = true` is set locally. Do not include real LAN IPs, MAC addresses, WireGuard public keys, local usernames, or secrets in any committed file (`CLAUDE.md` public-repo rule).

## Live System State (2026-12-04)

### Raspberry Pi (Debian Bookworm `aarch64`, read-only root overlay enabled)

- **Enabled & `active` (Stage 1 + Stage 2):**
  - Stage 1: `atlas-audit`, `atlas-egress`, `atlas-core`, `atlas-ui` (HTTPS/WSS HUD on `:443`)
  - Stage 2: `atlas-panels`, `atlas-google` (`serve` + `google.sock`), `atlas-discord` (`serve`), `atlas-market` (`market.sock`, `requirements-market.lock`), `atlas-executor` (`executor.sock`)
  - Verification: all 9 services report `active`; `base-os.sh apply` applied R2 (`dev.tty.legacy_tiocsti = 0`); `pi-verify.sh` printed `all checks passed` after rebooting back into the read-only overlay.
- **Disabled / Pending Future Phases:**
  - `atlas-voice` (socket unit updated with `systemd_socket()`, service remains `no` in `deploy/provisioning/services.conf`)
  - `atlas-research`, `atlas-search` (`ResearchEgressServer` / `egress-research.sock`, `RemoteResearchGateway`, and `atlas-core` ↔ `atlas-research` dispatch/summary RPC/schedule sync/`RemotePowerController` per `contracts/services.md` `1.9.0` are merged on `main`; services remain `no` in `deploy/provisioning/services.conf` pending SearXNG Pi setup + `allowlist.json` + `atlas-egress-research.socket` activation)
  - `atlas-fallback` (local `<1B` GGUF model on Pi)
  - `atlas-kiosk` (Chromium display kiosk on Pi HDMI)
  - `atlas-backup` (unit/timer installed; awaits two USB drives + console `gen-backup-key.sh` + `/etc/atlas/backup.conf`)

### Windows 11 Desktop (`10.77.0.2` on WireGuard `wg0` ↔ Pi `10.77.0.1`)

- **LM Studio:** Headless server on `127.0.0.1:1234` serving `google/gemma-4-e4b`.
- **`atlas-hostd` (`ATLAS-hostd` scheduled task):** Launched via `hostd/scripts/desktop-hostd.ps1`, listening on `10.77.0.2:8770`. Verified `403 FORBIDDEN_SOURCE` from localhost and `200 OK` from Pi `atlas-core` over `wg0`.
- **`atlas-hostd-helper` (`ATLAS-hostd-helper` scheduled task):** Launched via `hostd/scripts/run_task.py` at logon, posting idle/fullscreen status (`204`) to `127.0.0.1:8771`.

## Research fixes in progress (2026-12-04)

**Why research "always fails":**
- **On the Pi:** `atlas-research` and `atlas-search` are `enable=no`, and SearXNG has never been installed there (`atlas-search.service` is a placeholder). `atlas-core` sends every task to a research service that isn't running. Until this branch, the model was still told "queued research task", so it said so.
- **On the Mac:** research works with SearXNG. 5 of 6 journaled runs finished, and a live probe found 22 of 40 pages usable. The one failure (Dec 1) was plain `--research`, which quietly used the four-topic fake corpus.
- **The essay transcript** ("write a 500 word essay about technology"): the JARVIS voice's "one to three sentences" rule made the model deflect and ask questions. Then the claims guard swapped "I shall prepare an essay…" for the "Nothing was proposed, so there is no approval card" line.

Full plan, with file references: `~/.claude/plans/please-do-some-research-lazy-quiche-of-d6303729-388e-4681-a66a-ecafb77b2dc9.md` (on the Mac).

### Done on `fix/research-writing`

- **`149366d`, Phase A (honest failures):**
  - `queue_research` returns `NOT_AVAILABLE` when nothing will run the task: peer not connected, or a dev server started without research. Only started tasks count for "I've queued it" in the claims guard.
  - The runner tries up to 8 search hits until 4 pages are usable. Mac runs now say why they failed: search engine down, no results, or pages refused, redirected or unreadable.
  - `--research` means real search on SearXNG at `127.0.0.1:8888`, and refuses to start if it isn't answering. `--research-fake` is the demo corpus.
  - The claims guard only counts replies about email, messages, Discord, the HUD, approvals or schedules, in the first 600 characters.
- **`0ae42b7`, Phase B (research, then write):**
  - `queue_research` takes optional `form` (`summary`, `essay`, `report`), `words` (150–1000) and `tone` (`neutral`, `academic`, `casual`). The JARVIS voice sends long writing there, with 500 words and neutral as defaults.
  - The summarizer has a writing prompt (`WriteStyle`, `atlas/research/summarize.py`), and essays and reports gather up to 6 pages.
  - Long writing is split into transcript entries of at most 4,000 characters. On the Pi, `atlas-core` keeps the full piece it wrote, keyed by `task_id`.
  - No contract change.
- Runbook updated: `docs/runbooks/research-dev.md` (flags and "Writing from research").

### Pick up here

1. **Owner decision: approve ADR 0005** (`docs/adr/0005-searxng-on-the-pi.md` on `deploy/pi-research`, status Proposed). It covers:
   - a native SearXNG venv on the Pi, built from a pinned upstream commit
   - `backend/requirements-search.lock`: 35 deps, all with `aarch64` cp313 wheels, checked 2026-12-04, 36 MB
   - Pi settings shipped in the release, and a secret key generated in `StateDirectory`
   - engine hosts in the egress allowlist
   - Wikipedia exempt from the research fetch denylist, while search engines stay denied (FI-11)
2. **Live routing check (B6), desktop needed.**
   - Run the Mac dev server against the desktop's LM Studio with `--research`, and send 10 writing requests.
   - If Gemma calls `queue_research` fewer than 8 times out of 10 with the JARVIS voice, add a deterministic pre-router in `ControlServer._run_text`. It should match only the user's own typed text and go through the same policy and audit path.
   - Also confirm an essay arrives cited, split across messages, with no "no approval card" line.
3. **Merge `fix/research-writing`** (owner approval). It's useful on its own: the Pi then says plainly that research is off.
4. **Phase C on `deploy/pi-research`, after ADR 0005 is approved:**
   - **Build (Lima `atlas` VM):** build the SearXNG wheel there, write `requirements-search.lock` with `relock-pi.sh`, and fix `atlas-search.service` (`ExecStart=venv/atlas-search/bin/python -m searx.webapp`; `current/searxng/` can't exist because of `atlas-release.sh:47`).
   - **Ship the settings:** add `deploy/searxng/settings.pi.yml` to the archive list in `deploy.sh:79`.
   - **Egress (reviewer agent needed):**
     - Add the engine hosts to `egress/allowlist.json`, with a services.md §3 proposal and a bump.
     - Exempt the Wikipedia hosts in `integration_hosts()` (`gateway.py:56-64`).
     - Set `ATLAS_SEARX_URL` and `Wants=`/`After=atlas-egress-research.socket` in `atlas-egress.service`.
     - Make `provision-pi.sh` enable `atlas-egress-research.socket`.
   - **Tests that pin today's state:**
     - `test_deploy_structure.py:140-150, 407, 514-516, 648`
     - `test_egress_config.py:48-50`
     - UW-4 in `test_research.py`
   - **Safety gaps:**
     - KS-1 over sockets: a revoked token doesn't cancel an in-flight fetch inside `atlas-egress`, which can take up to 30 s.
     - PT-14 has no query log or test.
     - Known issues PR-F5b and PR-N8.
   - **Measure in the VM:**
     - `MemoryDenyWriteExecute` with curl_cffi and lxml
     - SearXNG RAM against 300 MB
     - the proxy's 2 tunnels/s limit (burst 30) when one search fans out to 4 engines
   - **Then:**
     - Set `atlas-search` and `atlas-research` to `enable=yes` in the same release that ships the venv; otherwise `atlas-release` rolls back.
     - Re-run `provision-pi.sh`, then ship.
     - Run `pi-verify.sh`, KS-1, and "research heat pumps" plus an essay request from the Pi HUD.
   - `atlas-research` itself needs no lock: it imports only the standard library, and trafilatura is optional.

## Next Steps (Priority Order)

1. **Deploy `main` & run live Stage 2 HUD smoke test (Pi + Desktop):**
   - Deploy `main` to the Pi (`deploy/provisioning/deploy.sh`), open the HUD (`https://<pi-lan-address>/`), unlock with the step-up PIN, verify a chat turn hits Desktop `google/gemma-4-e4b`, and confirm Weather, Email, Calendar, Discord, Markets, and Portfolio panels populate.
   - *(Optional, maintenance window with overlay off)*: Install `/etc/atlas/allowlists.json` on the Pi if `atlas-core` should propose outbound `email.send` and `discord.post` actions to `atlas-executor`.
2. **Complete Windows `hostd` / B6 Sleep & WoL checks (`hostd/README.md`):**
   - Verify remaining unchecked items in `hostd/README.md`: `fullscreen_app` detection with a fullscreen app, `PUT /v1/leases`, `POST /v1/sleep`, Wake-on-LAN (`hostd/atlas_hostd/wol.py` + `mac` in `/etc/atlas/core-link.conf` on Pi), `last_resume_at` / `last_wake_source` recovery, FI-9 behavior at the Windows sign-in screen, and the 30-trial cold-start latency matrix (B6).
3. **Finish Phase 5: turn research on on the Pi.** See [Research fixes: Pick up here](#pick-up-here) above. It starts with approving ADR 0005; the step list there replaces the old one here.
   - The engine choice is already measured: brave, google cse, bing and wikipedia (2026-11-30, re-checked 2026-12-04).
   - Leave TCP 80 closed until the Phase A failure reasons show that `http://` pages matter.
4. **Phase 3 — `atlas-voice` on Pi:**
   - Build an `aarch64` lock for `onnxruntime` / voice packages in the Lima ARM64 VM and reconcile `requirements-voice.lock` in `deploy/provisioning/deploy.sh` (`mac_only_locks`) and `backend/tests/test_core_deps.py`.
   - Measure whether `onnxruntime` requires dropping `MemoryDenyWriteExecute` in the VM (`docs/runbooks/pi-verification.md`).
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
