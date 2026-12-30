# Runbook: system health dashboard and Discord alerts

Source: proposal `contracts/proposals/2026-12-30-system-health.md`. Never paste tokens or your real Discord user ID into a chat, an issue, or the repository.

## What this is

Settings → Health shows Pi counters, store sizes, desktop power, hostd, WireGuard, LM Studio (rolling latency from real turns), job failures, Discord channel status, and recent incidents.

The kiosk sees a reduced read-only snapshot. Changing alert settings needs the PIN and a remote device.

## Alerts

When a check stays broken (hostd unreachable while the desktop is expected up, WireGuard down, LM Studio failing, a job given up, disk low, Pi overheating), ATLAS sends one Discord DM to the allowlisted owner. It sends another when that check recovers.

Alerts are informational. They never wake the desktop, approve anything, or change settings. They are on by default only when the Discord owner channel is configured (`docs/runbooks/discord-channel.md`).

Debounce is two samples (about a minute), except a given-up job, which is immediate. At most 6 DMs an hour.

## Checks that never wake the desktop

The collector reads local counters and the last `host.status`. It does not call hostd or LM Studio. A sleeping desktop with a stale handshake is healthy. Latency is recorded from real turns only.

## Mac

The mock server and the default dev server keep health settings and incidents in RAM. Mock PIN `0000`.

```sh
cd backend
.venv/bin/python -m atlas.ui_server.mock
```

Then open the HUD, Settings → Health.
