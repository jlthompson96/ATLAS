# Proposal: warn when the portfolio is locked near the close

**Date:** 2026-12-14  
**Target:** `contracts/services.md` (MINOR → 1.16.0). events.v1 unchanged: the `Alert` shape and the `PORTFOLIO_LOCKED` alert code already exist.  
**Affected:** `atlas-market` (`atlas/integrations/market/`), `atlas-core` (`PEER_OPS`, `PEER_ALERT_CODES` in `atlas/core/control.py`), the Mac dev server's in-process market wiring (`atlas/ui_server/dev.py`), the mock (a scenario), the HUD (hide the alert once the portfolio is unlocked), `docs/runbooks/portfolio-dev.md`.  
**Status:** Approved by the owner as proposed (2026-12-14). Applied as services.md 1.16.0.

If `proposal/index-retain` (2026-12-11, also 1.16.0, not approved yet) lands first, this one becomes 1.17.0.

## Why

The value history records each day's close only while the portfolio is unlocked. Every deploy restarts atlas-market, which locks it again, and on 2026-12-11 the owner found closes missing for days. Since `2ea3901`, unlocking after a missed close still records it, but only if someone notices. Nothing tells the owner the portfolio is locked before the close. The catalogue has had a `PORTFOLIO_LOCKED` alert code since v1, and nothing publishes it.

atlas-market is the right sender: it knows the lock state and the exact trading calendar, early closes included (`atlas/integrations/market/calendar.py`). The HUD knows only the market session and the clock.

## Change

**services.md, `core.sock` row:** `atlas-market` may call `alert.publish` (`PORTFOLIO_LOCKED` only), beside `panel.publish` and `portfolio.figures`. atlas-core enforces it in `PEER_ALERT_CODES`, as for atlas-google, atlas-health and atlas-research.

**Behaviour (atlas-market):**

- On a trading day, from 30 minutes before that day's regular close until the close, if the portfolio is locked, atlas-market publishes one alert:
  `{"alert_id": "portfolio-locked-<YYYY-MM-DD>", "level": "warn", "code": "PORTFOLIO_LOCKED", "message": "Portfolio is locked: unlock it to record today's close."}`
  The date is the New York trading day. The message carries no figures, holdings or symbols.
- Checked once a minute (the poller's existing check). Once per trading day per process. A restart inside the window raises it again with the same `alert_id`, which the HUD already treats as the same alert.
- Not raised on weekends or holidays, outside the window, or while unlocked. Locking inside the window raises it.
- Not raised after the close: whether that close was recorded lives in the encrypted history, which a locked process cannot read.

**HUD:** an alert with code `PORTFOLIO_LOCKED` is hidden while the Portfolio panel reports `locked: false`. Unlocking makes it go away; there is no "cleared" event. Dismissing it works as for any alert.

**Mock:** a `portfolio_locked_near_close` scenario sends the alert, then an unlocked Portfolio panel.

## Not changed

- events.v1: no new field, event or code. README already lists `PORTFOLIO_LOCKED` under `alert`.
- Privacy mode and kiosk: the alert holds no private data, so every device gets it like any other alert. Unlocking is still remote-only.
- No spoken announcement beyond what the HUD already does for alerts.

## Bump

services.md MINOR (1.15.1 → 1.16.0): a peer gains an operation it did not have. CHANGELOG line.
