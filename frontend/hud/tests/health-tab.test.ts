// @vitest-environment jsdom
import { describe, expect, it } from 'vitest';
import type { HealthListed } from '../src/lib/generated/events';
import { HudStore } from '../src/lib/state/hud.svelte';
import { FakeTransport, NOW, frame, snapshot } from './helpers';

const TOKEN = 'tok_abcdefghijklmnop';
const REMOTE = { device_id: 'dev-remote', role: 'remote' as const, can_approve: true, can_unlock_portfolio: true };
const KIOSK = { device_id: 'k', role: 'kiosk' as const, can_approve: false, can_unlock_portfolio: false };

function listed(reduced = false): HealthListed {
  return {
    overall: 'warn',
    reduced,
    collected_at: NOW,
    pi: { cpu_pct: 12, ram_pct: 41, temp_c: 58.5, uptime_s: 3600, disk_free_mb: 12000, disk_total_mb: 29000 },
    desktop: { power: 'asleep', hostd: 'unreachable', expected_up: false },
    tunnel: { interface: 'up' },
    llm: { service: 'unknown', latency_samples: 4, latency_p50_ms: 800, latency_p95_ms: 1500 },
    jobs: { failed_count: 1, given_up_count: 1 },
    discord: { configured: true },
    incidents: [{ id: 'health:incident/1', kind: 'job_given_up', level: 'bad', started_at: NOW }],
    ...(reduced ? {} : { settings: { alerts_enabled: true, discord_configured: true } })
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
    if (type === 'health.get') return [ok, frame('health.listed', listed(role === 'kiosk'))];
    return [ok];
  };
  return { store, transport };
}

describe('the health store methods', () => {
  it('lists in privacy mode and keeps the snapshot', async () => {
    const { store } = rig();
    expect((await store.getHealth()).ok).toBe(true);
    expect(store.health?.overall).toBe('warn');
    store.apply(frame('privacy.mode', { on: true, reason: 'user' }));
    expect(store.health?.overall).toBe('warn');
    expect((await store.getHealth()).ok).toBe(true);
  });

  it('changing alerts needs the PIN', async () => {
    const { store, transport } = rig();
    expect((await store.setHealthAlerts(false)).code).toBe('STEP_UP_REQUIRED');
    await store.verifyPin('0000');
    expect((await store.setHealthAlerts(false)).ok).toBe(true);
    expect(transport.last('health.settings')?.payload).toEqual({ alerts_enabled: false, step_up_token: TOKEN });
  });
});

describe('Settings → Health', () => {
  it('kiosk and remote both see the Health tab', async () => {
    const { mountHud } = await import('./helpers');
    const { default: SettingsMenu } = await import('../src/lib/ui/SettingsMenu.svelte');
    for (const device of [REMOTE, KIOSK]) {
      const h = mountHud(SettingsMenu as never, { snapshot: snapshot({ device }), props: { onclose: () => {} } });
      try {
        const tabs = [...h.target.ownerDocument.querySelectorAll('[role="tab"]')].map((t) => t.textContent?.trim());
        expect(tabs.some((t) => t === 'Health')).toBe(true);
      } finally {
        h.cleanup();
      }
    }
  });

  it('shows the snapshot as plain text', async () => {
    const { mountHud, settle } = await import('./helpers');
    const { default: SettingsMenu } = await import('../src/lib/ui/SettingsMenu.svelte');
    const h = mountHud(SettingsMenu as never, { snapshot: snapshot({ device: REMOTE }), props: { onclose: () => {} } });
    h.transport.reply = (type, _payload, seq) => {
      const ok = frame('request.result', { ref_seq: seq, ok: true });
      if (type === 'health.get') return [ok, frame('health.listed', listed())];
      if (type === 'job.list') return [ok, frame('job.listed', { jobs: [], pending_count: 0, truncated: false })];
      if (type === 'skill.list') return [ok, frame('skill.listed', { skills: [], pending_count: 0, truncated: false, duplicates: [] })];
      if (type === 'memory.review.list') return [ok, frame('memory.review.listed', { items: [], pending_count: 0, truncated: false })];
      return [ok];
    };
    try {
      const tab = [...h.target.ownerDocument.querySelectorAll('[role="tab"]')].find((t) => t.textContent?.includes('Health'));
      tab?.dispatchEvent(new MouseEvent('click', { bubbles: true }));
      await settle(6);
      expect(h.target.textContent).toContain('Overall: warn');
      expect(h.target.textContent).toContain('asleep');
      expect(h.target.textContent).toContain('p50 800');
    } finally {
      h.cleanup();
    }
  });
});
