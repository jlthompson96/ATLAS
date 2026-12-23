// @vitest-environment jsdom
import { describe, expect, it } from 'vitest';
import { HudStore } from '../src/lib/state/hud.svelte';
import { FakeTransport, NOW, frame, snapshot } from './helpers';

const CONSENT = 'https://accounts.google.com/o/oauth2/v2/auth?client_id=fake.apps.googleusercontent.com&state=s';
const ADDRESS = 'http://127.0.0.1:50123/?state=s&code=fake-code-0123456789&scope=x';
const TOKEN = 'tok_abcdefghijklmnop';

function rig(consent = CONSENT) {
  const store = new HudStore(() => NOW);
  const t = new FakeTransport(store);
  store.attach(t);
  store.apply(frame('sync.snapshot', snapshot()));
  t.reply = (type, payload, seq) => {
    const p = payload as Record<string, unknown>;
    if (type === 'stepup.verify') return [frame('stepup.granted', { token: TOKEN, expires_at: NOW + 60_000 })];
    if (type === 'google.reauth' && p.step === 'start') {
      return [
        frame('request.result', { ref_seq: seq, ok: true }),
        frame('google.reauth.state', { flow_id: 'gr-0001', state: 'consent', consent_url: consent, expires_at: NOW + 600_000 })
      ];
    }
    if (type === 'google.reauth' && p.step === 'finish') {
      return [
        frame('request.result', { ref_seq: seq, ok: true }),
        frame('google.reauth.state', { flow_id: 'gr-0001', state: 'done', expires_at: NOW + 7 * 86_400_000 })
      ];
    }
    return [frame('request.result', { ref_seq: seq, ok: true })];
  };
  return { store, t };
}

describe('Google reconnect (events.v1 1.8.0)', () => {
  it('starts a flow and keeps only Google consent links', async () => {
    const { store, t } = rig();
    expect((await store.startReauth()).ok).toBe(true);
    expect(t.last('google.reauth')?.payload).toEqual({ step: 'start' });
    expect(store.reauth).toMatchObject({ state: 'consent', consent_url: CONSENT });
    const evil = rig('https://evil.example.com/o/oauth2/v2/auth?x=1');
    await evil.store.startReauth();
    expect(evil.store.reauth).toBeNull();
  });

  it('finish needs the PIN, checks the address before sending, and sends the token once', async () => {
    const { store, t } = rig();
    await store.startReauth();
    expect((await store.finishReauth('https://example.com/?state=s&code=c')).code).toBe('REAUTH_INVALID');
    expect((await store.finishReauth(ADDRESS)).code).toBe('STEP_UP_REQUIRED');
    expect(t.sent.filter((s) => s.type === 'google.reauth' && (s.payload as { step: string }).step === 'finish')).toHaveLength(0);
    expect((await store.verifyPin('0000')).ok).toBe(true);
    expect((await store.finishReauth(`  ${ADDRESS}\n`)).ok).toBe(true);
    expect(t.last('google.reauth')?.payload).toEqual({ step: 'finish', flow_id: 'gr-0001', redirect_url: ADDRESS, step_up_token: TOKEN });
    expect(store.stepUp).toBeNull();
    expect(store.reauth?.state).toBe('done');
  });

  it('cancel tells the server; a reconnect (snapshot) closes the flow', async () => {
    const { store, t } = rig();
    await store.startReauth();
    await store.cancelReauth();
    expect(t.last('google.reauth')?.payload).toEqual({ step: 'cancel', flow_id: 'gr-0001' });
    expect(store.reauth).toBeNull();
    await store.startReauth();
    store.apply(frame('sync.snapshot', snapshot()));
    expect(store.reauth).toBeNull();
  });
});

describe('the Reconnect button and dialog', () => {
  const email = (status: 'ok' | 'expiring' | 'expired') => ({
    panel_id: 'email' as const,
    sensitivity: 'secret' as const,
    redacted: false,
    updated_at: NOW,
    data: { unread: 0, auth: { status, expires_at: Date.now() + 3_600_000 }, items: [] }
  });

  it('shows Reconnect when the sign-in is ending, only on devices that may approve', async () => {
    const { mountHud } = await import('./helpers');
    const { default: Email } = await import('../src/lib/panels/Email.svelte');
    const named = (root: HTMLElement, label: string) =>
      [...root.querySelectorAll('button')].some((b) => b.textContent === label);
    for (const [status, device, shown] of [
      ['expiring', 'remote', true],
      ['expired', 'remote', true],
      ['ok', 'remote', false],
      ['expiring', 'kiosk', false]
    ] as const) {
      const dev = { device_id: 'd', role: device, can_approve: device === 'remote', can_unlock_portfolio: false };
      const h = mountHud(Email as never, { snapshot: snapshot({ device: dev, panels: [email(status)] }) });
      try {
        const label = status === 'expired' ? 'Re-authorize' : 'Reconnect';
        expect(named(h.target, label)).toBe(shown);
      } finally {
        h.cleanup();
      }
    }
  });

  it('offers the consent link in a new tab and asks for the PIN on Finish', async () => {
    const { mountHud, settle } = await import('./helpers');
    const { default: ReauthDialog } = await import('../src/lib/panels/ReauthDialog.svelte');
    const h = mountHud(ReauthDialog as never);
    try {
      h.store.apply(frame('google.reauth.state', { flow_id: 'gr-0001', state: 'consent', consent_url: CONSENT, expires_at: Date.now() + 600_000 }));
      await settle();
      const opened: unknown[][] = [];
      const realOpen = window.open;
      window.open = ((...args: unknown[]) => {
        opened.push(args);
        return null;
      }) as typeof window.open;
      try {
        [...h.target.ownerDocument.querySelectorAll('button')].find((b) => b.textContent === 'Open Google sign-in')?.click();
      } finally {
        window.open = realOpen;
      }
      expect(opened).toEqual([[CONSENT, '_blank', 'noopener,noreferrer']]);
      const input = h.target.ownerDocument.querySelector<HTMLInputElement>('#reauth-address');
      if (!input) throw new Error('no address field');
      input.value = ADDRESS;
      input.dispatchEvent(new Event('input'));
      h.target.ownerDocument.querySelector<HTMLFormElement>('#reauth-address')?.form?.requestSubmit();
      await settle();
      expect(h.target.ownerDocument.body.textContent).toContain('PIN to reconnect Google');
      expect(h.transport.last('google.reauth')).toBeUndefined();
    } finally {
      h.cleanup();
    }
  });
});
