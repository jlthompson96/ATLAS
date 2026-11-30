# Proposal: every holding in the Portfolio panel's data, for a full holdings view

- **Date:** 2026-11-30
- **Author:** Claude Code session with the owner (first real import on the Mac)
- **Contract:** `contracts/events.v1.schema.json` (1.4.0 on the branch `feat/hud-csv-import`)
- **Bump:** MINOR, to **1.5.0** (one new optional field; nothing existing changes)
- **Status:** Approved by the owner 2026-11-30 (not on the kiosk; prices on the normal schedule), applied in events.v1 1.5.0

## What

`PortfolioData` (unlocked shape) gains an optional `holdings` array: one row per symbol, aggregated across accounts, largest value first, at most 100.

| Field | Type | Notes |
|---|---|---|
| `symbol` | `Symbol` | Cash is one `CASH` row. |
| `kind` | `"equity" \| "fund" \| "cash"` | |
| `quantity` | `Decimal` | Shares (cash: dollars). |
| `price` | `Decimal` | The price used for `value`. |
| `priced` | `"live" \| "export" \| "cost"` | Where `price` came from: a market quote; the export's last price (funds' NAV, or equities before the first quote); your average cost (a simple holdings list before the first quote). |
| `value` | `Decimal` | |
| `weight_pct` | `Pct` | Of the total value. |
| `day_change` | `Decimal` | |
| `day_change_pct` | `SignedPct` | |
| `cost_basis` | `Decimal`, optional | Absent when the file gave none (and for cash). |
| `gain` | `Decimal`, optional | `value − cost_basis`. |
| `gain_pct` | `SignedPct`, optional | |

All figures are computed in atlas-market with `Decimal`, as for the rest of the panel (§2.16).

**Privacy:**

- The panel is `secret`; in privacy mode atlas-ui already sends the redacted shape (`PortfolioRedacted`: day change in % only), which has no `holdings`.
- **Never to the kiosk** (owner's decision): atlas-ui removes `holdings` from every copy of the Portfolio panel it sends to a `kiosk` device, in privacy mode or not. The kiosk keeps showing the total and top movers as today.
- Like the rest of the panel, the rows travel atlas-market → `core.sock` `panel.publish` → atlas-core's event hub (memory only) → atlas-ui. atlas-core never puts panels into a model prompt; its `get_portfolio` tool keeps using `portfolio.figures`, which has no quantities.

**Prices on the normal schedule** (owner's decision): an import doesn't trigger an extra market round; new holdings are priced at the next scheduled one, and `priced` shows it.

## Why

- The panel shows the total and the top 5 movers. With a real portfolio you want every position: what you hold, what it's worth, gain or loss on each.
- The `priced` flag answers "why isn't my gain moving?": before the first market round after an import, positions are valued at the export price or your average cost, and the HUD can say so.

## HUD (code, not contract)

- Portfolio panel: a **View all** button (unlocked, not redacted) opens a full-screen dialog: a table of every holding (symbol, quantity, price, value, weight, day change $ and %, cost basis, gain $ and %), sortable by any column, with a totals row; rows priced at cost or export are marked ("at cost", "export price").
- The dialog closes when privacy mode turns on (the data stops arriving anyway).

## Alternatives considered

- **A separate `portfolio.holdings` event on request:** less data per market round, but a second path, a new client message, and its own privacy and kiosk rules. A positions table is a few KB every 30 minutes. Rejected.
- **Raise `top_movers` to 100:** the field means "movers", sorted by move; reusing it would confuse both. Rejected.

## Who is affected

| Component | Change |
|---|---|
| atlas-market | `valuation()` adds `holdings` (the per-symbol rows `figures()` already builds, plus quantity, price, priced, day change and gain in dollars). |
| atlas-ui | Removes `holdings` for kiosk devices (snapshot and live `panel.update`). Privacy redaction already drops it. |
| HUD | Types regenerated; View all dialog. |
| Mock | `portfolio_unlocked` fixture gains a few rows. |
| Tests | Contract (new field, privacy redaction has none), valuation, HUD dialog. |

## Migration

None: optional field. A 1.4.0 HUD ignores it.
