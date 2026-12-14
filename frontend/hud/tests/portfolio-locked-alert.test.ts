import { describe, expect, it } from 'vitest';
import { HudStore } from '../src/lib/state/hud.svelte';
import type { Alert, PanelUpdate } from '../src/lib/generated/events';
import { FakeTransport, frame, snapshot } from './helpers';

// What atlas-market raises before the close while the portfolio is locked (services.md 1.16.0).
const LOCKED_ALERT: Alert = {
  alert_id: 'portfolio-locked-2026-12-14',
  level: 'warn',
  code: 'PORTFOLIO_LOCKED',
  message: "Portfolio is locked: unlock it to record today's close."
};
const OTHER: Alert = { alert_id: 'al-1', level: 'warn', code: 'MARKET_STALE', message: 'Quotes are stale.' };

function portfolio(locked: boolean, redacted = false): PanelUpdate {
  const data = locked
    ? { locked: true }
    : redacted
      ? { locked: false, day_change_pct: 1.2 }
      : { locked: false, currency: 'USD', total_value: '1.00', day_change: '0.00', day_change_pct: 0, as_of: 5, top_movers: [] };
  return { panel_id: 'portfolio', sensitivity: 'secret', redacted, updated_at: 5, data } as PanelUpdate;
}

function rig(panels: PanelUpdate[] = []) {
  const store = new HudStore(() => 1_000);
  store.attach(new FakeTransport(store));
  store.apply(frame('sync.snapshot', snapshot({ panels })));
  return store;
}

const codes = (store: HudStore) => store.activeAlerts.map((a) => a.code);

describe('PORTFOLIO_LOCKED before the close', () => {
  it('shows while the portfolio is locked and goes away once it is unlocked', () => {
    const store = rig([portfolio(true)]);
    store.apply(frame('alert', LOCKED_ALERT));
    store.apply(frame('alert', OTHER));
    expect(codes(store)).toEqual(['PORTFOLIO_LOCKED', 'MARKET_STALE']);
    store.apply(frame('panel.update', portfolio(false)));
    expect(codes(store)).toEqual(['MARKET_STALE']); // other alerts stay
    store.apply(frame('panel.update', portfolio(true))); // locked again (a restart): it is due again
    expect(codes(store)).toEqual(['PORTFOLIO_LOCKED', 'MARKET_STALE']);
  });

  it('the redacted panel (privacy mode) still says unlocked', () => {
    const store = rig([portfolio(false, true)]);
    store.apply(frame('alert', LOCKED_ALERT));
    expect(codes(store)).toEqual([]);
  });

  it('shows when there is no portfolio panel yet', () => {
    const store = rig();
    store.apply(frame('alert', LOCKED_ALERT));
    expect(codes(store)).toEqual(['PORTFOLIO_LOCKED']);
  });
});
