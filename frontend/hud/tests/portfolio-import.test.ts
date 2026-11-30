// @vitest-environment jsdom
import { describe, expect, it } from 'vitest';
import { HudStore, MAX_IMPORT_CHARS } from '../src/lib/state/hud.svelte';
import type { PortfolioPreview } from '../src/lib/generated/events';
import { FakeTransport, NOW, frame, snapshot } from './helpers';
import { resultMessage } from '../src/lib/format/codes';

const CSV = 'Account Number,Account Name,Symbol,Description,Quantity,Last Price\nX00000001,FAKE,EXMPL,EXAMPLE CORP,10,$100.00\n';

const PREVIEW: PortfolioPreview = {
  import_id: 'imp-00000000000000aa',
  expires_at: NOW + 600_000,
  accounts: 1,
  positions: 1,
  changes: [{ account: '…0001', symbol: 'EXMPL', before: '7', after: '10' }],
  unchanged: 0,
  skipped: []
};

function rig() {
  const store = new HudStore(() => NOW);
  const t = new FakeTransport(store);
  store.attach(t);
  store.apply(frame('sync.snapshot', snapshot()));
  t.reply = (type, _p, seq) =>
    type === 'portfolio.import'
      ? [frame('request.result', { ref_seq: seq, ok: true }), frame('portfolio.preview', PREVIEW)]
      : type === 'stepup.verify'
        ? [frame('stepup.granted', { token: 'tok_abcdefghijklmnop', expires_at: NOW + 60_000 })]
        : [frame('request.result', { ref_seq: seq, ok: true })];
  return { store, t };
}

describe('portfolio CSV import (events.v1 1.4.0)', () => {
  it('sends the file text and shows the preview', async () => {
    const { store, t } = rig();
    expect((await store.importPortfolio(CSV)).ok).toBe(true);
    expect(t.last('portfolio.import')?.payload).toEqual({ csv: CSV });
    expect(store.importPreview?.import_id).toBe(PREVIEW.import_id);
  });

  it('refuses empty and oversized files without sending', async () => {
    const { store, t } = rig();
    expect((await store.importPortfolio('  \n')).code).toBe('IMPORT_INVALID');
    expect((await store.importPortfolio('x'.repeat(MAX_IMPORT_CHARS + 1))).code).toBe('IMPORT_INVALID');
    // Under the character limit, but over atlas-ui's 256 KiB frame once JSON-escaped (review: the socket would close).
    expect((await store.importPortfolio('"'.repeat(130_000))).code).toBe('IMPORT_INVALID');
    expect(t.sent.filter((s) => s.type === 'portfolio.import')).toHaveLength(0);
  });

  it('save needs the PIN, sends the token once, then closes the preview', async () => {
    const { store, t } = rig();
    await store.importPortfolio(CSV);
    const r = await store.decideImport('save');
    expect(r.code).toBe('STEP_UP_REQUIRED');
    expect(t.last('portfolio.import.decide')).toBeUndefined();
    expect((await store.verifyPin('0000')).ok).toBe(true);
    expect((await store.decideImport('save')).ok).toBe(true);
    expect(t.last('portfolio.import.decide')?.payload).toEqual({
      import_id: PREVIEW.import_id,
      decision: 'save',
      step_up_token: 'tok_abcdefghijklmnop'
    });
    expect(store.stepUp).toBeNull();
    expect(store.importPreview).toBeNull();
  });

  it('discard needs no PIN and closes the preview', async () => {
    const { store, t } = rig();
    await store.importPortfolio(CSV);
    expect((await store.decideImport('discard')).ok).toBe(true);
    expect(t.last('portfolio.import.decide')?.payload).toEqual({ import_id: PREVIEW.import_id, decision: 'discard' });
    expect(store.importPreview).toBeNull();
  });

  it('privacy mode and a reconnect close the preview; none is accepted while private', async () => {
    const { store } = rig();
    await store.importPortfolio(CSV);
    store.apply(frame('privacy.mode', { on: true, reason: 'inactivity' }));
    expect(store.importPreview).toBeNull();
    store.apply(frame('portfolio.preview', PREVIEW));
    expect(store.importPreview).toBeNull();
    store.apply(frame('privacy.mode', { on: false, reason: 'user' }));
    store.apply(frame('portfolio.preview', PREVIEW));
    expect(store.importPreview).not.toBeNull();
    store.apply(frame('sync.snapshot', snapshot()));
    expect(store.importPreview).toBeNull();
  });
});

describe('the import dialog and the panel button', () => {
  it('lists changes as plain text and asks for the PIN on Save', async () => {
    const { mountHud, settle } = await import('./helpers');
    const { default: ImportDialog } = await import('../src/lib/panels/ImportDialog.svelte');
    const hostile: PortfolioPreview = {
      ...PREVIEW,
      expires_at: Date.now() + 600_000,
      changes: [...PREVIEW.changes, { account: '…0002', symbol: 'NEWCO', before: null, after: '5' }],
      skipped: [{ what: '<img src=x onerror=alert(1)>', why: 'not a stock, ETF or mutual fund' }]
    };
    const h = mountHud(ImportDialog as never, { props: { preview: hostile } });
    try {
      const text = h.target.textContent ?? '';
      expect(text).toContain('EXMPL');
      expect(text).toContain('2 changes · 1 new');
      expect(h.target.querySelector('img')).toBeNull(); // skipped rows are plain text
      const save = [...h.target.querySelectorAll('button')].find((b) => b.textContent === 'Save');
      save?.click();
      await settle();
      expect(h.target.textContent).toContain('PIN to save the import');
      expect(h.transport.last('portfolio.import.decide')).toBeUndefined();
    } finally {
      h.cleanup();
    }
  });

  it('shows Import only when unlocked, allowed and not private', async () => {
    const { mountHud, snapshot: snap } = await import('./helpers');
    const { default: Portfolio } = await import('../src/lib/panels/Portfolio.svelte');
    const unlocked = {
      panel_id: 'portfolio' as const,
      sensitivity: 'secret' as const,
      redacted: false,
      updated_at: NOW,
      data: { locked: false, currency: 'USD', total_value: '1.00', day_change: '0.00', day_change_pct: 0, as_of: NOW, top_movers: [] }
    };
    const remote = mountHud(Portfolio as never, { snapshot: snap({ panels: [unlocked as never] }) });
    const kiosk = mountHud(Portfolio as never, {
      snapshot: snap({ panels: [unlocked as never], device: { device_id: 'k', role: 'kiosk', can_approve: false, can_unlock_portfolio: false } })
    });
    try {
      expect(remote.target.textContent).toContain('Import CSV');
      expect(kiosk.target.textContent).not.toContain('Import CSV');
    } finally {
      remote.cleanup();
      kiosk.cleanup();
    }
  });
});

describe('import errors say why', () => {
  it("shows the server's reason for an unusable file", () => {
    expect(resultMessage('IMPORT_INVALID', 'missing column(s): Last Price')).toBe(
      "That file isn't a Fidelity positions export. (missing column(s): Last Price)"
    );
    expect(resultMessage('IMPORT_INVALID', undefined)).toBe("That file isn't a Fidelity positions export.");
  });
});
