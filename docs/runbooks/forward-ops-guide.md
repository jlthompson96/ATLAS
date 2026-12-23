# Forward ops guide (R1 → R3)

Detailed owner walkthrough for [ROADMAP.md](../ROADMAP.md). Use current `main` (`cfd7319` or later). Hevy, health reauth, and the mcp/health enable flags landed at `9debb1e`. Shorter checklists: [r1-ops-hygiene.md](r1-ops-hygiene.md), [r2-health-enable.md](r2-health-enable.md), [r3-phase56-close.md](r3-phase56-close.md).

**Rules**

- Never paste API keys, OAuth secrets, refresh tokens, PINs, or WireGuard keys into a chat, commit, or shell history as arguments. Prefer `store-credential.sh` reading **stdin**.
- Overlay on = normal day. Overlay off = maintenance window (provision, `/etc` edits, new credentials). Deploys do **not** need overlay off (releases live on `/var/lib/atlas`).
- Tick boxes as you go. If something fails, stop and fix before the next section.

**Where things stand (2026-12-14, Pi release 28).** Done: B1 (overlay on, `pi-verify.sh` 49 PASS, 2026-12-11), B3 (firewall cleaned up, HOST reports, 2026-12-11), C0 except the callback address, C1 and C2 (2026-12-10/11), the C3 weather and Hevy checks, D3 (typed replies are spoken, 2026-12-11). Open: B2, B4, C3 search and memory checks, C4 (waits for the `https://` callback endpoint; see HANDOFF item 1), C5, Part D (D1, D2). The ticks below record only what was confirmed.

---

## Before you start

| Need | Check |
|---|---|
| Mac with this repo on `main` (`cfd7319` or later) | `git log -1 --oneline` |
| SSH to the Pi as admin | `ssh atlas-pi` (or your host alias) |
| Windows desktop on WireGuard + LM Studio + hostd | HUD can reach the model when awake |
| Paired HUD browser (remote role, can Approve) | Settings → Approvals: allowed |
| Time block | R1 ~30–60 min; R2 ~1–2 h (plus vendor consoles); R3 starts overnight |

Suggested order: **finish R1 the same day you open a maintenance window for R2.**

---

## Part A — Maintenance window helpers

Use these whenever you need to edit `/etc` or run `provision-pi.sh`.

### A1. Turn overlay **off**

On the Pi console or SSH:

```sh
# Confirm whether overlay is on
findmnt -no FSTYPE /    # "overlay" = on; "ext4" = already off

sudo mount -o remount,rw /boot/firmware
sudo sed -i '1s/^overlayroot=tmpfs:recurse=0 //' /boot/firmware/cmdline.txt
grep overlayroot /boot/firmware/cmdline.txt || echo "overlayroot cleared (good)"
sudo reboot
```

After reboot:

```sh
findmnt -no FSTYPE /                 # expect ext4 (not overlay)
findmnt -no FSTYPE /var/lib/atlas    # still ext4
```

### A2. Turn overlay **on** (close the window)

```sh
sudo mount -o remount,rw /boot/firmware
grep -q 'overlayroot=tmpfs:recurse=0' /boot/firmware/cmdline.txt || \
  sudo sed -i '1s/^/overlayroot=tmpfs:recurse=0 /' /boot/firmware/cmdline.txt
cat /boot/firmware/cmdline.txt       # must START with overlayroot=tmpfs:recurse=0
sudo reboot
```

After reboot:

```sh
findmnt -no FSTYPE / | head -1       # expect overlay
findmnt -no FSTYPE /var/lib/atlas    # expect ext4
systemctl --failed                   # expect empty
```

---

## Part B — R1 ops hygiene

Goal: stable Pi + desktop before enabling new services.

### B1. Overlay on and healthy

- [x] If overlay was left off (voice/maintenance window), do **A2**.
- [x] Run:

```sh
findmnt -no FSTYPE / | head -1
findmnt -no FSTYPE /var/lib/atlas
systemctl --failed
systemctl is-active atlas-core atlas-ui atlas-voice atlas-egress atlas-audit
```

Expect: `/` = overlay; `/var/lib/atlas` = ext4; no failed units; listed services `active`.

Optional:

```sh
sudo ~/atlas-deploy/provisioning/pi-verify.sh
```

### B2. HUD smoke (from your Mac/browser)

Open the Pi HUD (HTTPS to the Pi LAN IP or your usual name).

- [ ] Top bar / host area: not stuck forever on a blank host.
- [ ] Voice badge: **TAP TO TALK** (or equivalent) when voice is up.
- [ ] Settings → Spoken voice shows your preferred TTS (e.g. jarvis-deep).
- [ ] Hold Space / Talk → short phrase → transcript + reply (or typed fallback if STT returns empty — note that; service up is enough for R1).
- [ ] Research: open a recent research task trail if you have one.
- [ ] Egress/audit panel: chain / status looks sane (not a permanent error).

If Talk fails entirely: `journalctl -u atlas-voice -u atlas-ui -n 80 --no-pager` on the Pi.

### B3. Windows desktop firewall + hostd

All desktop PowerShell (tunnel, LM Studio, hostd tasks, firewall, checks from the Pi): [desktop-powershell.md](desktop-powershell.md).

On the **Windows** desktop, in your ATLAS clone:

```powershell
cd hostd\scripts
# Plan only (no changes):
powershell -NoProfile -ExecutionPolicy Bypass -File .\desktop-firewall.ps1 -PiLanAddress <Pi-LAN-IP>
```

- [x] Note any `ATLAS-TEMP` rules; remove them if the script lists them (follow the script’s check output).
- [x] When the plan looks right:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\desktop-firewall.ps1 -PiLanAddress <Pi-LAN-IP> -Apply
```

- [x] Confirm `atlas-hostd` and the per-user helper are running (ports **8770** / **8771**; Task Scheduler / services per [hostd/README.md](../../hostd/README.md)).
- [x] In the HUD, **HOST** should not stay **UNKNOWN**. If it does: helper signed in? WireGuard up? See [core-link.md](core-link.md) and [wireguard.md](wireguard.md).

### B4. Wake spot-check

- [ ] Put the Windows desktop to sleep (or confirm it is asleep).
- [ ] From the HUD, ask something that needs the LLM.
- [ ] Expect: acknowledgement quickly (≤ ~2 s feel), then a real answer within **60 s**, or a clean timeout / offline state — not a hang.

**R1 done when:** overlay on; HUD voice + research/egress smoke OK; host status not UNKNOWN; wake path works once.

---

## Part C — R2 enable MCP + health

Goal: weather/search tools via `atlas-mcp`; Hevy/Withings/Oura via `atlas-health`.

### C0. Prep (before the Pi window)

On your own machine (not the chat):

- [x] Hevy Pro personal API key ready (clipboard / password manager).
- [x] Withings developer app: `client_id` + `client_secret`.
- [x] Oura developer app: `client_id` + `client_secret`.
- [ ] In **both** OAuth apps, register one `https://` callback address on a host you control (Withings refuses `localhost` and IP callbacks). Store it as `redirect_uri` in `withings-oauth-client` and `oura-oauth-client` ([rotate-credentials.md](rotate-credentials.md#the-callback-address-redirect-uri)).

- [x] Know home lat/lon to ~1 decimal place (privacy rounding; fake example only in docs).

### C1. Stage `deploy/` on the Pi and provision (overlay off)

Provision **before** shipping. `atlas-release` builds one Python environment per service listed in `/etc/atlas/services.conf`, and only `provision-pi.sh` updates that file. A release shipped first has no `venv/atlas-mcp` or `venv/atlas-health`, and `atlas-mcp` crash-loops on start (2026-12-10). If that happens, stop it and ship again after provisioning.

Releases don't contain the provisioning scripts or unit files: those run from `~/atlas-deploy` on the Pi, a copy of this repository's `deploy/` folder. Refresh it from `main` every window.

1. [ ] **A1** — overlay off; reboot; `/` is ext4.
2. [ ] From the Mac (clean tree on `main`), copy `deploy/` over and keep the old copy. First compare the Pi's `services.conf` with `main`'s, so a hand edit isn't lost: `ssh atlas-pi cat ~/atlas-deploy/provisioning/services.conf | diff - deploy/provisioning/services.conf`. Then:

```sh
ssh atlas-pi 'mv ~/atlas-deploy ~/atlas-deploy.prev-$(date +%F)'
# COPYFILE_DISABLE=1: macOS tar would otherwise add ._* files, some named like units (._atlas-mcp.service)
git ls-files deploy | COPYFILE_DISABLE=1 tar -cf - -T - | ssh atlas-pi 'mkdir -p ~/stage && tar -xf - -C ~/stage && mv ~/stage/deploy ~/atlas-deploy && rmdir ~/stage'
ssh atlas-pi 'find ~/atlas-deploy -name "._*" -delete; ls ~/atlas-deploy/systemd | grep -E "mcp|health"'
```

3. [ ] On the Pi, in tmux (`tmux attach -t clude`; `tmux new -s clude` only if it doesn't exist, otherwise it says "duplicate session"), then `sudo -v`. Provisioning needs the admin user and LAN settings every time. The placeholders below are documentation values; the ones you used last time are in your shell history on the Pi: `grep 'provision-pi.sh' ~/.bash_history | grep ATLAS_ADMIN_USER | tail -1`.

```sh
cd ~/atlas-deploy/provisioning
sudo ATLAS_ADMIN_USER=<your login> ATLAS_LAN_CIDR=192.0.2.0/24 ATLAS_LAN_BROADCAST=192.0.2.255 \
     ATLAS_LAN_PREFIX6=fd00::/8 ./provision-pi.sh --dry-run
# read the plan, then the same line without --dry-run
```

   Without `ATLAS_ADMIN_USER` it stops with `admin user 'admin' does not exist`. Expect a note that `atlas-health.service` isn't enabled yet (its credentials are missing); `atlas-mcp` has none and is enabled. A firewall reload can freeze open SSH sessions: reconnect.

4. [ ] Weather config. `atlas-panels` already uses `/etc/atlas/weather.json`; if it exists (`ls -l /etc/atlas/weather.json`), skip this. Otherwise (example shape only; real coordinates rounded to one decimal, never committed):

```sh
sudo nano /etc/atlas/weather.json      # {"latitude": 40.7, "longitude": -74.0, "timezone": "America/New_York"}
sudo chmod 644 /etc/atlas/weather.json
```

### C2. Ship, credentials, enable

1. [ ] From the Mac, ship `main` (now the release builds the new services' environments):

```sh
deploy/provisioning/ship-to-pi.sh            # gates on clean pushed main, runs every check, then deploys
```

   Before credentials exist, its health check reports `atlas-health: inactive` and ends "active but unhealthy". That one line is expected here; anything else isn't.

2. [ ] Start `atlas-mcp` and check it stays up:

```sh
sudo systemctl start atlas-mcp.socket atlas-mcp.service
systemctl show atlas-mcp -p ActiveState,SubState,NRestarts    # active, running, 0
```

3. [ ] Store the five `atlas-health` credentials. Type every value at a hidden prompt; never on the command line (it would land in `~/.bash_history`). `store-credential.sh` refuses an empty value and refuses to overwrite; to redo one, see [rotate-credentials.md](rotate-credentials.md).

```sh
S=~/atlas-deploy/provisioning/store-credential.sh

# Hevy personal API key: prompts "secret for atlas-health/hevy-api-key:"
sudo $S atlas-health hevy-api-key

# Withings and Oura OAuth clients: the shell builds the JSON from two hidden prompts
read -rsp 'Withings client_id: ' ID; echo; read -rsp 'Withings client_secret: ' SEC; echo
printf '{"client_id":"%s","client_secret":"%s"}' "$ID" "$SEC" | sudo $S atlas-health withings-oauth-client; unset ID SEC
read -rsp 'Oura client_id: ' ID; echo; read -rsp 'Oura client_secret: ' SEC; echo
printf '{"client_id":"%s","client_secret":"%s"}' "$ID" "$SEC" | sudo $S atlas-health oura-oauth-client; unset ID SEC

# Refresh-token placeholders, so the unit can start; the real tokens come from HUD Reconnect (C4)
printf '%s' pending-hud-reauth | sudo $S atlas-health withings-refresh-token
printf '%s' pending-hud-reauth | sudo $S atlas-health oura-refresh-token
```

   Check each one without printing it: [rotate-credentials.md](rotate-credentials.md#check-a-credential-without-showing-it). A length of 0 means it went in empty.

4. [ ] Run provisioning again (same line as C1 step 3, without `--dry-run`): it now enables `atlas-health`. Then start it and restart `atlas-ui` so the HUD picks up the health socket:

```sh
sudo systemctl start atlas-health.socket atlas-health.service
sudo systemctl restart atlas-ui
systemctl show atlas-health -p ActiveState,SubState,NRestarts     # active, running, 0
sudo journalctl -u atlas-health --since -5min --no-pager | tail
```

   Until C4, the log shows `withings refresh/fetch failed` and `oura refresh/fetch failed`: the placeholders. Hevy has no such warning.

5. [ ] `sudo ~/atlas-deploy/provisioning/pi-verify.sh` ends with `all checks passed`, and a final `deploy/provisioning/ship-to-pi.sh status` from the Mac shows every service `ok`.

6. [ ] After C3 and C4: **A2** — overlay back on; reboot; confirm overlay + services still active.

### C3. Verify weather / search / Hevy

From the HUD (typed is fine):

- [x] Ask for home weather → should use MCP/panels path (structured reply, not a hang).
- [ ] Ask something that should enqueue search/research → get a queued task id / research progress later.
- [x] Ask about last workout / Hevy → figures once the health refresh loop has run (~up to 30 min, or restart `atlas-health` once to force a loop):

```sh
sudo systemctl restart atlas-health
journalctl -u atlas-health -n 40 --no-pager   # should NOT print keys or tokens
```

Memory (first deploy that carries it; main ≥ `a3bf5ad`). Use a harmless test fact, nothing private:

- [ ] Say or type "remember that my test colour is teal" → confirmed without waiting for the model.
- [ ] `sudo systemctl restart atlas-core`, then "what do you remember" → the test fact is still listed (file store at `/var/lib/atlas/core/memory.sqlite3`).
- [ ] Settings → Memory lists the row; forget it there; the list empties.
- [ ] Episode notes stay off unless you turn them on in that tab.

### C4. Withings / Oura HUD reconnect

On a **can_approve** device:

1. [ ] Settings → **Reconnect Withings…** (or Oura).
2. [ ] Open the consent page from the dialog (pattern-checked URL only).
3. [ ] Approve scopes (read daily / metrics only).
4. [ ] Browser lands on your registered `https://` callback address. It may not load; that's expected.
5. [ ] Copy that address → paste into the dialog → PIN → Finish.
6. [ ] Repeat for the other vendor.
7. [ ] Ask ATLAS for weight / readiness / sleep scores after the next health refresh.

If start says OAuth client not configured: client creds missing or unit not seeing `$CREDENTIALS_DIRECTORY`.

`redirect_uri_mismatch` (or Oura's equivalent): the `redirect_uri` in that vendor's client JSON is missing or differs from the one in its dashboard ([rotate-credentials.md](rotate-credentials.md#the-callback-address-redirect-uri)).

### C5. Logs hygiene

```sh
journalctl -u atlas-health -u atlas-mcp -u atlas-ui -n 100 --no-pager | less
```

- [ ] No API keys, client secrets, or refresh tokens in the log.

**R2 done when:** both units active; weather + search enqueue work; Hevy figures work; Withings/Oura reconnect once each; logs clean.

---

## Part D — R3 Phase 5/6 closeout

Goal: prove overnight research and real writes on the Pi.

### D1. Overnight research (7 nights)

Prereqs: R1 wake path OK; `atlas-research` + `atlas-search` active.

```sh
systemctl is-active atlas-research atlas-search atlas-core
```

- [ ] From HUD chat: propose a schedule (“research X every day” / every ≥ 60 minutes).
- [ ] Approve + PIN → schedule installed.
- [ ] Desktop: Fast Startup off; NIC wake enabled; LM Studio + hostd start when the machine is up ([research-dev.md](research-dev.md)).
- [ ] For **7 consecutive nights**, check morning:
  - Digest panel has overnight notes (layouts include `digest` by default).
  - Or journal / research status shows the run.
  - If wake fails: `WAKE_FAILED` / digest entry as designed — still count the night and note it.
- [ ] Write a one-line Results note in HANDOFF when the week finishes.

### D2. Write path (email.send / discord.post)

Maintenance window (**A1** overlay off):

1. [ ] Store executor send/poster credentials with `store-credential.sh` (names from services.md §4 — never into chat). Details: [phase6-dev.md](phase6-dev.md), [ui-on-pi.md](ui-on-pi.md).
2. [ ] Create `/etc/atlas/allowlists.json` with your real allowlisted recipients/channels (format from phase6 / services docs). Root-owned, mode `600`.
3. [ ] Restart executor/core as needed; **A2** overlay on.
4. [ ] From HUD: propose a harmless `email.send` and `discord.post` → Approve + PIN → confirm delivery.
5. [ ] Start supervised trial (plain persona); keep approvals human-only.

### D3. Typed speak-replies (only if broken)

- [x] Settings → Speak typed replies on.
- [x] Click/tap the page once (AudioContext unlock).
- [x] Type a short question → expect spoken reply.
- [ ] If silent: [voice-dev.md](voice-dev.md); check atlas-ui armed a speaker for this device.

**R3 done when:** 7 overnight nights recorded; email + Discord write once each with Approve+PIN; digest shows overnight notes.

---

## Part E — Later (R4 hardware)

Do not block on these:

| Item | When |
|---|---|
| USB backup + `gen-backup-key.sh` | Two drives ready — [backup.md](backup.md) |
| Kiosk | Display attached — leave `feat/kiosk` |
| RTC battery | Hardware fit (P2) |
| Room mic / wake word | Explicit later (ADR 0003) |

---

## Cheat sheet

| Action | Where |
|---|---|
| Overlay off/on | Part A |
| Deploy release | Mac `ship-to-pi.sh` / `deploy.sh` |
| Provision users/units | Pi `provision-pi.sh` (overlay off) |
| Store secret | `printf '%s' '…' \| sudo store-credential.sh SERVICE NAME` |
| Health reconnect | HUD Settings → Reconnect Withings/Oura |
| Health / MCP logs | `journalctl -u atlas-health -u atlas-mcp -n 80` |
| Roadmap overview | [ROADMAP.md](../ROADMAP.md) |

## New-chat prompt

```text
Read HANDOFF.md, docs/ROADMAP.md, and docs/runbooks/forward-ops-guide.md.
Continue from the first unchecked step in the forward-ops guide (R1 → R2 → R3).
Never ask me to paste API keys into chat — store creds only on the Pi console.
```
