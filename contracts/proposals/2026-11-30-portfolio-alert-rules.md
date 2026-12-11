# Proposal: alert rules from the HUD, import preview totals, market.sock row

- **Date:** 2026-11-30
- **Author:** Claude Code session with the owner (Phase 4, portfolio on the Mac)
- **Contracts:** `contracts/events.v1.schema.json` (now 1.6.0), `contracts/services.md` (now 1.7.1), the code catalogue and "Portfolio" notes in `contracts/README.md`
- **Bumps:** events.v1 MINOR to **1.7.0** (one new client message, two new optional fields, all additive); services.md PATCH to **1.7.2** (the `market.sock` row lists every operation and code it answers; no new listener)
- **Status:** Approved by the owner 2026-11-30, applied in events.v1 1.7.0 and services.md 1.7.2. Owner decisions taken 2026-11-30: no PIN for rule changes; "and N more" totals rather than bigger caps. **Errata 2026-12-10 (events.v1 1.14.1):** the "unless allowed" kiosk exception below was never implemented. A kiosk is always `FORBIDDEN_DEVICE` for alert-rule changes.

## What

### 1. Alert rules from the HUD (events.v1 1.7.0)

Alert rules (PLAN §2.16; `model.AlertRules`, kept inside the encrypted portfolio file) can only be changed with the terminal command today, and a change made while atlas-market runs is overwritten at the next save. This lets the Portfolio panel show and change them, and applies a change at once.

**`PortfolioData.alert_rules`** (optional, unlocked shape only):

```json
{
  "move_pct": "5" | null,
  "rules": [{"rule_id": "r3", "symbol": "NVDA", "kind": "move" | "above" | "below", "value": "3"}]
}
```

- `move_pct`: the default rule for every stock and ETF you hold, as a `Decimal`; `null`: off.
- `rules` ≤ 50 (`MAX_RULES`); `rule_id` pattern `^r[1-9][0-9]{0,5}$`; `symbol` is `Symbol`; `value` is a `Decimal` (a percentage for `move`, a price for `above`/`below`).
- Like `holdings` and `history`: **never sent to a `kiosk` device** (atlas-ui removes it), and absent from the redacted shape (privacy mode), because a rule on a symbol you hold says what you hold.

**Client → server: `portfolio.alert_rule`**, one change per message, answered by `request.result`. After an `ok`, the Portfolio panel republishes with the new `alert_rules`.

| `change` | Other fields | Effect |
|---|---|---|
| `add` | `symbol: Symbol`, `kind: "move" \| "above" \| "below"`, `value: Decimal` | Adds a rule with the next free id. `move`: 0 < value ≤ 100 (%). `above`/`below`: 0 < value < 10⁹. A symbol you don't hold is allowed (an index, a watchlist name) and is added to the market request set first, as the terminal command does (D22: symbols only, never removed, unlabelled among the decoys). |
| `remove` | `rule_id` | Removes that rule. |
| `default` | `move_pct: Decimal \| null` | Sets the default for every holding (0 < value ≤ 100), or turns it off. |

**Who may change rules:** a device with `can_unlock_portfolio` (`FORBIDDEN_DEVICE` otherwise, so not the kiosk unless allowed, §4.5), not in privacy mode (`PRIVACY_MODE`), while the portfolio is unlocked (`PORTFOLIO_LOCKED`). **No step-up PIN** (owner, 2026-11-30): rules only decide which alerts appear; they cannot move money, change holdings or reach outside ATLAS. At most 30 changes in 10 minutes (`RATE_LIMITED`), since each change rewrites the encrypted file on the card.

**Codes** (catalogue, `request.result`): new `RULE_INVALID` (out of range, too many rules, or a symbol the request set refuses; `message` names the field, never a value) and `UNKNOWN_RULE` (no rule with that id). Reused: `FORBIDDEN_DEVICE`, `PRIVACY_MODE`, `PORTFOLIO_LOCKED`, `RATE_LIMITED`, `NOT_AVAILABLE` (atlas-market unreachable, or the file or request set couldn't be written; nothing changed).

### 2. Import preview totals (events.v1 1.7.0)

`portfolio.preview` carries at most 300 `changes` and 50 `skipped`. Beyond that the rest are dropped without a word, so you could save an import whose largest changes you never saw.

- New optional fields `changes_total` and `skipped_total` (integers ≥ 0): the counts before the lists were cut. atlas-market always sends both from 1.7.0 on.
- The HUD shows "and N more changes" / "and N more skipped rows" under a list when the total is larger than the list. The caps stay where they are.

### 3. services.md 1.7.2: the `market.sock` row

The row names the operations and unlock codes of 1.7.0/1.7.1 but has drifted from the code (review N8 of feat/portfolio). The Notes become:

- Operations: `portfolio.unlock`, `portfolio.import.preview`, `portfolio.import.save`, `portfolio.import.discard`, `portfolio.alert_rule` (new), and `ping` (health check, no payload, answers `ok`).
- Answers: `{"ok": true, ...}` or `{"ok": false, "code": ..., "message"?: ...}` with codes `BAD_PASSPHRASE`, `RATE_LIMITED`, `NOT_AVAILABLE`, `PORTFOLIO_LOCKED`, `IMPORT_INVALID`, `UNKNOWN_IMPORT`, `RULE_INVALID`, `UNKNOWN_RULE`, and `INVALID_MESSAGE` for any request that isn't one of the above, too long, or malformed.
- Unchanged: the passphrase, the derived key and the CSV text stay in atlas-market's memory and are never logged (D21).

## Why

- The Pi has no terminal you'd use day to day; the HUD is how rules get changed there.
- A change takes effect immediately and can't be lost to a later save, which fixes a known gap in docs/runbooks/portfolio-dev.md.
- Silent truncation in a confirmation screen defeats the confirmation.

## Security notes

- **Never through atlas-core.** atlas-ui forwards `portfolio.alert_rule` to `market.sock` like an import; core and the model never see the rules. Alert *messages* still reach core as today (percentages and public prices only, D23).
- **No PIN, but bounded.** A paired, unlocked remote device can add, remove or turn off rules. The worst outcomes are a silenced alert (the panel shows the rules, including "default off") or up to 50 extra symbols in the request set. Rule count and request-set size are capped in code, and so is the rate.
- **Validation in atlas-market**, not only in the schema: `model.AlertRule` and `AlertRules` (bounded Decimals, symbol pattern, unique ids, `MAX_RULES`), and the saved document must load again before it is written (review B1 of the alerts).
- **Order of writes:** the request set first, then the vault (review S2 of the alerts), so a rule is never saved for a symbol that isn't requested.
- **Logging:** atlas-market logs the change kind and rule count only, never the symbol or value.
- **Rule text in the HUD** is built from `Symbol` and `Decimal` fields, both pattern-checked, rendered as text.

## Alternatives considered

- **PIN on every change** or only on remove/default-off: rejected by the owner; rules are not a write action.
- **A separate `portfolio.alert_rules` event to the asking device only:** keeps rules off other screens, but every remote device that may see `holdings` may as well see rules; one place (the panel) is simpler and already has the kiosk and privacy rules.
- **Raising the preview caps:** rejected by the owner; larger frames and still a limit.

## Who is affected

| Component | Change |
|---|---|
| atlas-market | `portfolio.alert_rule` on `market.sock` (validate, request set, save, apply to the running rules, republish); `alert_rules` in the panel; `changes_total` / `skipped_total` in the preview. |
| atlas-ui | Forwards `portfolio.alert_rule` (device, privacy, rate-limit checks); strips `alert_rules` for kiosk devices along with `holdings` and `history`. |
| HUD | Portfolio panel: an Alerts section (default %, rules, add form, remove). Import preview: "and N more". Types regenerated. |
| Mock server | Handles `portfolio.alert_rule` against an in-memory rule set; canned preview gets totals. |
| CLI | Unchanged (still works when the service isn't running). |
| atlas-core | None. |
| Tests | Contract tests (new message, fields, codes, catalogue), atlas-market rule ops and limits, atlas-ui routing and kiosk stripping, HUD panel and preview. |

## Migration

None: all additive. A 1.6.0 HUD never sends `portfolio.alert_rule` and ignores the new fields.
