# Runbook: R1 ops hygiene

Owner checklist from [ROADMAP.md](../ROADMAP.md) R1. **Full walkthrough:** [forward-ops-guide.md](forward-ops-guide.md) Part B. Do this before enabling `atlas-mcp` / `atlas-health`. No secrets in this file.

## 1. Restore the read-only overlay (Pi console)

If `cmdline.txt` lost `overlayroot` during a maintenance window:

```sh
# On the Pi, as admin:
grep overlayroot /boot/firmware/cmdline.txt || \
  sudo sed -i '1s/^/overlayroot=tmpfs:recurse=0 /' /boot/firmware/cmdline.txt
cat /boot/firmware/cmdline.txt   # must start with overlayroot=tmpfs:recurse=0
sudo reboot
```

After reboot:

```sh
findmnt -no FSTYPE,OPTIONS / | head -1          # expect overlay
findmnt -no FSTYPE /var/lib/atlas               # expect ext4
systemctl --failed                              # empty
sudo ~/atlas-deploy/provisioning/pi-verify.sh   # the Pi's copy of deploy/; releases don't contain it
```

Details: [pi-bringup.md](pi-bringup.md) step 11.

## 2. HUD smoke

From a paired remote browser against the Pi:

1. Open Settings → confirm voice preference; badge shows TAP TO TALK when `atlas-voice` answers.
2. Hold Space / Talk → speak a short phrase → get a reply (or typed fallback if STT returns empty).
3. Open Research trail for a recent task; Egress/audit panel shows chain/status.

## 3. Desktop firewall + host status

On the Windows desktop (repo clone):

```powershell
cd hostd\scripts
powershell -NoProfile -ExecutionPolicy Bypass -File .\desktop-firewall.ps1 -PiLanAddress <Pi LAN IP>
# Remove ATLAS-TEMP if listed; Apply only after the plan looks right:
# powershell ... -File .\desktop-firewall.ps1 -PiLanAddress <Pi LAN IP> -Apply
```

Confirm `atlas-hostd` and the per-user helper are running (`:8770` / `:8771`). If the HUD shows **HOST: UNKNOWN**, check helper sign-in task and core↔hostd logs ([core-link.md](core-link.md), [wireguard.md](wireguard.md)).

## 4. Wake spot-check

With the desktop asleep, ask ATLAS something that needs the LLM. Confirm ack within 2 s and a substantive reply within 60 s (or a clean timeout). Full B6 later.

## Done when

Overlay on; HUD voice + research + egress/audit smoke green; host status not UNKNOWN.
