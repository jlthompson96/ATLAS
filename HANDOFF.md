# ATLAS — Session Handoff (2026-12-07, evening)

Start a new chat with: **"Read `HANDOFF.md`, `docs/ROADMAP.md`, and `docs/runbooks/forward-ops-guide.md`. Continue from the first unchecked step."**

## Read this first

**Update 2026-12-11.** The Pi runs **release 23** (`03e81bc`; the Pi's own release numbers, labelled by `ship-to-pi.sh status`). All 14 enabled services are active, now including `atlas-mcp` (weather, search) and `atlas-health` (Hevy live; Withings returns the weight; Oura not checked). Also live: durable memory and the Memory tab, replies in the HUD's temperature unit (events.v1 1.17.0), the fix for a saved request answered twice, and health replies that give weight in the HUD's unit with its day and name no other Withings measure (release 22). The read-only root **overlay is ON again** (A2 done 2026-12-11: reboot clean, all 14 services active, `pi-verify.sh` 49 PASS / 0 FAIL; the three NOTEs are the kiosk template, the core link flags and the backup timer). C4 waits for the callback endpoint below; storing the new OAuth clients then needs a short window with the overlay off (A1). HOST: UNKNOWN on the HUD is resolved (owner, 2026-12-11). PR #14 merged (services.md 1.15.1): an optional `PI_UI_NAME` in the site file lets the HUD answer at a DNS name; nothing changes on the Pi until it is set. Rollout needs an overlay-off window (`gen-ui-keys.sh --renew-tls`, `provision-pi.sh`, restart atlas-ui; each device trusts the new CA and pairs again): [ui-on-pi.md](docs/runbooks/ui-on-pi.md#optional-a-dns-name-for-the-hud). It can share the window with the Withings/Oura client re-store.

**`main` is ahead of the Pi (2026-12-11 afternoon).** `main` is `fff48bb`; the Pi runs release 23 (`03e81bc`). The difference that matters is `fix/typed-reply-orb` (`078c194`): with speak-text on, a typed turn now goes thinking → speaking → rest while the reply is read aloud, where before the orb was already at rest while the voice played. That change is code only (`atlas/core/control.py`, `atlas/ui_server/session.py`, `atlas/ui_server/voice.py`). Shipping it does not need an overlay-off window:

1. On the Mac: `ssh-add` (the agent had no key at 2026-12-11 14:00, so `ssh atlas-pi` was refused).
2. From a clean `main`: `deploy/provisioning/ship-to-pi.sh` → release 24; then `ship-to-pi.sh status` shows every service `ok`.
3. Check: Settings → speak text on, type a question, and the orb animates while the reply is spoken.

PR #14 also changed `deploy/systemd/atlas-ui.service` (`$ATLAS_UI_NAME_ARGS`). Release 24 does not install unit files; the installed unit keeps working without them. The new unit goes in with the DNS-name window (`provision-pi.sh`), only if `PI_UI_NAME` is set.

**Open: Withings and Oura reconnect wait for a callback endpoint (owner, 2026-12-11).** HUD **Reconnect Withings** fails with `redirect_uri_mismatch`: Withings refuses `localhost` and IP callbacks, so the default `http://127.0.0.1:8766/health/callback` can never be registered there. Release 23 lets each vendor's OAuth client JSON carry its own `redirect_uri`. Nothing on the Pi uses it yet, and the existing Withings token still works, so this is needed only to reconnect. The owner is setting up one `https://` endpoint they control and will use it for **both** Withings and Oura (ATLAS tells the flows apart by `state`). When it exists:

1. Register it as the callback / redirect URI in both the Withings and Oura developer dashboards, character for character.
2. Store `withings-oauth-client` and `oura-oauth-client` again with `redirect_uri` set to it ([rotate-credentials.md](docs/runbooks/rotate-credentials.md#the-callback-address-redirect-uri)), then restart `atlas-health`. A malformed value is logged as `redirect_uri ignored`.
3. HUD → Settings → Reconnect Withings, then Reconnect Oura: each time paste the address the browser lands on (`?code=…&state=…`), PIN, Finish.

If the endpoint does anything other than show its address (for example, it redirects or strips the query), check it against `_code_from_redirect` in `backend/atlas/integrations/health/server.py` first: the pasted URL must still carry `code` and `state`.

The rest of this file below "Branch & Working Tree" describes 2026-12-07.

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
  | `feat/kiosk` | Leave until a display exists. |

  Merged branches deleted locally and on the remote 2026-12-11, and `feat/panels-on-pi` (superseded by main's atlas-panels) with its worktree.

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
- **Firewall: cleaned up 2026-12-11.** `ATLAS-TEMP` rules removed, `ATLAS` group matches `desktop-firewall.ps1`. From the Pi, hostd health and LM Studio (`401`) answer over the tunnel and HOST reports; `ping` no longer answers, by design.
- **`atlas-hostd` / helper:** scheduled tasks on `:8770` / `:8771`.

## Research & voice notes

- Research window earlier today: KS-1 ~241 ms; essays + citations; overlay was restored then, then taken off again for voice.
- Voice STT can return 0 chars on a quiet/mis-aimed mic; service itself is up.
- Follow-ups (not blocking): shorter write-ups than asked; broad topics thin on sources; "CORE: READY" with no model; TCP 80 closed (PC-8); Pi B1/B3 and `MemoryMax=` re-measure.

## Next Steps (Priority Order)

**Forward track:** [docs/ROADMAP.md](docs/ROADMAP.md). **Step-by-step owner guide:** [docs/runbooks/forward-ops-guide.md](docs/runbooks/forward-ops-guide.md) (R1 → R2 → R3 with checkboxes). Do not reopen PLAN §0.5. Never paste API keys into chat.

0. **Ship release 24** (`main` `fff48bb`, typed-reply orb). Needs only `ssh-add` on the Mac; see "`main` is ahead of the Pi" above.
1. **R2 finish** — Guide C4: HUD Reconnect Withings and Oura, once the callback endpoint exists (open item above). Needs a short overlay-off window (A1, then A2 again).
2. **R1 leftovers** — Guide B2 and B4: HUD voice/research smoke, wake spot-check. (B3 firewall + HOST done 2026-12-11.) (B1 was skipped by choice on 2026-12-10 to run R2 in the open window.)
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
