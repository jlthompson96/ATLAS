// @vitest-environment jsdom
import { afterEach, describe, expect, it, vi } from 'vitest';
import System from '../src/lib/panels/System.svelte';
import { parseHostProfile, PI_WRITE_BUDGET_MB, systemLabels } from '../src/lib/panels/hostview';
import { HOST_PROFILE_PATH, hostMachine, resetHostMachine } from '../src/lib/state/hostprofile';
import { mountHud, q, settle, type Harness } from './helpers';

const reply = (status: number, body: string): typeof fetch =>
  vi.fn(async () => new Response(body, { status })) as unknown as typeof fetch;

let h: Harness | null = null;
afterEach(() => {
  resetHostMachine();
  vi.unstubAllGlobals();
  h?.cleanup();
  h = null;
});

describe('whose figures the System panel shows (owner decision 2026-11-28)', () => {
  it('labels the Mac only when the dev server says so; anything else is the Pi', () => {
    expect(systemLabels('pi')).toEqual({ heading: 'Pi', budgetMb: PI_WRITE_BUDGET_MB });
    expect(systemLabels('mac')).toEqual({ heading: 'This Mac', budgetMb: null });
    expect(parseHostProfile({ machine: 'mac' })).toBe('mac');
    for (const other of [null, 'mac', [], {}, { machine: 'MAC' }, { machine: 'pi' }, { machine: ['mac'] }]) {
      expect(parseHostProfile(other)).toBe('pi');
    }
  });

  it('asks once, same-origin, and falls back to the Pi on every failure', async () => {
    const ok = reply(200, '{"machine":"mac"}');
    expect(await hostMachine(ok)).toBe('mac');
    expect(await hostMachine(reply(200, '{}'))).toBe('mac'); // cached for the page's lifetime
    expect(ok).toHaveBeenCalledTimes(1);
    expect(ok).toHaveBeenCalledWith(HOST_PROFILE_PATH, expect.objectContaining({ credentials: 'same-origin', redirect: 'error' }));

    const failures: (typeof fetch | undefined)[] = [
      undefined,
      reply(404, 'Not found'),
      reply(200, 'not json'),
      reply(200, JSON.stringify({ machine: 'mac', pad: 'x'.repeat(2000) })),
      vi.fn(async () => {
        throw new TypeError('offline');
      }) as unknown as typeof fetch
    ];
    for (const f of failures) {
      resetHostMachine();
      expect(await hostMachine(f)).toBe('pi');
    }
  });

  it('shows the Pi heading and the card budget when there is no profile (the Pi)', async () => {
    vi.stubGlobal('fetch', reply(404, 'Not found'));
    h = mountHud(System as never);
    await settle();
    expect(q(document.body, 'h3')?.textContent).toBe('Pi');
    expect(document.body.textContent).toContain(`/ ${PI_WRITE_BUDGET_MB} MB`);
    expect(q(document.body, 'meter#m-disk')).not.toBeNull();
  });

  it("shows the Mac's figures without the Pi's card budget on the dev Mac", async () => {
    vi.stubGlobal('fetch', reply(200, '{"machine":"mac"}'));
    h = mountHud(System as never);
    await settle();
    expect(q(document.body, 'h3')?.textContent).toBe('This Mac');
    expect(document.body.textContent).not.toContain(`/ ${PI_WRITE_BUDGET_MB} MB`);
    expect(document.body.textContent).toContain('37 MB');
    expect(q(document.body, 'meter#m-disk')).toBeNull();
    expect(q(document.body, 'meter#m-cpu')).not.toBeNull();
  });
});
