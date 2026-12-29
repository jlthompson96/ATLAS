// @vitest-environment jsdom
import { describe, expect, it } from 'vitest';
import type { SkillListed } from '../src/lib/generated/events';
import { redactForLog } from '../src/lib/protocol/messages';
import { HudStore } from '../src/lib/state/hud.svelte';
import { FakeTransport, NOW, frame, snapshot } from './helpers';

const TOKEN = 'tok_abcdefghijklmnop';
const REMOTE = { device_id: 'dev-remote', role: 'remote' as const, can_approve: true, can_unlock_portfolio: true };
const KIOSK = { device_id: 'k', role: 'kiosk' as const, can_approve: false, can_unlock_portfolio: false };

function listed(): SkillListed {
  return {
    skills: [
      {
        id: 'skill:row/1',
        name: 'check-weather',
        description: 'Look up the weather and say it briefly.',
        triggers: ["what's the weather"],
        keywords: ['weather'],
        steps: [
          { tool: 'get_time', instruction: 'Note the date.' },
          { tool: 'mcp_weather', instruction: 'Look up the forecast.' }
        ],
        parameters: [],
        status: 'draft',
        usage_count: 0,
        created_at: NOW,
        updated_at: NOW
      },
      {
        id: 'skill:row/2',
        name: 'hevy-last',
        description: 'Read the last workout.',
        triggers: ['last workout'],
        keywords: ['hevy'],
        steps: [
          { tool: 'get_time', instruction: 'Note the date.' },
          { tool: 'get_hevy', instruction: 'Read the last workout.' }
        ],
        parameters: [],
        status: 'active',
        usage_count: 2,
        created_at: NOW,
        updated_at: NOW
      }
    ],
    pending_count: 1,
    truncated: false,
    duplicates: []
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
    if (type === 'skill.list') return [ok, frame('skill.listed', listed())];
    return [ok];
  };
  return { store, transport };
}

describe('the skills store methods', () => {
  it('lists, and drops skills when privacy mode turns on', async () => {
    const { store } = rig();
    expect((await store.listSkills()).ok).toBe(true);
    expect(store.skills?.pending_count).toBe(1);
    store.apply(frame('privacy.mode', { on: true, reason: 'user' }));
    expect(store.skills).toBeNull();
    expect(store.skillCleanup?.map((s) => s.id)).toEqual(['skill:row/1', 'skill:row/2']);
    expect((await store.listSkills()).code).toBe('PRIVACY_MODE');
    expect((await store.rejectSkill('skill:row/1')).ok).toBe(true);
    expect(store.skillCleanup?.map((s) => s.id)).toEqual(['skill:row/2']);
  });

  it('keeps cleanup ids from a list that arrives after privacy starts', async () => {
    const { store, transport } = rig();
    store.apply(frame('privacy.mode', { on: true, reason: 'user' }));
    expect(store.skillCleanup).toBeNull();
    store.apply(frame('skill.listed', listed()));
    expect(store.skills).toBeNull();
    expect(store.skillCleanup?.map((s) => s.id)).toEqual(['skill:row/1', 'skill:row/2']);
    expect(transport.last('skill.list')).toBeUndefined();
  });

  it('marks an approved skill active before the next list', async () => {
    const { store } = rig();
    await store.listSkills();
    await store.verifyPin('0000');
    expect((await store.approveSkill('skill:row/1')).ok).toBe(true);
    expect(store.skills?.skills.find((s) => s.id === 'skill:row/1')?.status).toBe('active');
    store.apply(frame('privacy.mode', { on: true, reason: 'user' }));
    expect(store.skillCleanup?.find((s) => s.id === 'skill:row/1')?.status).toBe('active');
  });

  it('approve, edit and delete need the PIN and spend it', async () => {
    const { store, transport } = rig();
    await store.listSkills();
    expect((await store.approveSkill('skill:row/1')).code).toBe('STEP_UP_REQUIRED');
    await store.verifyPin('0000');
    expect((await store.approveSkill('skill:row/1')).ok).toBe(true);
    expect(transport.last('skill.approve')?.payload).toEqual({ id: 'skill:row/1', step_up_token: TOKEN });
    expect(store.stepUp).toBeNull();

    expect((await store.editSkill('skill:row/1', { description: 'Weather, briefly.' })).code).toBe('STEP_UP_REQUIRED');
    await store.verifyPin('0000');
    expect((await store.editSkill('skill:row/1', { description: 'Weather, briefly.' })).ok).toBe(true);

    expect((await store.deleteSkill('skill:row/2')).code).toBe('STEP_UP_REQUIRED');
    await store.verifyPin('0000');
    expect((await store.deleteSkill('skill:row/2')).ok).toBe(true);
  });

  it('keeps skill text out of the console log', () => {
    const out = JSON.stringify(redactForLog({ v: 1, type: 'skill.listed', seq: 2, ts: 1, payload: listed() }));
    expect(out).not.toContain('briefly');
    expect(out).not.toContain('forecast');
    expect(out).toContain('skill:row/1');
  });
});

describe('Settings → Skills', () => {
  it('a kiosk has no Skills tab', async () => {
    const { mountHud } = await import('./helpers');
    const { default: SettingsMenu } = await import('../src/lib/ui/SettingsMenu.svelte');
    const h = mountHud(SettingsMenu as never, { snapshot: snapshot({ device: KIOSK }), props: { onclose: () => {} } });
    try {
      const tabs = [...h.target.ownerDocument.querySelectorAll('[role="tab"]')].map((t) => t.textContent?.trim());
      expect(tabs.some((t) => t?.startsWith('Skills'))).toBe(false);
    } finally {
      h.cleanup();
    }
  });

  it('shows a pending badge and lists drafts as plain text', async () => {
    const { mountHud, settle } = await import('./helpers');
    const { default: SettingsMenu } = await import('../src/lib/ui/SettingsMenu.svelte');
    const h = mountHud(SettingsMenu as never, { snapshot: snapshot({ device: REMOTE }), props: { onclose: () => {} } });
    h.transport.reply = (type, _payload, seq) => {
      const ok = frame('request.result', { ref_seq: seq, ok: true });
      if (type === 'skill.list') return [ok, frame('skill.listed', listed())];
      return [ok];
    };
    try {
      const skillsTab = [...h.target.ownerDocument.querySelectorAll('[role="tab"]')].find((t) =>
        t.textContent?.includes('Skills')
      );
      skillsTab?.dispatchEvent(new MouseEvent('click', { bubbles: true }));
      await settle(6);
      expect(skillsTab?.textContent).toContain('1');
      expect(h.target.textContent).toContain('Look up the weather');
      expect(h.target.textContent).toContain('Pending drafts');
    } finally {
      h.cleanup();
    }
  });
});
