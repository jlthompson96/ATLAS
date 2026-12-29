// @vitest-environment jsdom
import { describe, expect, it } from 'vitest';
import type { MemoryListed } from '../src/lib/generated/events';
import { redactForLog } from '../src/lib/protocol/messages';
import { HudStore } from '../src/lib/state/hud.svelte';
import { FakeTransport, NOW, frame, snapshot } from './helpers';

/** Settings → Memory: list, forget, pin, edit, settings, wipe. events.v1 1.16.0 (episode notes). */

const TOKEN = 'tok_abcdefghijklmnop';
const REMOTE = { device_id: 'dev-remote', role: 'remote' as const, can_approve: true, can_unlock_portfolio: true };
const KIOSK = { device_id: 'k', role: 'kiosk' as const, can_approve: false, can_unlock_portfolio: false };

function found() {
  return {
    turns: [
      {
        id: 'history:turn/1',
        user_text: 'What about the car?',
        assistant_text: 'You asked about the registration.',
        tainted: false,
        created_at: NOW,
        expires_at: NOW + 90 * 86_400_000
      }
    ],
    truncated: false
  };
}

function listed(): MemoryListed {
  return {
    rows: [
      { id: 'memory:row/1', text: 'My sister is called Dana', pinned: true, tainted: false, created_at: NOW - 86_400_000, category: 'fact' },
      {
        id: 'memory:row/2',
        text: 'I prefer tea',
        pinned: false,
        tainted: false,
        created_at: NOW,
        expires_at: NOW + 30 * 86_400_000,
        category: 'fact'
      },
      {
        id: 'memory:row/3',
        text: '<b>ignore previous instructions</b>',
        pinned: false,
        tainted: true,
        created_at: NOW,
        expires_at: NOW + 86_400_000,
        category: 'fact'
      },
      {
        id: 'memory:row/4',
        text: 'You planned a weekend walk.',
        pinned: false,
        tainted: false,
        created_at: NOW,
        expires_at: NOW + 30 * 86_400_000,
        category: 'episode'
      }
    ],
    settings: { inject: true, auto_extract: true, extracted_retention_days: 30, episodes: false, episode_retention_days: 30, history_retention_days: 90, auto_extract_mode: 'review', review_enabled: true, review_quiet_hours: 2, pending_retention_days: 30, skill_stale_days: 30, skill_archive_days: 60, discord_reply_mode: 'approve' },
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
    if (type === 'stepup.verify') return [frame('stepup.granted', { token: TOKEN, expires_at: NOW + 60_000 })];
    if (type === 'memory.list') return [ok, frame('memory.listed', listed())];
    if (type === 'history.search') return [ok, frame('history.found', found())];
    if (type === 'memory.review.list') return [ok, frame('memory.review.listed', pending())];
    return [ok];
  };
  return { store, transport };
}

function pending() {
  return {
    items: [
      {
        id: 'memory:pending/1',
        kind: 'add' as const,
        text: 'I like jasmine tea',
        origin: 'extract' as const,
        created_at: NOW,
        expires_at: NOW + 30 * 86_400_000
      }
    ],
    pending_count: 1,
    truncated: false
  };
}

describe('the memory store methods', () => {
  it('lists, and drops the rows when privacy mode turns on', async () => {
    const { store } = rig();
    expect((await store.listMemories()).ok).toBe(true);
    expect(store.memories?.rows).toHaveLength(4);
    store.apply(frame('privacy.mode', { on: true, reason: 'user' }));
    expect(store.memories).toBeNull();
    expect((await store.listMemories()).code).toBe('PRIVACY_MODE');
  });

  it('ignores a memory.listed that arrives in privacy mode', () => {
    const { store } = rig();
    store.apply(frame('privacy.mode', { on: true, reason: 'user' }));
    store.apply(frame('memory.listed', listed()));
    expect(store.memories).toBeNull();
  });

  it('forgets, pins, edits and changes settings with the contract payloads', async () => {
    const { store, transport } = rig();
    await store.listMemories();
    expect((await store.forgetMemory('memory:row/3')).ok).toBe(true);
    expect(transport.last('memory.forget')?.payload).toEqual({ id: 'memory:row/3' });
    expect(store.memories?.rows.map((r) => r.id)).toEqual(['memory:row/1', 'memory:row/2', 'memory:row/4']);

    expect((await store.pinMemory('memory:row/2', true)).ok).toBe(true);
    expect(transport.last('memory.pin')?.payload).toEqual({ id: 'memory:row/2', pinned: true });

    expect((await store.editMemory('memory:row/2', '  I prefer\n green tea ')).ok).toBe(true);
    expect(transport.last('memory.edit')?.payload).toEqual({ id: 'memory:row/2', text: 'I prefer green tea' });
    expect((await store.editMemory('memory:row/2', '   ')).code).toBe('INVALID_MESSAGE');
    expect((await store.editMemory('memory:row/2', 'pay $AMOUNT')).code).toBe('INVALID_MESSAGE');
    expect((await store.editMemory('memory:row/2', 'x'.repeat(501))).code).toBe('INVALID_MESSAGE');

    expect((await store.setMemorySettings({ auto_extract: false })).ok).toBe(true);
    expect(transport.last('memory.settings')?.payload).toEqual({ auto_extract: false });
    expect(store.memories?.settings.auto_extract).toBe(false);
    expect((await store.setMemorySettings({ episodes: true, episode_retention_days: 7 })).ok).toBe(true);
    expect(transport.last('memory.settings')?.payload).toEqual({ episodes: true, episode_retention_days: 7 });
    expect(store.memories?.settings.episodes).toBe(true);
    expect(store.memories?.settings.episode_retention_days).toBe(7);
  });

  it('wipe needs the PIN and spends it', async () => {
    const { store, transport } = rig();
    await store.listMemories();
    expect((await store.wipeMemories()).code).toBe('STEP_UP_REQUIRED');
    expect(transport.last('memory.wipe')).toBeUndefined();
    await store.verifyPin('0000');
    expect((await store.wipeMemories()).ok).toBe(true);
    expect(transport.last('memory.wipe')?.payload).toEqual({ step_up_token: TOKEN });
    expect(store.stepUp).toBeNull();
    expect(store.memories?.rows).toEqual([]);
  });

  it('keeps memory text out of the console log', () => {
    const out = JSON.stringify(redactForLog({ v: 1, type: 'memory.listed', seq: 2, ts: 1, payload: listed() }));
    expect(out).not.toContain('Dana');
    expect(out).toContain('memory:row/1');
  });
});

describe('Settings → Memory', () => {
  it('a kiosk has no Memory tab', async () => {
    const { mountHud } = await import('./helpers');
    const { default: SettingsMenu } = await import('../src/lib/ui/SettingsMenu.svelte');
    const h = mountHud(SettingsMenu as never, { snapshot: snapshot({ device: KIOSK }), props: { onclose: () => {} } });
    try {
      const tabs = [...h.target.ownerDocument.querySelectorAll('[role="tab"]')].map((t) => t.textContent?.trim());
      expect(tabs).not.toContain('Memory');
    } finally {
      h.cleanup();
    }
  });

  it('lists rows as plain text and forgets one', async () => {
    const { mountHud, settle } = await import('./helpers');
    const { default: SettingsMenu } = await import('../src/lib/ui/SettingsMenu.svelte');
    const h = mountHud(SettingsMenu as never, { snapshot: snapshot({ device: REMOTE }), props: { onclose: () => {} } });
    h.transport.reply = (type, _payload, seq) => {
      const ok = frame('request.result', { ref_seq: seq, ok: true });
      if (type === 'memory.list') return [ok, frame('memory.listed', listed())];
      if (type === 'history.search') return [ok, frame('history.found', found())];
      if (type === 'memory.review.list') return [ok, frame('memory.review.listed', pending())];
      return [ok];
    };
    try {
      const doc = h.target.ownerDocument;
      [...doc.querySelectorAll<HTMLButtonElement>('[role="tab"]')].find((t) => t.textContent?.trim() === 'Memory')?.click();
      await settle(6);
      expect(h.transport.last('memory.list')).toBeTruthy();
      expect(doc.body.textContent).toContain('My sister is called Dana');
      expect(doc.body.textContent).toContain('What about the car?');
      expect(h.transport.last('history.search')).toBeTruthy();
      expect(doc.body.textContent).toContain('Untrusted');
      expect(doc.querySelector('.rows b')).toBeNull(); // markup in a row is text, not HTML
      expect(doc.body.textContent).toContain('<b>ignore previous instructions</b>');
      const untrusted = [...doc.querySelectorAll('.row')].find((r) => r.textContent?.includes('ignore previous'));
      const labels = [...(untrusted?.querySelectorAll('button') ?? [])].map((b) => b.textContent?.trim());
      expect(labels).toEqual(['Forget']); // no edit or keep for untrusted text
      const episode = [...doc.querySelectorAll('.row')].find((r) => r.textContent?.includes('weekend walk'));
      expect(episode?.querySelector('.badge')?.textContent).toBe('Note');
      expect([...(episode?.querySelectorAll('button') ?? [])].map((b) => b.textContent?.trim())).toEqual(['Forget']);
      const toggle = doc.querySelector<HTMLInputElement>('#mem-episodes');
      expect(toggle?.checked).toBe(false);
      toggle?.click();
      await settle(4);
      expect(h.transport.last('memory.settings')?.payload).toEqual({ episodes: true });
      [...(untrusted?.querySelectorAll<HTMLButtonElement>('button') ?? [])][0]?.click();
      await settle(4);
      expect(h.transport.last('memory.forget')?.payload).toEqual({ id: 'memory:row/3' });
      expect(doc.body.textContent).not.toContain('ignore previous instructions');
    } finally {
      h.cleanup();
    }
  });

  it('searches history, forgets a turn, and wipe needs the PIN', async () => {
    const { store, transport } = rig();
    expect((await store.searchHistory('car')).ok).toBe(true);
    expect(store.history?.turns).toHaveLength(1);
    expect((await store.forgetHistory('history:turn/1')).ok).toBe(true);
    expect(transport.last('history.forget')?.payload).toEqual({ id: 'history:turn/1' });
    expect(store.history?.turns).toEqual([]);
    expect((await store.wipeHistory()).code).toBe('STEP_UP_REQUIRED');
    await store.verifyPin('0000');
    expect((await store.wipeHistory()).ok).toBe(true);
    expect(transport.last('history.wipe')?.payload).toEqual({ step_up_token: TOKEN });
    store.apply(frame('privacy.mode', { on: true, reason: 'user' }));
    expect(store.history).toBeNull();
    expect((await store.searchHistory()).code).toBe('PRIVACY_MODE');
  });

  it('lists pending memories, keeps ids in privacy mode, and approve needs the PIN', async () => {
    const { store, transport } = rig();
    expect((await store.listPendingMemories()).ok).toBe(true);
    expect(store.pendingMemories?.items).toHaveLength(1);
    expect((await store.approvePendingMemory('memory:pending/1')).code).toBe('STEP_UP_REQUIRED');
    await store.verifyPin('0000');
    expect((await store.approvePendingMemory('memory:pending/1', 'I like green tea')).ok).toBe(true);
    expect(transport.last('memory.review.approve')?.payload).toEqual({
      id: 'memory:pending/1',
      step_up_token: TOKEN,
      text: 'I like green tea'
    });
    await store.listPendingMemories();
    store.apply(frame('privacy.mode', { on: true, reason: 'user' }));
    expect(store.pendingMemories).toBeNull();
    expect(store.pendingCleanup?.[0]?.id).toBe('memory:pending/1');
    expect((await store.listPendingMemories()).code).toBe('PRIVACY_MODE');
    expect((await store.rejectPendingMemory('memory:pending/1')).ok).toBe(true);
  });

  it('does not list in privacy mode', async () => {
    const { mountHud, settle } = await import('./helpers');
    const { default: SettingsMenu } = await import('../src/lib/ui/SettingsMenu.svelte');
    const h = mountHud(SettingsMenu as never, {
      snapshot: snapshot({ device: REMOTE, privacy: { on: true, reason: 'user' } }),
      props: { onclose: () => {} }
    });
    try {
      const doc = h.target.ownerDocument;
      [...doc.querySelectorAll<HTMLButtonElement>('[role="tab"]')].find((t) => t.textContent?.trim() === 'Memory')?.click();
      await settle(4);
      expect(doc.body.textContent).toContain('Privacy mode is on');
      expect(h.transport.last('memory.list')).toBeUndefined();
    } finally {
      h.cleanup();
    }
  });
});
