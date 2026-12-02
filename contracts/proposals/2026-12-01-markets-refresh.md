# Proposal: manual market refresh from the HUD (`markets.refresh`)

- **Date:** 2026-12-01 (the change). This file was written on 2026-12-02. No proposal was on file when the revision was bumped.
- **Author:** not recorded. The change is commit `876f78ee46974d9156f7aa3199cdc166926c4f72` (`phase6: DiscordPoster, markets refresh, weekday portfolio digest`). That commit does not name a proposal or an owner decision for this contract change.
- **Contracts:** `contracts/events.v1.schema.json` (was 1.8.0), `contracts/services.md` (`market.sock` row; header was already 1.8.0), and one rule bullet in `contracts/README.md`.
- **Bumps:** events.v1 MINOR to **1.9.0** (one new client message, empty payload; applied). services.md: the changelog records **1.7.3**; the header of `services.md` was not changed and still reads **1.8.0**. See open question 1.
- **Status:** Applied in the tree on 2026-12-01 before this proposal existed. Filed for the owner to review. This proposal does not edit the contracts.

## What

### 1. events.v1 1.9.0

`ClientMessage.type` gains `markets.refresh`. Its payload is `$defs/Empty` (no fields). It is answered by the existing `request.result`. No new `code` was added to the catalogue. `RATE_LIMITED`, `BUSY` and `NOT_AVAILABLE` were already listed under `request.result`.

The changelog line for this revision:

> Client `markets.refresh` (empty payload): ask atlas-market for one quote round now, if the day's credit budget and the provider's per-minute limit allow. Answered by `request.result` (`RATE_LIMITED` / `BUSY` / `NOT_AVAILABLE`). Markets and Portfolio panels update via the usual `panel.update` when the round succeeds.

### 2. Rule in `contracts/README.md`

The same commit added this bullet under "Rules the schemas can't fully express":

> **Manual market refresh (since events.v1 1.9.0).** `markets.refresh` (empty payload) goes from atlas-ui to atlas-market (`market.sock`) only, never through atlas-core. Any paired device may ask (markets are personal, not secret). atlas-market runs one quote round if the day's credit budget covers the request set and the provider's per-minute gap has elapsed; otherwise `RATE_LIMITED` (budget or throttle) or `BUSY` (a round already running) or `NOT_AVAILABLE` (no poller / fetch failed). On success the Markets and Portfolio panels update via the usual `panel.update`.

That sentence is the only place that says who may send the message. No separate owner decision is recorded for it.

### 3. services.md, recorded as 1.7.3

The `market.sock` row gained one operation and one answer code. Nothing else in the file changed. The header stayed `**Schema revision:** 1.8.0`.

- Operations: the existing list, plus `markets.refresh` (one quote round now if credits allow, events.v1 1.9.0). `ping` stays last.
- Answer codes: the existing list, plus `BUSY`. The changelog says "same codes as above", meaning `RATE_LIMITED`, `BUSY` and `NOT_AVAILABLE` from the events.v1 line. `BUSY` was not on this row before. It was already a `request.result` code.
- The changelog calls the new operation out as having no sensitive fields. The events.v1 payload is empty. The row's existing sentence about the passphrase and the CSV is unchanged.

`backend/atlas/integrations/market/portfolio/service.py` comments the server as "operations in services.md 1.7.3", which is the changelog's number, not the header's.

## Why

Recorded in the commit message: "HUD markets.refresh with credit-safe poller refresh." The root README describes the same control: **Refresh prices** on the Markets and Portfolio panels sends `markets.refresh`, one quote round now if credits remain and a minute has passed since the last fetch.

PLAN §2.16 (R-MKT) already says the credit budget is enforced in code, and that on-demand lookups ("what's NVDA at?") draw from the remaining budget. That sentence is about a lookup, and it does not mention a HUD message or a full quote round. No ADR and no earlier proposal records a decision to add `markets.refresh`.

## What the code does

This is what landed in the same commit. It is not a second copy of the contract.

- atlas-ui handles `markets.refresh` in `backend/atlas/ui_server/session.py` (`_on_markets_refresh`). The handler does not check device capability, privacy mode, or a step-up token. It calls `markets_refresh()` and returns `request.result`.
- atlas-ui forwards `{"op": "markets.refresh"}` on `market.sock` (`MarketClient.markets_refresh`). The wait is `REFRESH_TIMEOUT_S` = 120 seconds. A missing socket is `NOT_AVAILABLE` with message "There's no market service". A timeout or a non-dict reply becomes `NOT_AVAILABLE` with message "The portfolio service isn't reachable" (`_refused` when the reply is `None`).
- atlas-market (`MarketServer._handle`) runs the poller's `refresh_now` when one is wired. With no poller it answers `NOT_AVAILABLE`, "Market data isn't running".
- `MarketPoller.refresh_now` (`backend/atlas/integrations/market/poller.py`) refuses with `RATE_LIMITED` when the day's budget cannot cover `len(watchlist.requested)`, or when the last provider call was inside `MINUTE_MS` (61 seconds; the poller's existing gap, from the module comment: stay clear of the provider's rolling minute). It refuses with `BUSY` when a round lock is already held. Otherwise it runs one round (`_round_unlocked`). A failed fetch returns `NOT_AVAILABLE`. The messages sent on the socket are "No credits left today, or wait a minute after the last fetch", "A market round is already running", and "The quote fetch failed; try again later".
- A successful round is the poller's existing round: it publishes the Markets panel and calls `on_quotes`, which is how the Portfolio panel updates. Decoys are still dropped before publish (D22). The round still goes out in chunks of `per_minute` (default 8) a minute apart when the request set is larger than that. `docs/runbooks/portfolio-dev.md` says one round here is about 48 symbols.
- The HUD (`Markets.svelte`, `Portfolio.svelte`, `hud.svelte.ts`) sends `markets.refresh` with `{}` from **Refresh prices**. The Markets button is disabled when the panel reports no credits left. The Portfolio button is in the unlocked, non-redacted view. The server checks are the ones above; the button state is the HUD's.
- The mock (`backend/atlas/ui_server/mock/session.py`) answers `ok` and does not run a poller. Its comment says it pretends the round succeeded.

## Compatibility

events.v1 1.8.0 → 1.9.0 is a MINOR under `contracts/README.md`: one new client message, empty payload, no field removed or retyped, no new code. A 1.8.0 HUD has no such type to send. A 1.8.0 atlas-ui validates the client frame against that revision's enum and answers `INVALID_MESSAGE` (`session.py` schema check). Both sides moved in `876f78e`. No stored data changes.

The `market.sock` change is additive. Existing operations are unchanged. An older atlas-market answers `INVALID_MESSAGE` for an unknown `op`, which is the branch already at the end of `_handle`.

## Who is affected

| Component | Change |
|---|---|
| events.v1 | New client type `markets.refresh`, payload `Empty`. Revision 1.9.0. |
| services.md | `market.sock` lists `markets.refresh` and `BUSY`. Header left at 1.8.0. Changelog says 1.7.3. |
| contracts/README.md | The manual-refresh bullet quoted above. No new catalogue code. |
| atlas-market | `markets.refresh` on `market.sock`; `MarketPoller.refresh_now`. |
| atlas-ui | Forwards the client message to `market.sock`. No device, privacy, or step-up check in the handler. |
| HUD | **Refresh prices** on Markets and Portfolio. Generated types in `frontend/hud/src/lib/generated/events.ts` (`SCHEMA_REVISION` `1.9.0`). |
| Mock server | Accepts the message and answers `ok`. |
| nftables, egress | No new listener or host. The quote fetch uses the market provider path the poller already uses. |
| atlas-core | The message is not sent there. |

## Tests

- `backend/tests/test_markets_refresh.py::test_refresh_now_spends_credits_then_rate_limits` — one round spends one credit per requested symbol, and a second call inside the minute returns `RATE_LIMITED` without another fetch.
- `backend/tests/test_markets_refresh.py::test_refresh_now_refuses_when_day_budget_spent` — a day budget that cannot cover the request set returns `RATE_LIMITED` and does not call the provider.
- `backend/tests/test_contracts.py` loads events.v1 and checks client messages in general. It does not name `markets.refresh`.
- No test in `test_markets_refresh.py` covers `BUSY`, `NOT_AVAILABLE`, the atlas-ui handler, or the 120 second client wait.
- No HUD test mentions **Refresh prices**.

## Migration

None for a 1.8.0 HUD: it never sends the new type. The services.md revision number was not written into the file; see open question 1.

## Open questions for the owner

1. **services.md revision.** The changelog says 1.7.3. The header still says 1.8.0, which was applied on 2026-11-30 (proposal `2026-11-30-google-reauth`). 1.7.3 is below 1.8.0, so the recorded number goes backwards, and the header was not bumped at all. Under the versioning rules, a wording or catalogue change after 1.8.0 is 1.8.1 (PATCH). A new operation treated like a new listener would be a MINOR (1.9.0). The earlier `market.sock` edits that only listed operations were PATCH (1.7.1, 1.7.2). Which number should the header and the changelog use?
2. **Who may send it.** The README bullet says any paired device may ask, and the handler checks neither capability, privacy mode, nor a step-up token. A kiosk, or a device in privacy mode, can spend the shared daily credit budget. No owner decision for that sentence is on file. Is that the rule?
3. **Why this message exists.** The commit and the README describe the button and the credit checks. PLAN §2.16's on-demand lookup example is "what's NVDA at?", not a full round from the HUD. Is the button what you wanted recorded as events.v1 1.9.0?
4. **How long the caller waits.** The socket client gives up after 120 seconds (`REFRESH_TIMEOUT_S`). The comment on that constant says a full request set can take several provider minutes. The poller still sends a large set in per-minute chunks (default 8 symbols, 61 seconds apart). `docs/runbooks/portfolio-dev.md` puts this install's round at about 48 symbols, which is several chunks. A round that later succeeds can already have been reported to the HUD as `NOT_AVAILABLE` ("The portfolio service isn't reachable"). The contract does not say how long `markets.refresh` may take, or what the HUD is told if the wait ends first.
