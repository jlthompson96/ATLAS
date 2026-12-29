// @vitest-environment jsdom
import { describe, expect, it } from 'vitest';
import type { JobListed } from '../src/lib/generated/events';
import { redactForLog } from '../src/lib/protocol/messages';
import { HudStore } from '../src/lib/state/hud.svelte';
import { FakeTransport, NOW, frame, snapshot } from './helpers';

const TOKEN = 'tok_abcdefghijklmnop';
const REMOTE = { device_id: 'dev-remote', role: 'remote' as const, can_approve: true, can_unlock_portfolio: true };
const KIOSK = { device_id: 'k', role: 'kiosk' as const, can_approve: false, can_unlock_portfolio: false };

function listed(): JobListed {
  return {
    jobs: [
      {
        id: 'job:row/1',
        kind: 'reminder',
        title: 'renew the registration',
        prompt: 'renew the registration',
        recurrence: 'once',
        hour: 9,
        minute: 0,
        weekday: 4,
        next_run_at: NOW,
        status: 'pending',
        needs_model: false,
        created_at: NOW,
        updated_at: NOW
      },
      {
        id: 'job:row/2',
        kind: 'briefing',
        title: 'Give me a briefing',
        prompt: 'Give me a briefing',
        recurrence: 'weekdays',
        hour: 8,
        minute: 0,
        next_run_at: NOW,
        status: 'active',
        needs_model: true,
        created_at: NOW,
        updated_at: NOW
      }
    ],
    pending_count: 1,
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
    if (type === 'job.list') return [ok, frame('job.listed', listed())];
    return [ok];
  };
  return { store, transport };
}

describe('the jobs store methods', () => {
  it('lists, and drops jobs when privacy mode turns on', async () => {
    const { store } = rig();
    expect((await store.listJobs()).ok).toBe(true);
    expect(store.jobs?.pending_count).toBe(1);
    store.apply(frame('privacy.mode', { on: true, reason: 'user' }));
    expect(store.jobs).toBeNull();
    expect(store.jobCleanup?.map((j) => j.id)).toEqual(['job:row/1', 'job:row/2']);
    expect((await store.listJobs()).code).toBe('PRIVACY_MODE');
    expect((await store.pauseJob('job:row/2', true)).ok).toBe(true);
    expect(store.jobCleanup?.find((j) => j.id === 'job:row/2')?.status).toBe('paused');
  });

  it('approve, edit and delete need the PIN; pause does not', async () => {
    const { store, transport } = rig();
    await store.listJobs();
    expect((await store.approveJob('job:row/1')).code).toBe('STEP_UP_REQUIRED');
    await store.verifyPin('0000');
    expect((await store.approveJob('job:row/1')).ok).toBe(true);
    expect(transport.last('job.approve')?.payload).toEqual({ id: 'job:row/1', step_up_token: TOKEN });
    expect(store.stepUp).toBeNull();

    expect((await store.pauseJob('job:row/2', true)).ok).toBe(true);
    expect(transport.last('job.pause')?.payload).toEqual({ id: 'job:row/2', paused: true });

    expect((await store.deleteJob('job:row/2')).code).toBe('STEP_UP_REQUIRED');
    await store.verifyPin('0000');
    expect((await store.deleteJob('job:row/2')).ok).toBe(true);
  });

  it('shows a job notice unless privacy mode is on', () => {
    const { store } = rig();
    store.apply(frame('job.notice', { job_id: 'job:row/1', kind: 'reminder', level: 'info', text: 'renew the registration' }));
    expect(store.notices.some((n) => n.text.includes('registration'))).toBe(true);
    store.apply(frame('privacy.mode', { on: true, reason: 'user' }));
    const before = store.notices.length;
    store.apply(frame('job.notice', { job_id: 'job:row/1', kind: 'reminder', level: 'info', text: 'secret reminder' }));
    expect(store.notices.length).toBe(before);
  });

  it('keeps job text out of the console log', () => {
    const out = JSON.stringify(redactForLog({ v: 1, type: 'job.listed', seq: 2, ts: 1, payload: listed() }));
    expect(out).not.toContain('registration');
    expect(out).toContain('job:row/1');
  });
});

describe('Settings → Jobs', () => {
  it('a kiosk has no Jobs tab', async () => {
    const { mountHud } = await import('./helpers');
    const { default: SettingsMenu } = await import('../src/lib/ui/SettingsMenu.svelte');
    const h = mountHud(SettingsMenu as never, { snapshot: snapshot({ device: KIOSK }), props: { onclose: () => {} } });
    try {
      const tabs = [...h.target.ownerDocument.querySelectorAll('[role="tab"]')].map((t) => t.textContent?.trim());
      expect(tabs.some((t) => t?.startsWith('Jobs'))).toBe(false);
    } finally {
      h.cleanup();
    }
  });

  it('shows a pending badge and lists jobs as plain text', async () => {
    const { mountHud, settle } = await import('./helpers');
    const { default: SettingsMenu } = await import('../src/lib/ui/SettingsMenu.svelte');
    const h = mountHud(SettingsMenu as never, { snapshot: snapshot({ device: REMOTE }), props: { onclose: () => {} } });
    h.transport.reply = (type, _payload, seq) => {
      const ok = frame('request.result', { ref_seq: seq, ok: true });
      if (type === 'job.list') return [ok, frame('job.listed', listed())];
      if (type === 'skill.list') return [ok, frame('skill.listed', { skills: [], pending_count: 0, truncated: false, duplicates: [] })];
      if (type === 'memory.review.list') return [ok, frame('memory.review.listed', { items: [], pending_count: 0, truncated: false })];
      return [ok];
    };
    try {
      const jobsTab = [...h.target.ownerDocument.querySelectorAll('[role="tab"]')].find((t) => t.textContent?.includes('Jobs'));
      jobsTab?.dispatchEvent(new MouseEvent('click', { bubbles: true }));
      await settle(6);
      expect(jobsTab?.textContent).toContain('1');
      expect(h.target.textContent).toContain('renew the registration');
      expect(h.target.textContent).toContain('Pending');
    } finally {
      h.cleanup();
    }
  });
});
