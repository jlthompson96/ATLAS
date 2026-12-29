// @vitest-environment jsdom
import { describe, expect, it } from 'vitest';
import type { LearningTimelineListed } from '../src/lib/generated/events';
import { HudStore } from '../src/lib/state/hud.svelte';
import { FakeTransport, NOW, frame, snapshot } from './helpers';

const REMOTE = { device_id: 'dev-remote', role: 'remote' as const, can_approve: true, can_unlock_portfolio: true };
const KIOSK = { device_id: 'k', role: 'kiosk' as const, can_approve: false, can_unlock_portfolio: false };

function listed(hide = false): LearningTimelineListed {
  return {
    events: [
      {
        id: 'learning:event/1',
        at: NOW,
        kind: 'skill',
        action: 'archived',
        resource_id: 'skill:row/2',
        ...(hide ? {} : { text: 'unused weather' })
      }
    ],
    truncated: false
  };
}

function rig(role: 'remote' | 'kiosk' = 'remote') {
  const store = new HudStore(() => NOW);
  const transport = new FakeTransport(store);
  store.attach(transport);
  store.apply(frame('sync.snapshot', snapshot({ device: role === 'remote' ? REMOTE : KIOSK })));
  transport.reply = (type, _payload, seq) => {
    const ok = frame('request.result', { ref_seq: seq, ok: true });
    if (type === 'learning.timeline') return [ok, frame('learning.timeline.listed', listed(store.privacy.on))];
    return [ok];
  };
  return { store, transport };
}

describe('the learning timeline', () => {
  it('lists events for a remote device and can filter by kind', async () => {
    const { store, transport } = rig();
    expect(store.canSeeTimeline).toBe(true);
    const r = await store.listTimeline('skill');
    expect(r.ok).toBe(true);
    expect(transport.sent.some((m) => m.type === 'learning.timeline')).toBe(true);
    expect(store.timeline?.events[0]?.text).toBe('unused weather');
  });

  it('keeps structure in privacy mode and hides text', async () => {
    const { store } = rig();
    store.apply(frame('privacy.mode', { on: true, reason: 'user' }));
    await store.listTimeline();
    expect(store.timeline?.events[0]?.action).toBe('archived');
    expect(store.timeline?.events[0]?.text).toBeUndefined();
  });

  it('shows timeline text again after privacy mode ends and the tab reloads', async () => {
    const { store } = rig();
    await store.listTimeline();
    expect(store.timeline?.events[0]?.text).toBe('unused weather');
    store.apply(frame('privacy.mode', { on: true, reason: 'user' }));
    expect(store.timeline?.events[0]?.text).toBeUndefined();
    store.apply(frame('privacy.mode', { on: false, reason: 'user' }));
    await store.listTimeline();
    expect(store.timeline?.events[0]?.text).toBe('unused weather');
  });

  it('is not offered on the kiosk', () => {
    const { store } = rig('kiosk');
    expect(store.canSeeTimeline).toBe(false);
  });
});
