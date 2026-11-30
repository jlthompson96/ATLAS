import { describe, expect, it } from 'vitest';
import { HudStore, type VoiceIO } from '../src/lib/state/hud.svelte';
import type { PanelUpdate } from '../src/lib/generated/events';
import { FakeTransport, frame, snapshot } from './helpers';

type Alert = { alert_id: string; symbol: string; message: string };

function portfolio(alerts: Alert[], redacted = false): PanelUpdate {
  const data = redacted
    ? { locked: false, day_change_pct: 1.2 }
    : { locked: false, currency: 'USD', total_value: '1.00', day_change: '0.00', day_change_pct: 0, as_of: 5, top_movers: [], alerts };
  return { panel_id: 'portfolio', sensitivity: 'secret', redacted, updated_at: 5, data } as PanelUpdate;
}

const A: Alert = { alert_id: 'pa-20261128-aaaaaaaaaaaa', symbol: 'EXMPL', message: 'Up 6.21% today (±5% alert)' };
const B: Alert = { alert_id: 'pa-20261128-bbbbbbbbbbbb', symbol: 'TEST', message: 'Down 5.00% today (±5% alert)' };

function rig(panels: PanelUpdate[] = []) {
  const store = new HudStore(() => 1_000);
  store.attach(new FakeTransport(store));
  let chimes = 0;
  const voice: VoiceIO = {
    startMic: async () => null,
    stopMic: () => {},
    unlock: () => {},
    play: () => {},
    stopPlayback: () => {},
    chime: () => {
      chimes++;
    }
  };
  store.attachVoice(voice);
  store.apply(frame('sync.snapshot', snapshot({ panels })));
  return { store, chimes: () => chimes };
}

describe('portfolio alert earcon (PLAN.md §2.16)', () => {
  it('chimes and announces once per new alert id', () => {
    const { store, chimes } = rig();
    store.apply(frame('panel.update', portfolio([])));
    expect(chimes()).toBe(0);
    store.apply(frame('panel.update', portfolio([A])));
    expect(chimes()).toBe(1);
    expect(store.announcement).toBe('Portfolio alert: EXMPL Up 6.21% today (±5% alert)');
    store.apply(frame('panel.update', portfolio([A]))); // every market round republishes the same list
    expect(chimes()).toBe(1);
    store.apply(frame('panel.update', portfolio([A, B])));
    expect(chimes()).toBe(2);
  });

  it('alerts already there when the page (re)connects do not chime', () => {
    const { store, chimes } = rig([portfolio([A])]);
    store.apply(frame('panel.update', portfolio([A])));
    expect(chimes()).toBe(0);
    store.apply(frame('sync.snapshot', snapshot({ panels: [portfolio([A, B])] })));
    expect(chimes()).toBe(0);
  });

  it('privacy mode: no chime, and the redacted panel carries no alerts', () => {
    const { store, chimes } = rig();
    store.apply(frame('panel.update', portfolio([A], true)));
    expect(chimes()).toBe(0);
    store.apply(frame('privacy.mode', { on: true, reason: 'user' }));
    store.apply(frame('panel.update', portfolio([A])));
    expect(chimes()).toBe(0);
    store.apply(frame('privacy.mode', { on: false, reason: 'user' }));
    store.apply(frame('panel.update', portfolio([A]))); // seen while private: stays quiet afterwards too
    expect(chimes()).toBe(0);
  });

  it('a locked panel has no alerts and a device without audio is fine', () => {
    const store = new HudStore(() => 1_000);
    store.attach(new FakeTransport(store));
    store.apply(frame('sync.snapshot', snapshot()));
    store.apply(frame('panel.update', { ...portfolio([]), data: { locked: true } } as PanelUpdate));
    expect(() => store.apply(frame('panel.update', portfolio([A])))).not.toThrow();
  });
});
