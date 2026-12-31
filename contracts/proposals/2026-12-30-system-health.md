# Proposal: a system health dashboard and Discord break/recover alerts

- **Date:** 2026-12-30
- **Author:** Cursor cloud agent, at the owner's request (system health dashboard with Discord alerts when something breaks).
- **Contracts:** events.v1 MINOR **1.24.0** (from 1.23.0), services.md MINOR **1.24.0** (from 1.23.0), one new `contracts/README.md` rule, new `alert` codes.
- **Bumps:** events.v1 MINOR (two client messages, one server message, all additive). services.md MINOR (`core.sock` gains `health.get` and `health.settings` for `atlas-ui`; `health-settings.json` and `health-incidents.sqlite3` in atlas-core's state directory). No new service, user, socket, port, credential, or egress host.
- **Status:** Applied in this change. The owner asked for the dashboard, the alerts, and the contract bump together. Review is the pull request.

## Why

The HUD already shows Pi counters and the desktop badges (`host.status`, System and Core host panels). That is not enough to see store sizes, WireGuard handshake age, rolling LM Studio latency from real turns, given-up jobs, Discord channel status, or a short incident history. Joey also asked for one Discord DM when something goes from healthy to broken, and another when it recovers.

Health checks must not wake the desktop or start LM Studio. Latency comes from real turns. Conversation content never enters health data or alerts.

## HUD

Settings → Health.

- Remote devices see the full snapshot and can change alert settings with the PIN.
- The kiosk may call `health.get` and receives a reduced snapshot (`reduced: true`): overall state, Pi CPU/RAM/temp/uptime, desktop power, tunnel interface, LM Studio service, and job failure counts. No store sizes, job ids, Discord details, incident messages, or settings.
- `health.get` is allowed in privacy mode: the snapshot has no conversation content.
- `health.settings` is remote only (`FORBIDDEN_DEVICE` on the kiosk), allowed in privacy mode (it shows no text), and needs a step-up token spent once.

## Snapshot

`health.listed` goes to the asking device only, never in `sync.snapshot`.

Fields: `overall` (`ok` / `warn` / `bad`), `reduced`, `collected_at`, `pi`, `desktop`, `tunnel`, `llm`, `jobs`, `discord`, `incidents`, `settings`.

- Pi: uptime, CPU, memory, disk free/total, temperature when readable, store sizes under the core state directory (remote only).
- Desktop: power, hostd reachability, whether the desktop is expected up.
- Tunnel: interface up/down, last handshake when readable, last successful contact.
- LM Studio: service, loaded model, rolling p50/p95 from real turns (no probe).
- Jobs: failed and given-up counts; recent rows are id, last status, last run (no job text).
- Discord: whether the owner channel is configured, last send ok.
- Incidents: at most 20, newest first. Messages are generic.

## Checks that never wake the desktop

The collector reads local counters, the last `host.status`, the jobs store, and recorded turn latencies. When the desktop is asleep or unknown, it does not call hostd or LM Studio. A sleeping desktop with a stale handshake is healthy.

## Alerts

When a check stays broken for two samples (about 60 s): hostd unreachable while expected up, WireGuard down while expected up, LM Studio failing while expected up, a job given up, disk low, Pi overheating. One DM to the allowlisted owner. One more when it recovers.

Debounce and a rate limit (at most 6 DMs an hour, 15 minutes between repeats of the same kind) stop flaps and spam. Alerts are informational. They never wake, approve, or change settings.

`alerts_enabled` defaults on only when the Discord owner channel is configured. Changing it needs the PIN.

## Caps

- `health.get`: 30 a minute per device
- incidents kept: 50; listed: 20
- latency window: 50 real turns
- disk low: under 500 MiB free, or under 10% free
- overheat: 80 °C, or throttled

## services.md 1.24.0

On `core.sock`, `atlas-ui` may also call `health.get` and `health.settings`. No other peer. atlas-core keeps `health-settings.json` and `health-incidents.sqlite3` in its `StateDirectory` (0600). The Mac dev server and the CLI keep both in RAM. `atlas-hostd` stores none. Incident text is never conversation content; atlas-core logs kinds and counts.

## Who is affected

- atlas-ui forwards two messages and emits one. Old clients ignore `health.listed`.
- atlas-core collects the snapshot, records incidents, and may DM the owner.
- The HUD gains Settings → Health.
- The mock gains a canned snapshot.
- `atlas-hostd` is unchanged.

## Tests

Collector without desktop probes while asleep; latency from recorded turns only; debounce, recovery, and rate limit; Discord default on only when configured; kiosk reduced view; settings PIN; privacy mode; RAM-only on the default CLI/dev path; HUD list and PIN spend.
