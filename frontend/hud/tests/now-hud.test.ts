// @vitest-environment jsdom
import { afterEach, describe, expect, it } from 'vitest';
import Shell from '../src/lib/Shell.svelte';
import { humanReply } from '../src/lib/format/reply';
import { emailResourceId, withPin } from '../src/lib/pin';
import { fullSnapshot, REDACTED_PANELS } from './fixtures';
import { byText, mountHud, q, settle, type Harness } from './helpers';

describe('Now HUD: pin, mail states, portfolio empty, human replies', () => {
  let h: Harness | undefined;
  afterEach(() => h?.cleanup());

  it('maps a mail panel id to the index resource, never a subject', () => {
    expect(emailResourceId('m-aabbcc01')).toBe('gmail:msg/aabbcc01');
    expect(emailResourceId('Saturday plans?')).toBeNull();
    expect(withPin('Summarize this', 'gmail:msg/aabbcc01')).toContain('[[atlas-pin:gmail:msg/aabbcc01]]');
    expect(withPin('Summarize this', 'gmail:msg/aabbcc01')).not.toContain('Saturday');
    expect(withPin('x'.repeat(2000), 'gmail:msg/aabbcc01').length).toBeLessThanOrEqual(2000);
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
    const row = q(document.body, 'button[aria-label^="Pin email"]') as HTMLButtonElement;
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

  it('does not pin in privacy mode', async () => {
    const snap = fullSnapshot({
      privacy: { on: true, reason: 'user' },
      panels: REDACTED_PANELS
    });
    h = mountHud(Shell, { snapshot: snap });
    h.settings.viewportWidth = 1920;
    await settle();
    expect(q(document.body, 'button[aria-label^="Pin email"]')).toBeNull();
    expect(h.store.pin).toBeNull();
  });
});
