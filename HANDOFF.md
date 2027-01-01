# ATLAS — Session Handoff (2027-01-01)

Start a new chat with: **"Read `HANDOFF.md`, `docs/ROADMAP.md`, and `docs/runbooks/forward-ops-guide.md`. Continue from the first open item."**

## Read this first

- **The Pi runs release 43** (`8166f84`, shipped 2027-01-01 11:30 ET; previous: 42, `153235b`). All 14 enabled services are `ok`. Check with `deploy/provisioning/ship-to-pi.sh status` before writing release numbers: the Pi numbers them, and only this Mac's `history.tsv` labels them.
- **The read-only root overlay is ON** (since 2026-12-11, `pi-verify.sh` 49 PASS). A code release does not need it off; unit files, credentials and site config do (forward-ops guide A1/A2).
- **Contracts:** events.v1 1.25.1, services.md 1.25.0, audit-record.v1 1.4.0, hostd.v1 1.1.0.
- **Every deploy locks the portfolio** (it restarts `atlas-market`; the key lives only in RAM). Unlock it in the HUD afterwards. The value history records a close only while unlocked. Since release 27, unlocking after a missed close still records it, provided a price round ran after that close. Since release 28, a locked portfolio raises a yellow `PORTFOLIO_LOCKED` alert in the 30 minutes before each trading day's close.

## Releases 30 to 43 (2026-12-30 to 2027-01-01)

Release 43, HUD only:

- **State sounds** (`frontend/hud/src/lib/voice/cues.ts`, PLAN §4.3): short tones when ATLAS starts listening, wakes the desktop, finishes a reply that took 3 s or more and isn't spoken, or fails. Only the device that asked makes a sound. Settings → Display → Sounds turns them off; portfolio alerts chime either way. Not yet heard by the owner, and the listening chirp has not been tried with a real microphone.
- **A textured orb** (`frontend/hud/src/lib/orb/webgl.ts`), large while the conversation is empty and a mark once it isn't. Checked in headless Chrome on the Mac only; its cost on the Pi's own display (B8) is not measured.
- **Browser acceptance** (`npm run acceptance`) failed all six runs at this release and passes again on main since 2027-01-01: the mock server now answers the `/api` settings the HUD writes, and mail and calendar rows no longer hide their text (sender, `▲` flags) from screen readers. The row change ships with the next release.

Release 42, code only:

- **Short replies** with a short opener ("Good evening, sir. …") start sooner (`UNIT_OVERHEAD_CHARS` 12 to 17, the cost measured on the Pi). Replaying ten short replies from recorded Pi timings, one improved (6.1 s to 3.5 s), nine were unchanged, and none ran dry, even 15% slower. The changed worker was then run by hand on the Pi with `/proc/cpuinfo` hidden: first sound at 3.5 s (94 characters), 4.4 s (263) and 2.8 s (564), and it never ran dry. Not yet heard through the service.

Release 41, code only:

- **Speech starts before the whole reply is made** (`backend/atlas/voice/kokoro_worker.py`). The Kokoro worker used to join every phrase before sending any sound: on release 40 the first sound of two replies came 8 s (96 characters) and 16 s (263 characters) after the text. It now sends phrases once its own measured speed says playback will not run dry. **Measured on the Pi** (2027-01-01, the release's worker run by hand with `jarvis-deep` on an idle Pi, not through the service or a browser):

  | Reply | Whole reply made | First sound, `/proc/cpuinfo` hidden (as in the unit) | First sound, visible |
  | --- | --- | --- | --- |
  | 94 characters | 6.1 s | 6.1 s | 3.3 s |
  | 263 characters | 15.4 s | 4.4 s | 4.2 s |
  | 564 characters | 31 s (visible) | not measured | 2.7 s |

  Playback never ran dry. Hiding `/proc/cpuinfo` costs about 3%, so `ProcSubset=pid` stays. One long phrase without commas still delays the start. No spoken reply had gone through the service on release 41 when this was measured: compare `first audio` with `total` in `journalctl -u atlas-voice | grep tts:`.

Release 40, code only:

- **Conversation mode** (`backend/atlas/core/conversation.py`). Plain talk gets a warmer prompt, up to 20 earlier exchanges and no tools; anything about data, live facts or actions goes to the planner as before, and a reply that needs tools or claims an action is dropped and answered by the planner. Compared on the Mac with Gemma 4 E4B through `lms chat`, which cannot offer tools. Two turns answered on the Pi (2026-12-31 23:21 ET). Known limits: E4B still gets some facts wrong and overuses "isn't it?"; the turn after a data question stays with the planner; Discord DMs do not use it.
- **Model candidates.** In the same conversations Qwen 3.5 9B was livelier and more accurate. It has not been benchmarked on the desktop (B5), and ADR 0004 is unchanged. `meta/muse-glimmer-1.5` (17.4 GB) did not fit in the 24 GB Mac, so it was not tried.

Release 39, HUD only:

- **An animated row in the conversation** while ATLAS works: "Thinking", or "Waking the desktop" in amber (`frontend/hud/src/lib/ui/Working.svelte`). It goes when the reply's first text arrives. It stays still under reduced motion.

Release 38, code only:

- **A wake asks the model server directly**, at the same time as `atlas-hostd` (`backend/atlas/power/flow.py`). Before, it asked only after hostd had answered, so a core that was up could be reported only once the wake had timed out. A stuck warm-up request is cut off and tried again. **Confirmed on the Pi with a real wake** (2026-12-31 23:12 ET, release 39: `wake: ready, hostd never answered`). `atlas-hostd` did not answer during that wake; check that it is running on the desktop. atlas-core now logs how each wake that polls the desktop ended (`journalctl -u atlas-core | grep wake:`): ready, or the stage it gave up at and whether hostd answered.
- **The first Gmail sync after a restart is paced** below the atlas-egress limit, which is unchanged. Confirmed on the Pi: 50 messages were back 60 seconds after the restart, where it took about 5 minutes before. Reconnecting Google now answers at once and refreshes the panels in the background.

Release 37, code only. The jobs table was upgraded on the Pi without errors (it held no jobs):

- **Stock news jobs** ("Every weekday at 9, post news about AAPL and MSFT to Discord"; [proposal](contracts/proposals/2026-12-31-stock-news-jobs.md), events.v1 and services.md 1.25.0). Each run reads Yahoo Finance's feed through atlas-mcp and proposes one Discord post, which waits 4 hours for Approve + PIN. **Not yet run on the Pi**, so the feed has not been read through atlas-egress there. Before rolling back to release 36 or earlier, delete news jobs. Whether Yahoo's general terms allow automated reading of the feed is unclear (see the proposal).
- **Plain questions about unread mail are answered in one step** without the model or a wake (`atlas/core/inbox_route.py`): the count and the newest three, then "Shall I summarise them?". The listing has worked on the Pi (12:07 ET); the summaries are not confirmed.
- **A desktop wake may take 120 seconds** instead of 60 ([ADR 0006](docs/adr/0006-wake-deadline.md)).

Release 36, code only:

- **A schedule no job can do is refused plainly**, without the model, which had invented reasons.

Release 35, code only:

- **Reminders for "tonight" or with only a time** ("remind me to call mom at 9") are parsed in code. A bare 1 to 6 in a reminder is the afternoon.
- **A repeating reminder missed while ATLAS was off** says so in Settings → Jobs and with one alert.

Release 34, code only:

- **One-off reminders take the day after the task, or after "on"** ("Remind me to call mom tomorrow at 9", "Remind me on Friday to…"), parsed in code. Phrases where the date could be wrong ("by Friday", "next Friday", "the day after tomorrow") create no job.
- **"9 p.m." is read as 21:00** in reminders and briefings. Before, it became 09:00 with "p.m." in the reminder text.
- **Gaps:** a reminder with only a time at the end ("remind me to call mom at 9") and "tonight" are not parsed in code. "Tomorrow at 3" means 03:00. A repeating reminder that falls due while the Pi is off is skipped without a notice. All four were fixed in release 35.

Release 33, code only:

- **Repeating reminders are parsed in code** ("Remind me every day at 9 to take my vitamins"), without the model. It takes daily, weekday and weekly repeats, says which it understood, and refuses others such as monthly. Settings → Jobs shows the repeat and the next run. Approval with the PIN is unchanged.

Release 32, code only:

- **Jobs accept natural wordings** ("Every morning at 8, tell me the weather", "Create a job to…"), parsed in code (`atlas/jobs/parse.py`). Asking to create a job without details gets an example; before, the model said it could not. Approval with the PIN is unchanged.

Release 31, code only ([2026-12-30-units-without-a-hud](contracts/proposals/2026-12-30-units-without-a-hud.md), services.md 1.24.1):

- **Discord replies and briefings use the last unit a HUD sent.** atlas-core keeps it in `reply-units.json`. It stays metric until the first HUD question after the ship.
- **Briefings can look up the weather** (`mcp_weather` in the unattended registry). Tested with a scripted model only: check the first real briefing that includes weather.

Release 30, code only:

- **Settings → Health loads again.** Release 29 dropped every `health.listed` frame on the Pi (atlas-ui passed on the core.sock reply's `id`, which the contract refuses).
- **Plain questions about the weather at home are answered from the `mcp_weather` figures**, in the asking HUD's unit, without the model and without waking the desktop (`atlas/core/weather_route.py`). This followed a Celsius reply to a HUD set to Fahrenheit; the likely cause, not confirmed, is that the model skipped the tool.

On the Pi, one weather question was answered from a real lookup (release 31, 21:40 ET; the log does not show the unit). The rest has not been confirmed there yet. All 14 services were active with no restarts after each ship. Warnings in the service logs that need the owner:

- **Withings and Oura:** refresh fails; waits for the callback endpoint (item 1 below).
- **Discord owner channel:** `/etc/atlas/discord-owner.json` is missing (needs an overlay-off window), so no owner DM or health alert can be sent. Whether `/var/lib/atlas/core/discord-owner.json` exists is not checked (needs sudo).

To look for warnings, search the text (`journalctl -u 'atlas-*' | grep -E 'WARN|ERROR'`). `journalctl -p warning`, which `ship-to-pi.sh` uses, does not show what the Python services log.

## What release 29 brought (2026-12-30)

Everything merged since release 28. Code only: no unit file, lock or provisioning change. **Apart from the Health page, which failed (fixed in release 30), the features below have not been tried on the Pi yet.**

| Change | Where to look | Contract |
| --- | --- | --- |
| Conversation-first HUD, memory chips, retrieval for the current question, compact Email and Calendar (#23–#25) | HUD | none |
| Conversation history (#28) | Settings → Memory | events.v1 1.18.0 |
| Skills (#29) | Settings → Skills | 1.19.0 |
| Learning review (#30); learned facts now wait for approval by default (`auto_extract_mode`: `review`) | Settings → Memory | 1.20.0 |
| Jobs: reminders and briefings (#31) | Settings → Jobs | 1.21.0 |
| Skill curation and the learning timeline (#32) | Settings → Skills, Settings → Learning | 1.22.0 |
| Private Discord owner channel (#33, #34). Needs `discord-owner.json` in two places on the Pi; the `/etc/atlas` copy is missing (see release 30) | [discord-channel.md](docs/runbooks/discord-channel.md) | 1.23.0 |
| System health and Discord alerts (#35). Alerts are on by default only when the owner channel is configured | Settings → Health, [system-health.md](docs/runbooks/system-health.md) | 1.24.0 |

**Still not live:** the market quote cache (with the day's credit count) surviving restarts, `RuntimeDirectoryPreserve=restart` in `deploy/systemd/atlas-market.service` (merged 2026-12-14). Unit files are installed only by `provision-pi.sh`; until that window every deploy spends one round of credits at start.

## Live system state

### Raspberry Pi (Debian `aarch64`, overlay ON)

- **Enabled and active (14):** `atlas-audit`, `atlas-egress`, `atlas-core`, `atlas-ui`, `atlas-voice`, `atlas-panels`, `atlas-google`, `atlas-discord`, `atlas-market`, `atlas-executor`, `atlas-search`, `atlas-research`, `atlas-mcp`, `atlas-health` (`deploy/provisioning/services.conf`).
- **Off:** `atlas-fallback`, `atlas-kiosk` (no display), `atlas-backup` (no USB drives yet; needs `gen-backup-key.sh` at the console and `/etc/atlas/backup.conf`).
- **Health:** Hevy live; Withings returns the weight with the existing token; Oura not checked. Reconnecting either waits for the callback endpoint below.
- **sudo** needs the password: root work in tmux `clude` after `sudo -v`. SSH needs the key in the agent (`ssh-add ~/.ssh/atlas-pi`).

### Windows 11 desktop (`10.77.0.2` on WireGuard, Pi `10.77.0.1`)

- LM Studio `google/gemma-4-e4b` on `:1234`. If the HUD says the link is down, check the model is loaded.
- `atlas-hostd` and its helper: scheduled tasks on `:8770` / `:8771`. HOST reports on the HUD (resolved 2026-12-11).
- Firewall matches `hostd/scripts/desktop-firewall.ps1` (`ATLAS-TEMP` rules removed 2026-12-11). `ping` over the tunnel does not answer, by design; test with `curl` ([desktop-powershell.md](docs/runbooks/desktop-powershell.md)).

## Open items, in order

Forward track: [docs/ROADMAP.md](docs/ROADMAP.md). Owner steps: [docs/runbooks/forward-ops-guide.md](docs/runbooks/forward-ops-guide.md). Do not reopen PLAN §0.5. Never paste API keys into chat.

1. **Next overlay-off window (A1 … A2).** Waits on the owner's `https://` callback endpoint for Withings and Oura. In one window:
   1. Register the endpoint as the redirect URI in both developer dashboards, character for character.
   2. Store `withings-oauth-client` and `oura-oauth-client` again with `redirect_uri` set ([rotate-credentials.md](docs/runbooks/rotate-credentials.md#the-callback-address-redirect-uri)).
   3. Refresh `~/atlas-deploy` from main and run `provision-pi.sh` (forward-ops guide C1). This also installs `atlas-market.service` with the cache fix, and, only if `PI_UI_NAME` is set, the HUD DNS name ([ui-on-pi.md](docs/runbooks/ui-on-pi.md#optional-a-dns-name-for-the-hud); every device then trusts the new CA and pairs again).
   4. Restart `atlas-health` (and `atlas-market`, then unlock the portfolio). HUD → Settings → Reconnect Withings, then Oura: paste the address the browser lands on (`?code=…&state=…`), PIN, Finish. If the endpoint redirects or strips the query, check it against `_code_from_redirect` in `backend/atlas/integrations/health/server.py` first.
2. **R1 leftovers:** guide B2 (HUD voice and research smoke) and B4 (wake spot-check).
3. **R3:** guide Part D: 7-night overnight research trial; Pi write allowlists and email/Discord with Approve + PIN.
4. **Proposals awaiting the owner:**
   - `proposal/index-retain` (branch, not merged): `core.sock` `items.retain` for Google and Discord, closes DR-N6. Needs retargeting to the next free services.md revision (current: 1.25.0).
   - `contracts/proposals/2026-12-08-stepup-action-id.md` (draft): binds a step-up token to one action, closes PR-F11.
   - `contracts/proposals/2026-12-08-index-eviction.md` (draft): an earlier approach to DR-N6; choose it or `index-retain`, not both.
5. **R4, hardware:** backup USB drives, a display for the kiosk, the RTC battery (P2).

**Cleanup (R5):** D4 (socket-activate the egress proxy listeners; security-critical, needs a review); record PC-3, PC-4 and PR-F5b as accepted. Optional: security review of the health egress and reauth path.

## Branches

| Branch | State |
| --- | --- |
| `main` | `8166f84` (2027-01-01) is what the Pi runs, as release 43. Later commits that only change docs need no ship. |
| `feat/kiosk` | Parked until a display exists (2 known test failures) |
| `proposal/index-retain` | Proposal only, awaits approval |

`git` on Windows: `core.autocrlf = true` locally. Never commit real LAN IPs, MACs, WireGuard keys, usernames or secrets.

## Useful commands

### Mac

```sh
deploy/provisioning/ship-to-pi.sh status      # releases on the Pi, failed units, what each release is
deploy/provisioning/ship-to-pi.sh             # checks, build, upload, activate, verify (needs the SSH key in the agent)
deploy/provisioning/ship-to-pi.sh rollback    # previous release
cd backend && .venv/bin/ruff check . && .venv/bin/ruff format --check . && .venv/bin/mypy && .venv/bin/pytest -q
cd frontend/hud && npm test && npm run lint && npm run check && npm run build
```

### Windows (`C:\Users\Joey-PC\Dev\ATLAS`)

Bringing the desktop side up (WireGuard, LM Studio, hostd, firewall): [docs/runbooks/desktop-powershell.md](docs/runbooks/desktop-powershell.md).

```powershell
cd hostd
..\backend\.venv\Scripts\python.exe -m pytest -q
..\backend\.venv\Scripts\python.exe -m mypy
```
