# Proposal: a socket from atlas-ui to atlas-market, so the HUD can unlock the portfolio

- **Date:** 2026-11-29
- **Author:** Claude Code session with the owner (Phase 4 start: portfolio first, on the Mac)
- **Contract:** `contracts/services.md` (now 1.6.0)
- **Bump:** MINOR, to **1.7.0** (one new listener; nothing existing changes)
- **Status:** Approved by the owner 2026-11-29, applied in services.md 1.7.0. **Errata 2026-12-10 (events.v1 1.14.1):** the "unless allowed" kiosk exception below was never implemented. A kiosk is always `FORBIDDEN_DEVICE` for portfolio unlock.

## What

New row in §2, Listeners, and in the socket group table:

| Listener | Bound to | Who connects | Notes |
|---|---|---|---|
| `atlas-market` socket | `/run/atlas/market.sock` | `atlas-ui` only | Newline JSON; peer identity from `SO_PEERCRED`. `portfolio.unlock` (the passphrase, answered `ok` / `BAD_PASSPHRASE` / `RATE_LIMITED`). Later: the HUD's CSV import. The passphrase and the derived key never leave atlas-market's memory and are never logged. |

| Socket | Group | Members |
|---|---|---|
| `market.sock` | `atlas-ui` | `atlas-ui` only |

Plus a socket unit `deploy/systemd/atlas-market.socket` (owner `atlas-market`, group `atlas-ui`, mode 0660), like `voice.sock`.

## Why

D21 puts the portfolio key in atlas-market's RAM, derived from a passphrase you type in the HUD (`portfolio.unlock`, already in events.v1). Today the only path out of atlas-ui is `core.sock`, and atlas-market is a client of core, not a server. So the passphrase has no way to reach the one process that should hold it.

## Alternatives considered

- **Through atlas-core** (atlas-ui → core → atlas-market): core would need its own socket to atlas-market, and the passphrase would pass through the process that runs the LLM-facing orchestrator. The plan says it is never sent to an LLM; keeping it out of core altogether is the stronger form of that. Rejected.
- **atlas-market polls core for pending unlocks:** core would have to hold the passphrase until collected. Rejected for the same reason.
- **Unlock from a terminal only** (no HUD path): works for setup, but D21 says the passphrase is entered in the HUD after each reboot, and the Pi has no display. Kept as the setup path (`init`, import), not as the unlock path.

## What else changes (code, not contract)

- **atlas-core:** `PEER_PANELS["atlas-market"]` gains `portfolio` at sensitivity `secret`. atlas-market publishes the Portfolio panel through `panel.publish` like the Markets panel. atlas-ui already redacts `portfolio` per device in privacy mode (amounts hidden, day change in % only, §4.6).
- **atlas-ui:** `portfolio.unlock` (kiosk still refused unless allowed, §4.5) goes to `market.sock` instead of answering `NOT_AVAILABLE`.
- **atlas-market:** the portfolio vault (AES-256-GCM, Argon2id key from the passphrase, §2.16), the Fidelity positions import (terminal command for now; the HUD upload is a later events.v1 proposal), valuation in `Decimal`, its own unlock rate limit.

## Who is affected

| Component | Change |
|---|---|
| atlas-market | New listener. |
| atlas-ui | One new client connection. |
| nftables, egress | None (a Unix socket). |
| Provisioning | The socket unit is installed with the others once atlas-market is deployed. |
| Tests | `test_socket_units_match_services_md` gains `market.sock`. |

## Migration

None.
