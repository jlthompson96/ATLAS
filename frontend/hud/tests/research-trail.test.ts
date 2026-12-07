// @vitest-environment jsdom
import { describe, expect, it } from 'vitest';
import type { TaskProgress, TaskTrail, TrailEntry } from '../src/lib/generated/events';
import { skipReason, trailLine, trailOffset } from '../src/lib/panels/trail';
import { NOW, frame, mountHud, settle, snapshot } from './helpers';

const TASK: TaskProgress = {
  task_id: 'task-abc123',
  kind: 'research',
  status: 'running',
  title: 'heat pumps',
  redacted: false,
  step: 2,
  budget: { steps: 25, time_s: 60, tokens: 0, bytes: 0 },
  used: { steps: 2, time_s: 3, tokens: 0, bytes: 0 },
  unattended: false
};

const [QUEUED, STARTED, SEARCH, FETCH, SKIP]: TrailEntry[] = [
  { at: NOW, step: 0, kind: 'queued' },
  { at: NOW + 100, step: 0, kind: 'started', unattended: false },
  { at: NOW + 1400, step: 1, kind: 'search', query: 'heat pumps', hits: 9, ms: 1260 },
  { at: NOW + 2200, step: 2, kind: 'fetch', url: 'https://en.wikipedia.org/wiki/Heat_pump', source_id: 'src-1', bytes: 41_872, ms: 800 },
  { at: NOW + 2900, step: 3, kind: 'skip', url: 'https://www.example.com/heat-pumps', code: 'REFUSED', http_status: 403, ms: 300 }
];
const ENTRIES = [QUEUED, STARTED, SEARCH, FETCH, SKIP] as TrailEntry[];

const trailFor = (entries: TrailEntry[], taskId = TASK.task_id): TaskTrail => ({ task_id: taskId, entries, truncated: false });

describe('trail lines (events.v1 1.12.0)', () => {
  it('says what each step did, with times since the start', () => {
    expect(trailOffset(NOW + 1400, NOW)).toBe('+1.4 s');
    expect(trailOffset(NOW + 125_000, NOW)).toBe('+2 min 05 s');
    expect(trailLine(SEARCH as TrailEntry)).toMatchObject({ label: 'searched', detail: '“heat pumps” · 9 results · 1.3 s', tone: 'ok' });
    expect(trailLine(FETCH as TrailEntry)).toMatchObject({
      label: 'fetched',
      url: 'https://en.wikipedia.org/wiki/Heat_pump',
      detail: '→ src-1 · 41 KB · 800 ms'
    });
    expect(trailLine(SKIP as TrailEntry)).toMatchObject({ label: 'skipped', detail: 'refused the request (HTTP 403) · 300 ms', tone: 'warn' });
    expect(skipReason('DENYLIST')).toBe('on the blocked-sites list');
    expect(skipReason('SOMETHING_NEW')).toBe('something new');
    expect(trailLine({ at: 1, step: 1, kind: 'search', query: 'x', code: 'SEARCH_FAILED' }).tone).toBe('danger');
    expect(trailLine({ at: 1, step: 6, kind: 'checked', counts: { claims: 6, verified: 5, sources: 4 } })).toMatchObject({
      detail: '5 of 6 quotes verified · from 4 sources',
      tone: 'warn'
    });
    expect(trailLine({ at: 1, step: 6, kind: 'summarized', fallback: false, ms: 20_600, counts: { statements: 8, linked: 8 } }).detail).toBe(
      '8 of 8 statements linked to a source · 20.6 s'
    );
    expect(trailLine({ at: 1, step: 6, kind: 'summarized', fallback: true }).tone).toBe('warn');
    expect(trailLine({ at: 1, step: 6, kind: 'finished', code: 'DONE', counts: { sources: 4 } }).detail).toBe('done · 4 sources');
    expect(trailLine({ at: 1, step: 2, kind: 'finished', code: 'NO_SOURCES' })).toMatchObject({ detail: 'failed: no usable sources', tone: 'danger' });
  });
});

describe('the research trail in the HUD', () => {
  it('opens from the Research panel, asks for the trail and shows addresses as plain text', async () => {
    const { default: Research } = await import('../src/lib/panels/Research.svelte');
    const h = mountHud(Research as never, { snapshot: snapshot({ tasks: [TASK] }) });
    h.transport.reply = (type, _p, seq) =>
      type === 'task.trail.get' ? [frame('request.result', { ref_seq: seq, ok: true }), frame('task.trail', trailFor(ENTRIES))] : [frame('request.result', { ref_seq: seq, ok: true })];
    try {
      const open = h.target.querySelector<HTMLButtonElement>('button[aria-label^="Research trail"]');
      expect(open?.textContent).toBe('heat pumps');
      open?.click();
      await settle();
      expect(h.transport.last('task.trail.get')?.payload).toEqual({ task_id: TASK.task_id });
      const dialog = document.querySelector('[role="dialog"]');
      expect(dialog?.textContent).toContain('searched');
      expect(dialog?.textContent).toContain('https://en.wikipedia.org/wiki/Heat_pump');
      expect(dialog?.textContent).toContain('refused the request (HTTP 403)');
      expect(dialog?.querySelectorAll('a').length).toBe(0); // never a link
      expect(dialog?.querySelectorAll('button[aria-label^="Copy address"]').length).toBe(2);
    } finally {
      h.cleanup();
      document.querySelectorAll('[role="dialog"]').forEach((d) => d.remove());
    }
  });

  it('asks again as the task moves, and stops once it has finished', async () => {
    const { default: Research } = await import('../src/lib/panels/Research.svelte');
    const h = mountHud(Research as never, { snapshot: snapshot({ tasks: [TASK] }) });
    try {
      h.target.querySelector<HTMLButtonElement>('button[aria-label^="Research trail"]')?.click();
      await settle();
      const asks = () => h.transport.sent.filter((s) => s.type === 'task.trail.get').length;
      expect(asks()).toBe(1);
      h.store.apply(frame('task.progress', { ...TASK, step: 3 }));
      await settle();
      expect(asks()).toBe(2);
      h.store.apply(frame('task.progress', { ...TASK, step: 4, status: 'done', result_ref: 'res-1' }));
      await settle();
      expect(asks()).toBe(3); // the last ask brings the final entry
      h.store.apply(frame('panel.update', { panel_id: 'weather', sensitivity: 'public', redacted: false, updated_at: NOW, data: {} } as never));
      await settle();
      expect(asks()).toBe(3);
    } finally {
      h.cleanup();
      document.querySelectorAll('[role="dialog"]').forEach((d) => d.remove());
    }
  });

  it('is not offered on the kiosk or in privacy mode, and privacy mode drops what was shown', async () => {
    const { default: Research } = await import('../src/lib/panels/Research.svelte');
    const kiosk = mountHud(Research as never, {
      snapshot: snapshot({ tasks: [TASK], device: { device_id: 'dev-kiosk', role: 'kiosk', can_approve: false, can_unlock_portfolio: false } })
    });
    const remote = mountHud(Research as never, { snapshot: snapshot({ tasks: [TASK] }) });
    try {
      expect(kiosk.store.canSeeTrail).toBe(false);
      expect(kiosk.target.querySelector('button[aria-label^="Research trail"]')).toBeNull();
      expect(kiosk.target.textContent).toContain('heat pumps');

      remote.store.apply(frame('task.trail', trailFor(ENTRIES)));
      expect(remote.store.trails[TASK.task_id]?.entries.length).toBe(5);
      remote.target.querySelector<HTMLButtonElement>('button[aria-label^="Research trail"]')?.click();
      await settle();
      expect(document.querySelector('[role="dialog"]')).not.toBeNull();
      remote.store.apply(frame('privacy.mode', { on: true, reason: 'user' }));
      await settle();
      expect(remote.store.trails).toEqual({});
      expect(document.querySelector('[role="dialog"]')).toBeNull();
      expect(remote.target.querySelector('button[aria-label^="Research trail"]')).toBeNull();
      remote.store.apply(frame('task.trail', trailFor(ENTRIES)));
      expect(remote.store.trails).toEqual({}); // ignored while privacy mode is on
    } finally {
      kiosk.cleanup();
      remote.cleanup();
      document.querySelectorAll('[role="dialog"]').forEach((d) => d.remove());
    }
  });
});
