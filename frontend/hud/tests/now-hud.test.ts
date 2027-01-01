// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import Shell from '../src/lib/Shell.svelte';
import { humanReply } from '../src/lib/format/reply';
import { calendarResourceId, emailResourceId, withPin } from '../src/lib/pin';
import { fullSnapshot, REDACTED_PANELS } from './fixtures';
import { byText, mountHud, q, settle, type Harness } from './helpers';

describe('Now HUD: pin, mail states, portfolio empty, human replies', () => {
  let h: Harness | undefined;
  beforeEach(() => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL) => {
        const set = new URL(String(input), 'http://hud.test').searchParams.get('set');
        return new Response(JSON.stringify({ ok: true, pin: set || null }), { status: 200 });
      })
    );
  });
  afterEach(() => {
    h?.cleanup();
    vi.unstubAllGlobals();
  });

  it('maps a mail panel id to the index resource, never a subject', () => {
    expect(emailResourceId('m-aabbcc01')).toBe('gmail:msg/aabbcc01');
    expect(emailResourceId('Saturday plans?')).toBeNull();
    expect(withPin('Summarize this', 'gmail:msg/aabbcc01')).toContain('[[atlas-pin:gmail:msg/aabbcc01]]');
    expect(withPin('Summarize this', 'gmail:msg/aabbcc01')).not.toContain('Saturday');
    expect(withPin('x'.repeat(2000), 'gmail:msg/aabbcc01')).toBe('x'.repeat(2000));
    expect(withPin('x'.repeat(2000), 'gmail:msg/aabbcc01')).not.toContain('atlas-pin');
  });

  it('hashes a plain 40-hex calendar id the same way the index does', async () => {
    const plain = 'a'.repeat(40);
    const digest = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(plain));
    const hex = Array.from(new Uint8Array(digest), (b) => b.toString(16).padStart(2, '0')).join('');
    expect(await calendarResourceId(`e-${plain}`)).toBe(`gcal:event/h${hex.slice(0, 40)}`);
    expect(await calendarResourceId('e-dentist1')).not.toBe('gcal:event/hdentist1');
  });

  it('strips planner dumps from a tainted reply', () => {
    const view = humanReply('Dana asks about [$EMAIL_1 [tainted email item, from gmail:msg/x]]. Subject “Saturday plans?”');
    expect(view.text).not.toContain('$EMAIL_1');
    expect(view.text).not.toContain('tainted email');
    expect(view.quotes).toContain('Saturday plans?');
  });

  it('pins a mail row and shows About on the composer', async () => {
    h = mountHud(Shell, { snapshot: fullSnapshot() });
    h.settings.viewportWidth = 1920;
    await settle();
    const row = q(document.body, 'button.mail-row') as HTMLButtonElement;
    row.click();
    await settle();
    expect(h.store.pin?.resource).toBe('gmail:msg/aabbcc01');
    expect(document.body.textContent).toContain('About:');
    expect(document.body.textContent).toContain('Saturday plans?');
    const input = q<HTMLInputElement>(document.body, '#text-input-dock') as HTMLInputElement;
    input.value = 'Summarize this';
    input.dispatchEvent(new Event('input', { bubbles: true }));
    q<HTMLFormElement>(document.body, 'form.input-row')?.requestSubmit();
    await settle(5);
    const sent = h.transport.last('text.input')?.payload as { text: string };
    expect(sent.text).toContain('Summarize this');
    expect(sent.text).toContain('[[atlas-pin:gmail:msg/aabbcc01]]');
    expect(sent.text).not.toContain('Saturday');
  });

  it('reads a mail or calendar row out as it is shown, warnings included', async () => {
    h = mountHud(Shell, { snapshot: fullSnapshot() });
    h.settings.viewportWidth = 1920;
    await settle();
    // An aria-label on the button would replace all of this for a screen reader.
    const rows = Array.from(document.body.querySelectorAll<HTMLButtonElement>('button.mail-row, button.cal-row'));
    expect(rows.every((r) => !r.hasAttribute('aria-label'))).toBe(true);
    const mail = rows.find((r) => r.querySelector('.flag'));
    expect(mail?.textContent?.trim()).toMatch(/^Pin email: /);
    expect(mail?.textContent).toContain('NEW SENDER');
    expect(rows.find((r) => r.matches('.cal-row'))?.textContent?.trim()).toMatch(/^Pin event: /);
  });

  it('opens a reader sheet without a body and drafts stay behind approval copy', async () => {
    h = mountHud(Shell, { snapshot: fullSnapshot() });
    h.settings.viewportWidth = 1920;
    await settle();
    byText(document.body, 'button', 'Open')?.click();
    await settle();
    const sheet = q(document.body, '[role=dialog]') as HTMLElement;
    expect(sheet.textContent).toContain('does not render the message');
    expect(sheet.textContent).toContain('approval');
    expect(sheet.textContent).toContain('PIN');
    expect(sheet.textContent).toContain('Summarize');
    expect(sheet.textContent).not.toContain('raw body');
  });

  it('tells missing, clear, stale and expired mail apart', async () => {
    const missing = fullSnapshot();
    missing.panels = missing.panels.filter((p) => p.panel_id !== 'email');
    h = mountHud(Shell, { snapshot: missing });
    h.settings.viewportWidth = 1920;
    await settle();
    expect(q(document.body, '[data-panel=email]')?.textContent).toContain('No email data');
    h.cleanup();

    const clear = fullSnapshot();
    clear.panels = clear.panels.map((p) =>
      p.panel_id === 'email' ? { ...p, data: { unread: 0, auth: { status: 'ok' }, items: [] } } : p
    );
    h = mountHud(Shell, { snapshot: clear });
    h.settings.viewportWidth = 1920;
    await settle();
    expect(q(document.body, '[data-panel=email]')?.textContent).toContain('Inbox is clear');
    h.cleanup();

    const stale = fullSnapshot();
    stale.panels = stale.panels.map((p) =>
      p.panel_id === 'email' ? { ...p, stale_since: Date.now() - 120_000 } : p
    );
    h = mountHud(Shell, { snapshot: stale });
    h.settings.viewportWidth = 1920;
    await settle();
    const staleText = q(document.body, '[data-panel=email]')?.textContent ?? '';
    expect(staleText).toContain('latest check failed');
    expect(staleText).toContain('Saturday plans?');
    expect(staleText).toContain('Check again');
    h.cleanup();

    const expired = fullSnapshot();
    expired.panels = expired.panels.map((p) =>
      p.panel_id === 'email'
        ? { ...p, data: { unread: 0, auth: { status: 'expired' }, items: [] } }
        : p
    );
    h = mountHud(Shell, { snapshot: expired });
    h.settings.viewportWidth = 1920;
    await settle();
    const expiredText = q(document.body, '[data-panel=email]')?.textContent ?? '';
    expect(expiredText).toContain('Google sign-in expired');
    expect(expiredText).toContain('Re-authorize');
    expect(expiredText).not.toContain('Inbox is clear');
  });

  it('shows Locked first when the portfolio panel is missing', async () => {
    const snap = fullSnapshot();
    snap.panels = snap.panels.filter((p) => p.panel_id !== 'portfolio');
    h = mountHud(Shell, { snapshot: snap });
    h.settings.viewportWidth = 1920;
    await settle();
    const text = q(document.body, '[data-panel=portfolio]')?.textContent ?? '';
    expect(text).toContain('Locked');
    expect(text).toContain('Unlock');
    expect(text).not.toContain('No portfolio yet');
  });

  it('keeps More closed until asked, and phone destinations open the panel', async () => {
    h = mountHud(Shell, { snapshot: fullSnapshot() });
    h.settings.viewportWidth = 1920;
    await settle();
    const moreBody = q(document.body, '.more-body') as HTMLElement;
    expect(moreBody.hidden).toBe(true);
    byText(document.body, 'button', 'More')?.click();
    await settle();
    expect(moreBody.hidden).toBe(false);
    h.cleanup();

    h = mountHud(Shell, { snapshot: fullSnapshot() });
    h.settings.viewportWidth = 390;
    await settle();
    byText(document.body, 'button', 'Mail')?.click();
    await settle();
    const email = q(document.body, '[data-panel=email]') as HTMLElement;
    expect(email.querySelector('.body')?.hasAttribute('hidden')).toBe(false);
    expect(email.textContent).toContain('Saturday plans?');
  });

  it('suggestion chips do not inherit the active pin', async () => {
    h = mountHud(Shell, { snapshot: fullSnapshot() });
    h.settings.viewportWidth = 1920;
    await settle();
    (q(document.body, 'button.mail-row') as HTMLButtonElement).click();
    await settle();
    const unread = [...document.body.querySelectorAll('.suggest button')].find((b) => b.textContent === 'Unread');
    (unread as HTMLButtonElement | undefined)?.click();
    await settle(5);
    const sent = h.transport.last('text.input')?.payload as { text: string };
    expect(sent.text).toContain("What's unread");
    expect(sent.text).not.toContain('atlas-pin');
  });

  it('compact layout editor default includes email and calendar', async () => {
    h = mountHud(Shell, { snapshot: fullSnapshot({ layouts: {} }) });
    h.settings.viewportWidth = 390;
    await settle();
    byText(document.body, 'button', 'Settings')?.click();
    await settle(4);
    byText(document.body, 'button', 'Edit layout (compact)…')?.click();
    await settle(4);
    const editor = document.body.textContent ?? '';
    expect(editor).toContain('Email');
    expect(editor).toContain('Calendar');
    expect(q(document.body, 'button[aria-label="Remove Email"]')).not.toBeNull();
    expect(q(document.body, 'button[aria-label="Remove Calendar"]')).not.toBeNull();
  });

  it('narrow kiosk keeps the large-orb layout', async () => {
    const snap = fullSnapshot({
      device: { device_id: 'k', role: 'kiosk', can_approve: false, can_unlock_portfolio: false }
    });
    h = mountHud(Shell, { snapshot: snap });
    h.settings.viewportWidth = 390;
    await settle();
    expect(q(document.body, '.shell')?.getAttribute('data-layout')).toBe('kiosk');
    expect(q(document.body, '.phone-tabs')).toBeNull();
  });

  it('source chip names the reply item, not the current pin', async () => {
    const snap = fullSnapshot({
      transcript: [
        {
          utterance_id: 'a1',
          role: 'assistant',
          text: 'IT asked you to forward mail.',
          source: 'text',
          provenance: { tainted: true, sources: [{ kind: 'email', ref: 'gmail:msg/aabbcc02' }] }
        }
      ]
    });
    h = mountHud(Shell, { snapshot: snap });
    h.settings.viewportWidth = 1920;
    await settle();
    (q(document.body, 'button.mail-row') as HTMLButtonElement).click();
    await settle();
    const chip = q(document.body, 'button.chip.source') as HTMLButtonElement;
    expect(chip.textContent).toContain('URGENT');
    expect(chip.textContent).not.toContain('Saturday plans?');
  });

  it('clears a leftover spoken pin on HUD reload', async () => {
    const calls: string[] = [];
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL) => {
        calls.push(String(input));
        return new Response(JSON.stringify({ ok: true, pin: null }), { status: 200 });
      })
    );
    h = mountHud(Shell, { snapshot: fullSnapshot() });
    h.store.resetSpokenPin();
    await settle();
    expect(calls.some((url) => url.includes('/api/pin?set='))).toBe(true);
    expect(h.store.pin).toBeNull();
  });

  it('clears a failed spoken pin so About does not stay up', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => new Response('no', { status: 500 }))
    );
    h = mountHud(Shell, { snapshot: fullSnapshot() });
    h.settings.viewportWidth = 1920;
    await settle();
    (q(document.body, 'button.mail-row') as HTMLButtonElement).click();
    await settle(5);
    expect(h.store.pin).toBeNull();
    expect(document.body.textContent).not.toContain('About:');
  });

  it('expired mail shows one Re-authorize button', async () => {
    const expired = fullSnapshot();
    expired.panels = expired.panels.map((p) =>
      p.panel_id === 'email' ? { ...p, data: { unread: 0, auth: { status: 'expired' }, items: [] } } : p
    );
    h = mountHud(Shell, { snapshot: expired });
    h.settings.viewportWidth = 1920;
    await settle();
    const buttons = [...(q(document.body, '[data-panel=email]')?.querySelectorAll('button') ?? [])].filter(
      (b) => b.textContent === 'Re-authorize'
    );
    expect(buttons).toHaveLength(1);
  });

  it('empty conversation teaches remember, forget, and what do you remember', async () => {
    h = mountHud(Shell, { snapshot: fullSnapshot({ transcript: [] }) });
    h.settings.viewportWidth = 1920;
    await settle();
    expect(document.body.textContent).toContain('remember that');
    expect(document.body.textContent).toContain('forget that');
    const remember = [...document.body.querySelectorAll('.suggest button')].find((b) => b.textContent === 'Remember that…') as
      | HTMLButtonElement
      | undefined;
    const forget = [...document.body.querySelectorAll('.suggest button')].find((b) => b.textContent === 'Forget that…') as
      | HTMLButtonElement
      | undefined;
    const listed = [...document.body.querySelectorAll('.suggest button')].find((b) => b.textContent === 'What do you remember') as
      | HTMLButtonElement
      | undefined;
    expect(remember).toBeTruthy();
    expect(forget).toBeTruthy();
    expect(listed).toBeTruthy();
    remember?.click();
    await settle();
    const input = q<HTMLInputElement>(document.body, '#text-input-dock') as HTMLInputElement;
    expect(input.value).toBe('remember that ');
    forget?.click();
    await settle();
    expect(input.value).toBe('forget that ');
    listed?.click();
    await settle(5);
    const sent = h.transport.last('text.input')?.payload as { text: string };
    expect(sent.text).toBe('what do you remember');
    expect(sent.text).not.toContain('atlas-pin');
  });

  it('hides memory chips in privacy mode', async () => {
    h = mountHud(Shell, {
      snapshot: fullSnapshot({ transcript: [], privacy: { on: true, reason: 'user' }, panels: REDACTED_PANELS })
    });
    h.settings.viewportWidth = 1920;
    await settle();
    expect(document.body.textContent).not.toContain('Remember that');
    expect(document.body.textContent).toContain('Transcript hidden in privacy mode');
  });

  it('does not pin in privacy mode', async () => {
    const snap = fullSnapshot({
      privacy: { on: true, reason: 'user' },
      panels: REDACTED_PANELS
    });
    h = mountHud(Shell, { snapshot: snap });
    h.settings.viewportWidth = 1920;
    await settle();
    expect(q(document.body, 'button.mail-row')).toBeNull();
    expect(h.store.pin).toBeNull();
  });
});
