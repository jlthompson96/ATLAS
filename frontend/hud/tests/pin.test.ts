import { afterEach, describe, expect, it, vi } from 'vitest';
import { applyHudPin } from '../src/lib/pin';

afterEach(() => {
  vi.unstubAllGlobals();
});

describe('applyHudPin', () => {
  it('requires the server to echo a cleared pin', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => new Response(JSON.stringify({ ok: true, pin: 'gmail:msg/aabbcc01' }), { status: 200 }))
    );
    expect(await applyHudPin(null)).toBe(false);
  });

  it('treats a privacy 403 as a successful clear', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => new Response('Privacy mode is on', { status: 403 }))
    );
    expect(await applyHudPin(null)).toBe(true);
    expect(await applyHudPin('gmail:msg/aabbcc01')).toBe(false);
  });
});
