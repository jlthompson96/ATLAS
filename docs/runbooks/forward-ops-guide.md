# Forward ops guide (R1 → R3)

Detailed owner walkthrough for [ROADMAP.md](../ROADMAP.md) after `9debb1e` (Hevy + health reauth + mcp/health enable flags). Shorter checklists: [r1-ops-hygiene.md](r1-ops-hygiene.md), [r2-health-enable.md](r2-health-enable.md), [r3-phase56-close.md](r3-phase56-close.md).

**Rules**

- Never paste API keys, OAuth secrets, refresh tokens, PINs, or WireGuard keys into a chat, commit, or shell history as arguments. Prefer `store-credential.sh` reading **stdin**.
- Overlay on = normal day. Overlay off = maintenance window (provision, `/etc` edits, new credentials). Deploys do **not** need overlay off (releases live on `/var/lib/atlas`).
- Tick boxes as you go. If something fails, stop and fix before the next section.

---

## Before you start

| Need | Check |
|---|---|
| Mac with this repo on `main` (`9debb1e` or later) | `git log -1 --oneline` |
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

- [ ] If overlay was left off (voice/maintenance window), do **A2**.
- [ ] Run:

```sh
findmnt -no FSTYPE / | head -1
findmnt -no FSTYPE /var/lib/atlas
systemctl --failed
systemctl is-active atlas-core atlas-ui atlas-voice atlas-egress atlas-audit
```

Expect: `/` = overlay; `/var/lib/atlas` = ext4; no failed units; listed services `active`.

Optional:

```sh
sudo /var/lib/atlas/current/deploy/provisioning/pi-verify.sh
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

- [ ] Note any `ATLAS-TEMP` rules; remove them if the script lists them (follow the script’s check output).
- [ ] When the plan looks right:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\desktop-firewall.ps1 -PiLanAddress <Pi-LAN-IP> -Apply
```

- [ ] Confirm `atlas-hostd` and the per-user helper are running (ports **8770** / **8771**; Task Scheduler / services per [hostd/README.md](../../hostd/README.md)).
- [ ] In the HUD, **HOST** should not stay **UNKNOWN**. If it does: helper signed in? WireGuard up? See [core-link.md](core-link.md) and [wireguard.md](wireguard.md).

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

- [ ] Hevy Pro personal API key ready (clipboard / password manager).
- [ ] Withings developer app: `client_id` + `client_secret`.
- [ ] Oura developer app: `client_id` + `client_secret`.
- [ ] In **both** OAuth apps, register redirect URI exactly:

```text
http://127.0.0.1:8766/health/callback
```

- [ ] Know home lat/lon to ~1 decimal place (privacy rounding; fake example only in docs).

### C1. Ship latest `main` to the Pi

From the Mac (clean tree, pushed `main`):

```sh
# Preferred one-shot (gates on clean pushed main + checks):
deploy/provisioning/ship-to-pi.sh
# Or: deploy/provisioning/deploy.sh
```

- [ ] Deploy succeeds; HUD still loads after activate.
- [ ] Confirm release includes health/mcp units (post-`9debb1e`).

### C2. Maintenance window: overlay off → provision → config → creds

1. [ ] **A1** — overlay off; reboot; `/` is ext4.
2. [ ] Provision (creates users, installs units, updates nftables for **3137/3138**):

```sh
# Path may be release or your deploy copy; adjust if you use ~/atlas-deploy:
sudo /var/lib/atlas/current/deploy/provisioning/provision-pi.sh
```

Expect notes that services enable only when every `LoadCredentialEncrypted` file for that unit exists.

3. [ ] Weather config (real coords; example shape only):

```sh
sudo install -d -m 755 /etc/atlas
# Edit with your rounded lat/lon/timezone — do not commit this file:
sudo nano /etc/atlas/weather.json
```

Shape:

```json
{"latitude": 40.7, "longitude": -74.0, "timezone": "America/New_York"}
```

```sh
sudo chmod 644 /etc/atlas/weather.json
```

4. [ ] Store credentials (**stdin only**; replace placeholders with real values locally):

```sh
STORE=/var/lib/atlas/current/deploy/provisioning/store-credential.sh
# If that path is missing, use your usual ~/atlas-deploy/provisioning/store-credential.sh

# Hevy (plain string)
printf '%s' 'PASTE_HEVY_KEY_HERE' | sudo "$STORE" atlas-health hevy-api-key

# Withings / Oura OAuth clients (JSON, one line)
printf '%s' '{"client_id":"…","client_secret":"…"}' | sudo "$STORE" atlas-health withings-oauth-client
printf '%s' '{"client_id":"…","client_secret":"…"}' | sudo "$STORE" atlas-health oura-oauth-client
```

`store-credential.sh` refuses overwrite and an empty secret; to change a key later, follow [rotate-credentials.md](rotate-credentials.md) (after a theft, start with [theft.md](theft.md)).

**Important:** `atlas-health.service` loads **all five** credentials (`withings-oauth-client`, `withings-refresh-token`, `oura-oauth-client`, `oura-refresh-token`, `hevy-api-key`). Until Withings/Oura refresh tokens exist, either:

- seed temporary refresh-token creds after first HUD reconnect, or  
- after first successful HUD reauth, tokens also land under the health StateDirectory — but the **unit still needs the systemd-cred files** present to start.

Practical path for first boot:

```sh
# Placeholder refresh tokens so LoadCredential can start the unit.
# Replace immediately via HUD Reconnect (or re-store real refresh tokens).
printf '%s' 'pending-hud-reauth' | sudo "$STORE" atlas-health withings-refresh-token
printf '%s' 'pending-hud-reauth' | sudo "$STORE" atlas-health oura-refresh-token
```

Then finish real grants in **C4** (HUD paste). After a good finish, re-store the real refresh tokens from the vendor if you rely on the systemd-cred seed (StateDirectory copy is preferred after reauth).

5. [ ] Enable units (services.conf already has `yes` on main):

```sh
sudo systemctl enable --now atlas-mcp.socket atlas-mcp.service
sudo systemctl enable --now atlas-health.socket atlas-health.service
systemctl is-active atlas-mcp atlas-health
systemctl status atlas-mcp atlas-health --no-pager
```

If inactive/failed: `journalctl -u atlas-health -u atlas-mcp -n 100 --no-pager` — common cause: missing `.cred` file for a LoadCredential line.

6. [ ] Restart atlas-ui so it picks up `ATLAS_UI_HEALTH_SOCKET` (unit already sets it on current main):

```sh
sudo systemctl restart atlas-ui
systemctl is-active atlas-ui
```

7. [ ] **A2** — overlay back on; reboot; confirm overlay + services still active.

### C3. Verify weather / search / Hevy

From the HUD (typed is fine):

- [ ] Ask for home weather → should use MCP/panels path (structured reply, not a hang).
- [ ] Ask something that should enqueue search/research → get a queued task id / research progress later.
- [ ] Ask about last workout / Hevy → figures once the health refresh loop has run (~up to 30 min, or restart `atlas-health` once to force a loop):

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
4. [ ] Browser lands on `http://127.0.0.1:8766/...` (won’t load — expected).
5. [ ] Copy that address → paste into the dialog → PIN → Finish.
6. [ ] Repeat for the other vendor.
7. [ ] Ask ATLAS for weight / readiness / sleep scores after the next health refresh.

If start says OAuth client not configured: client creds missing or unit not seeing `$CREDENTIALS_DIRECTORY`.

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

- [ ] Settings → Speak typed replies on.
- [ ] Click/tap the page once (AudioContext unlock).
- [ ] Type a short question → expect spoken reply.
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
