# Proposal: the portfolio's value over time

- **Date:** 2026-11-30
- **Author:** Claude Code session with the owner
- **Contract:** `contracts/events.v1.schema.json` (1.5.0 on the branch `feat/portfolio-holdings`)
- **Bump:** MINOR, to **1.6.0** (one new optional field)
- **Status:** Approved by the owner 2026-11-30 (daily close; panel sparkline + chart in View all; not on the kiosk), applied in events.v1 1.6.0

## What

`PortfolioData` (unlocked shape) gains an optional `history`: the portfolio's value at each trading day's close, oldest first, at most the latest 400 points (about 19 months).

| Field | Type | Notes |
|---|---|---|
| `date` | `Date` | The trading day (US Eastern). |
| `value` | `Decimal` | Total value at that day's close. |
| `cost_basis` | `Decimal`, optional | Total cost basis of the positions that had one, so the HUD can draw gain over time. |

**Where it comes from (code, not contract):** atlas-market adds one point per trading day, after the close: on the first good market round whose quotes are from the most recent session that has closed (the after-close round, or the startup round on a weekend). It is stored **inside the encrypted portfolio file** (D21: amounts at rest are encrypted), so it is written only while the portfolio is unlocked; days it stays locked are gaps. One small encrypted rewrite a trading day (~100 bytes of growth) fits the card's budget (§3.5). A re-import keeps it.

**Privacy:** like `holdings`: absent in the redacted shape (privacy mode) and **never sent to a kiosk device** (atlas-ui removes it). It passes through atlas-core's event hub with the rest of the panel (memory only, never in a prompt).

## Why

The owner wants to track the portfolio's value over time. Daily closes are what a broker's balance history shows, and the plan already persists one close per symbol per day.

## HUD (code, not contract)

- Portfolio panel: a sparkline of the last 30 points plus today's live value.
- View all: a larger chart with 1M / 3M / 1Y / All, and the change over the chosen period.

## Alternatives considered

- **A point every market round:** a finer chart, but 13 encrypted rewrites a trading day on the Pi's card instead of 1. Owner chose daily.
- **A separate history file:** same encryption, more code; the portfolio document is small. Rejected for now (revisit past a few thousand points).
- **Rebuild history from per-symbol closes:** wrong whenever holdings changed. Rejected.

## Who is affected

| Component | Change |
|---|---|
| atlas-market | History in the vault document; one point after each close; in the panel's `valuation()`. Imports keep it. |
| atlas-ui, mock | Remove `history` for the kiosk, as for `holdings`; mock fixture gains points. |
| HUD | Types; sparkline; chart in View all. |

## Migration

None: optional field; older documents have no history.
