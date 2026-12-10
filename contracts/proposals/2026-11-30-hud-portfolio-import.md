# Proposal: import a Fidelity Positions CSV from the HUD

- **Date:** 2026-11-30
- **Author:** Claude Code session with the owner (Phase 4, portfolio on the Mac)
- **Contracts:** `contracts/events.v1.schema.json` (now 1.3.0), `contracts/services.md` (now 1.7.0), the code catalogue in `contracts/README.md`
- **Bumps:** events.v1 MINOR to **1.4.0** (two new client messages, one new server event, all additive); services.md PATCH to **1.7.1** (the `market.sock` row names its operations; no new listener)
- **Status:** Approved by the owner 2026-11-30 (PIN on save confirmed), applied in events.v1 1.4.0 and services.md 1.7.1. **Errata 2026-12-10 (events.v1 1.14.1):** the "unless allowed" kiosk exception below was never implemented. A kiosk is always `FORBIDDEN_DEVICE` for import, because `can_unlock_portfolio` is `role == "remote"`.

## What

PLAN §2.16 says you download the CSV from Fidelity and drop it into the HUD; it lands in RAM, never on the card; import works only while the portfolio is unlocked; and a summary of changes is shown for confirmation before anything is committed. Today import is a terminal command. This adds the HUD path.

### events.v1 1.4.0

**Client → server**

| Type | Payload | Notes |
|---|---|---|
| `portfolio.import` | `{csv: string (1..200 000 chars), x-atlas-sensitive}` | The file's text, read in the browser (`File.text()`), never uploaded anywhere else. Answered by `request.result`; when `ok`, a `portfolio.preview` follows, to this device only. |
| `portfolio.import.decide` | `{import_id: Id, decision: "save" \| "discard", step_up_token?: string (x-atlas-sensitive)}` | `save` needs a step-up token (the PIN, `stepup.verify`, as for approvals). `discard` doesn't. Answered by `request.result`. After a save the Portfolio panel updates as usual. |

**Server → client**

| Type | Payload | Notes |
|---|---|---|
| `portfolio.preview` | `{import_id, expires_at, export_date?, accounts: int, positions: int, changes: [{account, symbol, before: Decimal \| null, after: Decimal \| null}] (≤ 300), unchanged: int, skipped: [{what, why}] (≤ 50)}` | `account` is masked (`…0001`, pattern `^…[A-Za-z0-9]{0,4}$`). `before`/`after` are quantities (`null`: not held before / not held after). Sent **only to the device that sent the CSV, never while it is in privacy mode**, never logged, never in `sync.snapshot` (it is gone on reconnect, like `tts.audio`). Expires 10 minutes after it is made. |

**Who may import:** a device with `can_unlock_portfolio` (so not the kiosk unless allowed, §4.5), not in privacy mode, with the portfolio unlocked. One pending import at a time; a new `portfolio.import` replaces the previous preview.

**Codes** (catalogue, `request.result`): new `PORTFOLIO_LOCKED` (import while locked), `PRIVACY_MODE` (import or save while that device is in privacy mode), `IMPORT_INVALID` (the file isn't a usable Positions export; `message` names the missing columns, never a value), `UNKNOWN_IMPORT` (no such pending import, or it expired). Existing codes reused: `FORBIDDEN_DEVICE`, `STEP_UP_REQUIRED`, `RATE_LIMITED` (more than 10 imports in 10 minutes), `NOT_AVAILABLE`. `NOT_AVAILABLE` is already sent by `portfolio.unlock` but missing from the catalogue (review N8 of feat/portfolio): added.

### services.md 1.7.1

`market.sock` row, Notes: replace "later the HUD's CSV import" with the operations it now serves: `portfolio.unlock`, `portfolio.import.preview` (the CSV text), `portfolio.import.save`, `portfolio.import.discard`. Add: "The CSV text is held in atlas-market's memory only while it is parsed; the parsed pending import, until saved, discarded or 10 minutes pass. Neither is logged or written anywhere but the encrypted portfolio file."

## Why

- The Pi has no terminal you'd use day to day, and copying a raw CSV onto the Pi to run the command risks it landing on the card (§2.16: "never written to the card, because the raw CSV is unencrypted"). The HUD path keeps it in RAM end to end: browser memory → TLS → atlas-ui memory → `market.sock` → atlas-market memory.
- The confirmation step is the plan's ("a summary of changes is shown for confirmation before anything is committed").

## Security notes

- **The PIN on save.** A paired phone left unlocked could otherwise replace your portfolio with a crafted file. Saving changes no money and calls nothing outside ATLAS, but a wrong portfolio feeds every answer and alert, so it gets the same step-up as an approval. Discarding needs nothing.
- **Never through atlas-core.** atlas-ui sends the CSV straight to atlas-market, like the passphrase. Core (and the model) never sees it, the preview, or the quantities.
- **Parsing stays where it is today** (`fidelity.parse_positions`, review-hardened: bounded numbers, columns found by name, errors name columns not values). atlas-market raises its `market.sock` line limit for this one operation (8 KiB → 512 KiB, code, not contract).
- **Privacy mode** refuses import and save on that device, and the preview is never sent to a device in privacy mode. If a device enters privacy mode with a preview open, the HUD closes it (the server would refuse the save anyway).
- **D22:** a save adds newly held stocks and ETFs to the request set exactly as the terminal import does today (symbols only, never removed, unlabelled among the decoys).
- **Alert rules** are kept across an import, as in the terminal command.

## Alternatives considered

- **HTTP upload endpoint** (`POST /api/portfolio/import`): atlas-ui's HTTP side only serves GETs and pairing today (UI-SEC-2); a POST endpoint means a CSRF surface and another auth path. The WebSocket is already authenticated, origin-checked and per device. Rejected.
- **No PIN on save** (unlocked is enough): simpler, but the unlock is per process, not per device, so any paired remote device could overwrite after you unlocked from another. Rejected unless the owner prefers it.
- **Activity (transaction) CSV now:** needs the ledger (§2.16, MK-1/MK-2), which doesn't exist yet. Positions only; Activity later gets its own proposal or a MINOR on this one.

## Who is affected

| Component | Change |
|---|---|
| atlas-market | Three `market.sock` operations; pending import in RAM; save path shared with the terminal import (alert rules kept, request set updated, panel republished, poller told the new holdings). |
| atlas-ui | Forwards `portfolio.import` / `portfolio.import.decide` to `market.sock` (device checks, privacy, step-up, rate limit there); sends `portfolio.preview` to that device only. |
| HUD | Portfolio panel: "Import CSV" (file picker and drag and drop, unlocked + allowed device only), the preview dialog, Save with PIN. Types regenerated. |
| Mock server | Handles both messages with a canned preview, so the HUD can be built against it (scenario `portfolio_import`). |
| atlas-core | None. |
| Tests | Contract tests (new defs, sensitive fields, catalogue), atlas-ui routing and refusals, atlas-market parse/save/expiry, HUD dialog, an end-to-end dev-server check. |

## Migration

None: all additive. A 1.3.0 HUD never sends the new messages and ignores `portfolio.preview`.
