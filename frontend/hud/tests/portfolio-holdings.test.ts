// @vitest-environment jsdom
import { describe, expect, it } from 'vitest';
import type { PortfolioData } from '../src/lib/generated/events';
import { NOW, mountHud, settle, snapshot } from './helpers';

type Unlocked = Extract<PortfolioData, { locked: false }>;

const DATA: Unlocked = {
  locked: false,
  currency: 'USD',
  total_value: '3700.00',
  day_change: '50.00',
  day_change_pct: 1.37,
  total_gain: '400.00',
  total_gain_pct: 15.38,
  as_of: NOW,
  top_movers: [{ symbol: 'EXMPL', change_pct: 3.45, value: '1500.00', weight_pct: 40.5 }],
  holdings: [
    { symbol: 'EXMPL', kind: 'equity', quantity: '15', price: '100', priced: 'live', value: '1500.00', weight_pct: 40.5, day_change: '50.00', day_change_pct: 3.45, cost_basis: '1200.00', gain: '300.00', gain_pct: 25 },
    { symbol: 'NEWCO', kind: 'equity', quantity: '10', price: '80', priced: 'cost', value: '800.00', weight_pct: 21.6, day_change: '0.00', day_change_pct: 0, cost_basis: '800.00', gain: '0.00', gain_pct: 0 },
    { symbol: 'CASH', kind: 'cash', quantity: '1400', price: '1', priced: 'export', value: '1400.00', weight_pct: 37.8, day_change: '0.00', day_change_pct: 0 }
  ]
};

const panel = (data: PortfolioData) => ({ panel_id: 'portfolio' as const, sensitivity: 'secret' as const, redacted: false, updated_at: NOW, data });

function cells(target: HTMLElement): string[] {
  return [...target.querySelectorAll('tbody tr th')].map((th) => (th.firstChild?.textContent ?? '').trim());
}

describe('all holdings (events.v1 1.5.0)', () => {
  it('lists every holding, sorts by column, marks prices at cost, shows the panel totals', async () => {
    const { default: HoldingsDialog } = await import('../src/lib/panels/HoldingsDialog.svelte');
    const h = mountHud(HoldingsDialog as never, { props: { data: DATA, onclose: () => {} } });
    try {
      expect(cells(h.target)).toEqual(['EXMPL', 'CASH', 'NEWCO']); // by value, largest first
      expect(h.target.textContent).toContain('at cost');
      expect(h.target.textContent).toContain('1 stock not priced live yet');
      expect(h.target.querySelector('tfoot')?.textContent).toContain('3,700.00');
      const symbol = [...h.target.querySelectorAll<HTMLButtonElement>('thead button')].find((b) => b.textContent?.startsWith('Symbol'));
      symbol?.click();
      await settle();
      expect(cells(h.target)).toEqual(['CASH', 'EXMPL', 'NEWCO']);
      const gain = [...h.target.querySelectorAll<HTMLButtonElement>('thead button')].find((b) => b.textContent?.startsWith('Gain $'));
      gain?.click();
      await settle();
      expect(cells(h.target)).toEqual(['EXMPL', 'NEWCO', 'CASH']); // no basis sorts last
    } finally {
      h.cleanup();
    }
  });

  it('the panel offers View all only when the list is there (not on the kiosk, not in privacy mode)', async () => {
    const { default: Portfolio } = await import('../src/lib/panels/Portfolio.svelte');
    const withList = mountHud(Portfolio as never, { snapshot: snapshot({ panels: [panel(DATA) as never] }) });
    const withoutList: Unlocked = { ...DATA };
    delete withoutList.holdings;
    const kiosk = mountHud(Portfolio as never, { snapshot: snapshot({ panels: [panel(withoutList) as never] }) });
    try {
      expect(withList.target.textContent).toContain('View all 3 holdings');
      expect(withList.target.textContent).toContain('1 not priced live yet');
      expect(withList.target.textContent).toContain('40.5% · 15 sh'); // shares, not value, in the movers
      expect(kiosk.target.textContent).toContain('40.5% · 1,500.00'); // no holdings list: value, as before
      const view = [...withList.target.querySelectorAll('button')].find((b) => b.textContent?.startsWith('View all'));
      view?.click();
      await settle();
      expect(document.body.textContent).toContain('All holdings');
      expect(kiosk.target.textContent).not.toContain('View all');
    } finally {
      withList.cleanup();
      kiosk.cleanup();
    }
  });
});
