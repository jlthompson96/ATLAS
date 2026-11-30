// @vitest-environment jsdom
import { describe, expect, it } from 'vitest';
import { HudStore } from '../src/lib/state/hud.svelte';
import type { PortfolioData, PortfolioPreview } from '../src/lib/generated/events';
import { resultMessage } from '../src/lib/format/codes';
import { FakeTransport, NOW, frame, mountHud, settle, snapshot } from './helpers';

type Unlocked = Extract<PortfolioData, { locked: false }>;

const DATA: Unlocked = {
  locked: false,
  currency: 'USD',
  total_value: '1000.00',
  day_change: '0.00',
  day_change_pct: 0,
  as_of: NOW,
  top_movers: [],
  alert_rules: {
    move_pct: '5',
    rules: [
      { rule_id: 'r1', symbol: 'NVDA', kind: 'move', value: '3' },
      { rule_id: 'r2', symbol: 'SPY', kind: 'below', value: '500' }
    ]
  }
};

const panel = (data: PortfolioData) => ({ panel_id: 'portfolio' as const, sensitivity: 'secret' as const, redacted: false, updated_at: NOW, data });

function rig() {
  const store = new HudStore(() => NOW);
  const t = new FakeTransport(store);
  store.attach(t);
  store.apply(frame('sync.snapshot', snapshot()));
  t.reply = (_type, _p, seq) => [frame('request.result', { ref_seq: seq, ok: true })];
  return { store, t };
}

describe('alert rules from the HUD (events.v1 1.7.0)', () => {
  it('sends one change per message, no PIN', async () => {
    const { store, t } = rig();
    expect((await store.changeAlertRule({ change: 'add', symbol: 'QQQ', kind: 'above', value: '550.5' })).ok).toBe(true);
    expect(t.last('portfolio.alert_rule')?.payload).toEqual({ change: 'add', symbol: 'QQQ', kind: 'above', value: '550.5' });
    expect((await store.changeAlertRule({ change: 'remove', rule_id: 'r1' })).ok).toBe(true);
    expect((await store.changeAlertRule({ change: 'default', move_pct: null })).ok).toBe(true);
    expect(t.last('portfolio.alert_rule')?.payload).toEqual({ change: 'default', move_pct: null });
  });

  it('refuses obviously bad input without sending', async () => {
    const { store, t } = rig();
    expect((await store.changeAlertRule({ change: 'add', symbol: 'nvda!', kind: 'move', value: '3' })).code).toBe('RULE_INVALID');
    expect((await store.changeAlertRule({ change: 'add', symbol: 'NVDA', kind: 'move', value: '1e3' })).code).toBe('RULE_INVALID');
    expect((await store.changeAlertRule({ change: 'add', symbol: 'NVDA', kind: 'move', value: '0' })).code).toBe('RULE_INVALID');
    expect((await store.changeAlertRule({ change: 'default', move_pct: '150' })).code).toBe('RULE_INVALID');
    expect(t.sent.filter((s) => s.type === 'portfolio.alert_rule')).toHaveLength(0);
  });

  it("shows atlas-market's reason", () => {
    expect(resultMessage('RULE_INVALID', 'too many alert rules')).toBe("That alert rule can't be saved. (too many alert rules)");
    expect(resultMessage('UNKNOWN_RULE', undefined)).toBe('That rule is already gone.');
  });

  it('lists the rules and lets an allowed device remove them', async () => {
    const { default: Portfolio } = await import('../src/lib/panels/Portfolio.svelte');
    const h = mountHud(Portfolio as never, { snapshot: snapshot({ panels: [panel(DATA) as never] }) });
    try {
      const text = h.target.textContent ?? '';
      expect(text).toContain('Alert rules (3)');
      expect(text).toContain('±5% in a day');
      expect(text).toContain('falls to 500.00');
      expect(h.target.querySelector('form[aria-label="Add an alert rule"]')).not.toBeNull();
      h.target.querySelector<HTMLButtonElement>('button[aria-label="Remove the NVDA rule"]')?.click();
      await settle();
      expect(h.transport.last('portfolio.alert_rule')?.payload).toEqual({ change: 'remove', rule_id: 'r1' });
    } finally {
      h.cleanup();
    }
  });

  it('is read-only on a device that may not unlock the portfolio', async () => {
    const { default: Portfolio } = await import('../src/lib/panels/Portfolio.svelte');
    const viewer = mountHud(Portfolio as never, {
      snapshot: snapshot({ panels: [panel(DATA) as never], device: { device_id: 'v', role: 'remote', can_approve: false, can_unlock_portfolio: false } })
    });
    try {
      expect(viewer.target.textContent).toContain('Alert rules');
      expect(viewer.target.querySelector('button[aria-label^="Remove the"]')).toBeNull();
      expect(viewer.target.querySelector('form[aria-label="Add an alert rule"]')).toBeNull();
    } finally {
      viewer.cleanup();
    }
  });
});

describe('import preview totals (events.v1 1.7.0)', () => {
  it('says how many changes and skipped rows are not listed', async () => {
    const { default: ImportDialog } = await import('../src/lib/panels/ImportDialog.svelte');
    const preview: PortfolioPreview = {
      import_id: 'imp-00000000000000aa',
      expires_at: Date.now() + 600_000,
      accounts: 1,
      positions: 412,
      changes: [{ account: '…0001', symbol: 'NEWCO', before: null, after: '10' }],
      changes_total: 301,
      unchanged: 0,
      skipped: [{ what: 'OPT1', why: 'not a stock' }],
      skipped_total: 61
    };
    const h = mountHud(ImportDialog as never, { props: { preview } });
    try {
      const text = h.target.textContent ?? '';
      expect(text.replace(/\s+/g, ' ')).toContain('301 changes · 0 unchanged');
      expect(text).not.toContain('1 new'); // counts of the listed rows only would mislead
      expect(text).toContain('…and 300 more changes not listed here.');
      expect(text).toContain('61 rows left out');
      expect(text).toContain('…and 60 more not listed here.');
    } finally {
      h.cleanup();
    }
  });
});
