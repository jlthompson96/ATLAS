# Proposal: a read-only audit status for the HUD's Egress / audit panel

**Date:** 2026-12-07
**Target:** `contracts/services.md` §2 (the `atlas-audit` socket row). **Bump:** MINOR (1.10.0 → 1.11.0): two new operations, nothing removed or changed.
**Not changed:** events.v1 (`EgressAuditData`, the alert codes `AUDIT_CHAIN_BROKEN` and `EGRESS_DOWN` already exist), audit-record.v1 (the `system` events `chain_verified` and `chain_broken` already exist, pinned to `atlas-audit`), sockets, groups, units.
**Affected:** `atlas-audit` and `atlas-egress` (both security-critical: reviewer agent required), `atlas-core`.
**Status:** Approved by the owner 2026-12-07, as written. Applied in services.md 1.11.0. The open questions keep the proposal's defaults until the Pi is measured: hourly full `verify_dir` (`--verify-every 3600`), and `heartbeat` carries no payload.

## Why

The HUD's Egress / audit panel (`egress_audit`, events.v1) has never shown anything on the Pi: no service publishes it, so it stays on "Waiting for audit status." Only the mock server sent it. The second half of PT-13 ("the UI audit panel shows ✗", PLAN.md §8) is still open for the same reason (docs/runbooks/pi-verification.md).

The Mac dev server now publishes it from its own JSONL chains (`atlas.core.auditing.jsonl_status`, `atlas.core.audit_panel.AuditPanelPoller`, branch `feat/egress-audit-panel`). The Pi can't do the same, for two reasons:

- Only `atlas-audit` can read the chain. `admin` and `atlas-egress` can't read a segment (pi-verification.md), and that should stay so.
- `audit.sock` only accepts writes: `append` for every client, `outcome_unknown` for `atlas-core` and `atlas-executor`. The second is in `atlas/audit/server.py` but missing from the services.md row; this proposal writes both down.

## What

### 1. `audit.sock` operation `status` (atlas-core only)

Request `{"op": "status"}`. Any other peer gets `FORBIDDEN`, as `outcome_unknown` does.

```json
{"ok": true, "chain": "ok", "records_24h": 412, "egress_allowed_24h": 37, "egress_blocked_24h": 2,
 "last_verified_at": 1796000000000, "last_checkpoint_at": 1795999000000, "egress_seen_at": 1796000050000}
```

- `chain`: `ok` or `broken` from the last full `verify_dir` that `atlas-audit` ran on its own data with its own public key. `unverified` until the first run finishes, or when the last run could not read the data (an I/O error, not a failed check).
- `records_24h`, `egress_allowed_24h`, `egress_blocked_24h`: records whose server-assigned `ts` falls in the last 24 h, and the egress decisions among them (`atlas.audit.status.tally_one`). A `DENIALS_SUPPRESSED` aggregate counts as the N in its `suppressed-N` `task_id` until the `count` field from proposal 2026-11-17 §2 replaces that.
- `last_verified_at`, `last_checkpoint_at`: epoch ms. Each is left out while it has no value.
- `egress_seen_at`: the last `heartbeat` from `atlas-egress` (§2). Left out if there has been none since `atlas-audit` started.

The reply is counts and timestamps only: no record content, hashes, sequence numbers or actors (D7). It is the same information the panel shows, and the panel is `public` and stays visible in privacy mode.

**How atlas-audit answers.** `status` answers from memory and never starts a verification, so a client can't make `atlas-audit` do expensive work.

- **Counts:** 1440 one-minute buckets, updated in `_commit` on every append. They are seeded at start from the segments that overlap the last 24 h, streamed in the same pass as `_recover`.
- **Verification:** `verify_dir` in a worker thread, outside the append lock (the same pattern as `outcome_unknown`), once at start and then every hour (`--verify-every`, default 3600 s). Only one runs at a time.
- **Records:** on a change from ok to broken, `atlas-audit` appends `system` `chain_broken` (durable). A run that comes back ok after a broken one appends `chain_verified`. An unchanged result writes nothing, which keeps microSD writes within the §3.5 budget.

### 2. `audit.sock` operation `heartbeat` (atlas-egress only)

Request `{"op": "heartbeat"}`. Reply `{"ok": true}`. Any other peer gets `FORBIDDEN`.

`atlas-egress` sends it once all of its CONNECT listeners are bound, then every 30 s, over its existing `AuditClient` connection. `atlas-audit` only keeps the time in memory: no record, no write, no fsync. Heartbeats aren't charged to the append token bucket. More than one every 5 s from the same actor gets `RATE_LIMITED`.

### 3. atlas-core publishes the panel

`atlas-core` already connects to `audit.sock`. It calls `status` every 60 s through the `AuditPanelPoller` the Mac already uses, and emits `panel.update` `egress_audit` on its own hub. No peer publishes the panel, so `PEER_PANELS` does not change.

- `proxy` is `up` when `egress_seen_at` is within the last 90 s, otherwise `down`. A change from up to down raises `EGRESS_DOWN` (warn) once.
- A change to `broken` raises `AUDIT_CHAIN_BROKEN` (critical) once. The Mac dev server already does this.
- If `audit.sock` can't be reached or gives a bad reply, the last payload is sent again with `stale_since` set. Without a last payload, the panel says `chain: unverified`, `proxy: down`, with zero counts.

### services.md text (§2, the `atlas-audit` socket row)

> `actor` is taken from `SO_PEERCRED`, never from the record body. Operations: `append` (every client), `outcome_unknown` (`atlas-core` and `atlas-executor`), `status` (`atlas-core`: chain state from atlas-audit's own periodic verification, 24 h record and egress counts, last verify, checkpoint and egress-heartbeat times; counts and timestamps only, never record content), `heartbeat` (`atlas-egress`: kept in memory, never written). Any other operation, or a peer not listed for it, gets `FORBIDDEN` or `BAD_REQUEST`.

## Alternatives considered for proxy up/down

- **Count open `audit.sock` connections from `atlas-egress`.** `AuditClient` connects only when it first sends a record, and the server drops a connection after 300 s idle. A quiet proxy would show as down.
- **atlas-core probes the proxy port.** nftables lets only each port's own caller connect to it (§2). Giving `atlas-core` a port would add an egress path to the most privileged service.
- **systemd unit state.** `atlas-core` has no D-Bus or polkit access, and adding it would weaken the sandbox for a status light.

## Security notes

- The new read path returns aggregates the HUD already shows. It doesn't widen who can read records.
- Self-verification has limits, and the panel shouldn't claim more than it checks. "CHAIN ✓ VERIFIED" means that the segments on disk match their hashes, their signed checkpoints and the sidecar. It does not rule out a rollback to a genuine earlier state, or a chain rewritten by someone who holds the checkpoint key. Only the off-box `--expect-head` rules those out (docs/runbooks/audit.md, known issue G1). The panel's PT-13 job is to show a broken chain as ✗, and this proposal does that.
- Only the `atlas-egress` Unix user can send `heartbeat` (`SO_PEERCRED`). A compromised `atlas-egress` could claim to be up, but it is the proxy, so the claim gives it nothing.

## Open questions for the owner

1. **Verify cadence.** A full `verify_dir` costs about 18 µs per record on the Mac (verify.py docstring). With a year of retention, that could be tens of seconds of CPU on the Pi every hour. Measure it on the Pi before choosing the default, or check only new records hourly and run a full pass once a day.
2. Should `heartbeat` also carry the proxy's own self-check result (listeners bound and the allowlist loaded), or is "process alive and listening" enough?
