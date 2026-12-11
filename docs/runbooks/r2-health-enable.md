# Runbook: R2 enable atlas-mcp + atlas-health

Short checklist. **Do it from the full walkthrough:** [forward-ops-guide.md](forward-ops-guide.md) Part C, which has every command. Never paste API keys into a chat, a commit or a command line.

Order matters (learned 2026-12-10):

1. **Overlay off** (guide A1).
2. **Refresh `~/atlas-deploy`** on the Pi from `main` (`COPYFILE_DISABLE=1`, delete any `._*` files). Releases don't contain the provisioning scripts or unit files.
3. **Provision** from `~/atlas-deploy/provisioning` with `ATLAS_ADMIN_USER`, `ATLAS_LAN_CIDR`, `ATLAS_LAN_BROADCAST` and `ATLAS_LAN_PREFIX6` set; `--dry-run` first. This adds `atlas-mcp` / `atlas-health` to `/etc/atlas/services.conf`, creates their users and units, and opens egress ports 3137/3138.
4. **Ship `main`** (`ship-to-pi.sh`) *after* provisioning, so the release builds `venv/atlas-mcp` and `venv/atlas-health`. Shipped before, `atlas-mcp` crash-loops on a missing interpreter.
5. **Start `atlas-mcp`**.
6. **Store the five `atlas-health` credentials** at hidden prompts (`hevy-api-key`, `withings-oauth-client`, `oura-oauth-client`, and the two `*-refresh-token` placeholders). Format and checks: [rotate-credentials.md](rotate-credentials.md).
7. **Provision again**, which enables `atlas-health`; start it; restart `atlas-ui`.
8. `pi-verify.sh` passes; `ship-to-pi.sh status` shows every service `ok`.
9. **Verify** from the HUD (guide C3), **reconnect** Withings and Oura (C4), then **overlay on** (A2).

`/etc/atlas/weather.json` already exists when `atlas-panels` runs; create it only if it's missing.

## Done when

`atlas-mcp` and `atlas-health` active with no restarts; weather, search and the three health tools answer; no secrets in the logs; overlay back on.
