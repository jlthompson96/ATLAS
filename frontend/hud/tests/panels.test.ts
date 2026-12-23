// @vitest-environment jsdom
import { afterEach, describe, expect, it } from 'vitest';
import { decimalSign, formatDecimal, formatPct, safeText } from '../src/lib/format/text';
import Shell from '../src/lib/Shell.svelte';
import { localeTemperatureUnit, replyUnitsFor, resolveProfile, Settings } from '../src/lib/state/settings.svelte';
import { formatTemp, formatWind } from '../src/lib/panels/weather';
import { FALLBACK_LAYOUTS, sanitizeSlots } from '../src/lib/panels/registry';
import { ATTRIBUTION, fullSnapshot, TASKS } from './fixtures';
import { byText, frame, mountHud, q, settle, type Harness } from './helpers';

describe('money is a decimal string and never goes through floating point (§2.16)', () => {
  it('groups digits without parsing', () => {
    expect(formatDecimal('1234567.89')).toBe('1,234,567.89');
    expect(formatDecimal('-1234.5')).toBe('-1,234.50');
    expect(formatDecimal('0')).toBe('0.00');
    expect(formatDecimal('612.3800')).toBe('612.3800'); // keeps the server's digits
  });

  it('keeps precision a float would lose', () => {
    // 2^53 + 1 is not representable as a double; a string path preserves it.
    expect(formatDecimal('9007199254740993.01')).toBe('9,007,199,254,740,993.01');
    expect(Number('9007199254740993.01').toFixed(2)).not.toBe('9007199254740993.01');
  });

  it('refuses anything that is not a decimal string', () => {
    expect(formatDecimal(12.5)).toBe('—');
    expect(formatDecimal('1e9')).toBe('—');
    expect(formatDecimal('12,5')).toBe('—');
    expect(formatDecimal(undefined)).toBe('—');
  });

  it('reads the sign from the string', () => {
    expect([decimalSign('-0.01'), decimalSign('0.00'), decimalSign('12.3'), decimalSign('-0')]).toEqual([-1, 0, 1, 0]);
  });

  it('formats percentages (JSON numbers) with a sign and a real minus', () => {
    expect(formatPct(1.234)).toBe('+1.23%');
    expect(formatPct(-0.4)).toBe('−0.40%');
    expect(formatPct(0)).toBe('0.00%');
  });

  it('strips spoofing characters from untrusted text', () => {
    expect(safeText('a‮b​c\u0000d\te')).toBe('abcd\te');
    expect(safeText('x'.repeat(10), 5)).toBe('xxxx…');
  });
});

describe('profiles and layouts', () => {
  it('picks the profile from the device role and width', () => {
    expect(resolveProfile('auto', 'kiosk', 1920)).toBe('kiosk');
    expect(resolveProfile('auto', 'remote', 1920)).toBe('remote');
    expect(resolveProfile('auto', 'remote', 390)).toBe('compact');
    expect(resolveProfile('auto', 'kiosk', 1024)).toBe('kiosk');
    expect(resolveProfile('auto', 'kiosk', 390)).toBe('kiosk');
    expect(resolveProfile('compact', 'kiosk', 1920)).toBe('compact');
  });

  it('drops panel ids this build does not know (a newer minor revision)', () => {
    expect(sanitizeSlots({ top: 'clock', left: ['system', 'hologram' as never], right: [], bottom: 'future' as never })).toEqual({ top: 'clock', left: ['system'], right: [] });
  });

  it('compact default layout includes email and calendar', () => {
    expect(FALLBACK_LAYOUTS.compact.left).toContain('email');
    expect(FALLBACK_LAYOUTS.compact.left).toContain('calendar');
  });
});

describe('Shell with every panel', () => {
  let h: Harness | undefined;
  afterEach(() => h?.cleanup());

  async function shell(snap = fullSnapshot(), width = 1920) {
    h = mountHud(Shell, { snapshot: snap });
    h.settings.viewportWidth = width;
    await settle();
    return h;
  }
  const panel = (id: string) => q(document.body, `[data-panel=${id}]`) as HTMLElement;

  it('renders each default remote-layout panel', async () => {
    await shell();
    for (const id of ['email', 'calendar', 'portfolio', 'pending', 'transcript']) {
      expect(panel(id), id).not.toBeNull();
    }
    expect(document.body.textContent).not.toContain('Hey Atlas');
  });

  it('empty conversation copy is tap-to-talk, not a wake word', async () => {
    const snap = fullSnapshot({ transcript: [] });
    await shell(snap);
    expect(document.body.textContent).toContain('Hold Space or tap Talk');
    expect(document.body.textContent).toContain('remember that');
    expect(document.body.textContent).toContain('forget that');
    expect(document.body.textContent).toContain('what do you remember');
    expect(document.body.textContent).not.toContain('Hey Atlas');
  });

  it('shows the required Open-Meteo attribution on the weather panel', async () => {
    await shell();
    expect(panel('weather').textContent).toContain(ATTRIBUTION);
  });

  it('renders money exactly as the string the server sent', async () => {
    await shell();
    const text = panel('portfolio').textContent ?? '';
    expect(text).toContain('1,234,567.89');
    expect(text).toContain('-1,234.50');
    expect(text).toContain('45,000.10');
    expect(text).toContain('fund NAV as of 2026-11-14');
  });

  it('shows a locked portfolio with the unlock form, and sends only the passphrase', async () => {
    const snap = fullSnapshot();
    snap.panels = snap.panels.map((p) => (p.panel_id === 'portfolio' ? { ...p, data: { locked: true } } : p));
    await shell(snap);
    expect(panel('portfolio').textContent).toContain('LOCKED');
    expect(panel('portfolio').textContent).not.toContain('1,234,567');
    const input = q<HTMLInputElement>(panel('portfolio'), 'input[type=password]') as HTMLInputElement;
    input.value = 'atlas-mock';
    input.dispatchEvent(new Event('input', { bubbles: true }));
    q<HTMLFormElement>(panel('portfolio'), 'form')?.requestSubmit();
    await settle(5);
    expect(h?.transport.last('portfolio.unlock')?.payload).toEqual({ passphrase: 'atlas-mock' });
    expect(input.value).toBe(''); // not kept after sending
  });

  it('does not offer to unlock the portfolio on a kiosk', async () => {
    const snap = fullSnapshot({ device: { device_id: 'k', role: 'kiosk', can_approve: false, can_unlock_portfolio: false } });
    snap.panels = snap.panels.map((p) => (p.panel_id === 'portfolio' ? { ...p, data: { locked: true } } : p));
    await shell(snap, 1920);
    h?.settings.set({ profile: 'remote' }); // the kiosk layout has no portfolio panel by default
    await settle();
    expect(q(panel('portfolio'), 'input[type=password]')).toBeNull();
    expect(panel('portfolio').textContent).toContain("can't unlock");
  });

  it('labels delayed quotes and ETF proxies', async () => {
    await shell();
    const text = panel('markets').textContent ?? '';
    expect(text).toContain('DELAYED');
    expect(text).toContain('S&P 500 (ETF proxy)');
    expect(text).toContain('612.3800');
    expect(text).toContain('+0.42%');
    expect(text).toContain('−2.31%');
  });

  it('shows a clear failure when the audit chain is broken (PT-13)', async () => {
    const snap = fullSnapshot();
    snap.panels = snap.panels.map((p) =>
      p.panel_id === 'egress_audit' ? { ...p, data: { egress: { proxy: 'down', allowed_24h: 0, blocked_24h: 0 }, audit: { chain: 'broken', records_24h: 5 } } } : p
    );
    await shell(snap);
    const text = panel('egress_audit').textContent ?? '';
    expect(text).toContain('CHAIN ✗ BROKEN');
    expect(text).toContain('EGRESS PROXY DOWN');
    expect(panel('egress_audit').querySelector('[role=alert]')).not.toBeNull();
  });

  it('marks a failing source as stale', async () => {
    const snap = fullSnapshot();
    snap.panels = snap.panels.map((p) => (p.panel_id === 'markets' ? { ...p, stale_since: Date.now() - 600_000 } : p));
    await shell(snap);
    expect(panel('markets').textContent).toContain('STALE');
  });

  it('shows weekly Google re-authorization state', async () => {
    await shell();
    expect(panel('email').textContent).toContain('GOOGLE SIGN-IN EXPIRING');
  });

  it('lists research tasks and kills one on request', async () => {
    await shell();
    expect(panel('research').textContent).toContain('RISC-V vector extension status');
    expect(panel('research').textContent).toContain('LOW SOURCE COVERAGE');
    const kill = byText(panel('research'), 'button', /^Kill$/) as HTMLButtonElement;
    expect(kill.getAttribute('aria-label')).toContain('RISC-V vector extension status');
    kill.click();
    await settle();
    expect(h?.transport.last('task.kill')?.payload).toEqual({ task_id: TASKS[0]?.task_id });
    // A finished task has no kill button.
    expect(panel('research').querySelectorAll('button[aria-label^="Kill task"]')).toHaveLength(1);
  });

  it('shows alerts with a text label and shape, and lets them be dismissed', async () => {
    await shell();
    const alerts = q(document.body, '[aria-label=Alerts]') as HTMLElement;
    expect(alerts.textContent).toContain('WARNING');
    expect(alerts.textContent).toContain('Host degraded');
    byText(alerts, 'button', '✕')?.click();
    await settle();
    expect(q(document.body, '[aria-label=Alerts]')).toBeNull();
  });

  it('announces new alerts: polite for warnings, assertive for critical', async () => {
    await shell();
    h?.store.apply(frame('alert', { alert_id: 'x1', level: 'warn', code: 'PI_THERMAL', message: 'Pi at 78 C' }));
    h?.store.apply(frame('alert', { alert_id: 'x2', level: 'critical', code: 'AUDIT_CHAIN_BROKEN', message: 'Chain verification failed' }));
    await settle();
    expect(q(document.body, '[data-testid=live-polite]')?.textContent).toContain('Pi at 78 C');
    expect(q(document.body, '[data-testid=live-assertive]')?.textContent).toContain('AUDIT_CHAIN_BROKEN');
  });

  it('shows host problems as text: DEGRADED, BUSY, SIGNED OUT, VOICE UNAVAILABLE', async () => {
    const snap = fullSnapshot();
    snap.host = { ...snap.host, llm: { power: 'up', link: 'up', service: 'signed_out' }, voice: { status: 'unavailable', wake_word: 'off' } };
    await shell(snap);
    const text = document.body.textContent ?? '';
    expect(text).toContain('CORE OFFLINE · SIGNED OUT');
    expect(text).toContain('VOICE UNAVAILABLE · TYPE BELOW');
  });

  it('shows a disconnected banner when the socket drops', async () => {
    await shell();
    h?.store.setConnection('reconnecting');
    await settle();
    expect(document.body.textContent).toContain('RECONNECTING');
  });

  it('adapts to the three breakpoints (§4.2)', async () => {
    for (const [width, bp] of [[1920, 'wide'], [1000, 'medium'], [390, 'compact']] as const) {
      await shell(fullSnapshot(), width);
      expect(q(document.body, '.shell')?.getAttribute('data-bp')).toBe(bp);
      h?.cleanup();
    }
  });

  it('phone compact layout uses Talk / Mail / Today / Portfolio destinations', async () => {
    await shell(fullSnapshot(), 390);
    expect(q(document.body, '.shell')?.getAttribute('data-layout')).toBe('phone');
    expect(document.body.textContent).toContain('Talk');
    expect(document.body.textContent).toContain('Mail');
    byText(document.body, 'button', 'Mail')?.click();
    await settle();
    expect(panel('email')).not.toBeNull();
    expect(panel('email').textContent).toContain('Saturday plans?');
  });
});

describe('layout editing round-trips through layout.save', () => {
  let h: Harness | undefined;
  afterEach(() => h?.cleanup());

  it('sends the edited slots for the active profile and updates the local layout on success', async () => {
    h = mountHud(Shell, { snapshot: fullSnapshot({ layouts: { remote: { top: 'clock', left: ['system', 'weather'], right: ['pending'], bottom: 'transcript' } } }) });
    h.settings.viewportWidth = 1920;
    await settle();
    byText(document.body, 'button', 'Settings')?.click();
    await settle(4);
    byText(document.body, 'button', 'Edit layout')?.click();
    await settle(4);
    // Move Weather to the right column, remove System, add Markets on the left.
    (q(document.body, 'button[aria-label="Move Weather to the right column"]') as HTMLButtonElement).click();
    await settle();
    (q(document.body, 'button[aria-label="Remove System"]') as HTMLButtonElement).click();
    await settle();
    const add = q<HTMLSelectElement>(document.body, '#add-left') as HTMLSelectElement;
    add.value = 'markets';
    add.dispatchEvent(new Event('change', { bubbles: true }));
    await settle();
    byText(document.body, 'button', 'Save layout')?.click();
    await settle(5);
    const sent = h.transport.last('layout.save')?.payload;
    expect(sent).toEqual({ profile: 'remote', slots: { top: 'clock', bottom: 'transcript', left: ['markets'], right: ['pending', 'weather'] } });
    expect(h.store.layouts.remote?.left).toEqual(['markets']);
    expect(q(document.body, '#layout-title')).toBeNull(); // back on the settings dialog
  });
});

describe('temperature unit: the contract is Celsius, the viewer picks what to read', () => {
  it('converts and rounds, and never shows "-0°"', () => {
    expect(formatTemp(7.4)).toBe('7°');
    expect(formatTemp(7.4, 'f')).toBe('45°'); // 45.32
    expect(formatTemp(100, 'f')).toBe('212°');
    expect(formatTemp(-40, 'f')).toBe('-40°');
    expect(formatTemp(-17.8, 'f')).toBe('0°'); // -0.04 rounds to -0
    expect(formatTemp(-0.3)).toBe('0°');
    expect(formatTemp(Number.NaN, 'f')).toBe('—');
    expect(formatTemp(undefined, 'f')).toBe('—');
  });

  it('gives wind in mph with Fahrenheit and km/h with Celsius', () => {
    expect(formatWind(14, 'f')).toBe('9 mph'); // 8.7
    expect(formatWind(14, 'c')).toBe('14 km/h');
    expect(formatWind('14', 'f')).toBe('—');
  });

  it('maps the temperature unit to reply units (events.v1 1.17.0)', () => {
    expect(replyUnitsFor('f')).toBe('imperial');
    expect(replyUnitsFor('c')).toBe('metric');
  });

  it('reads the region from the browser language', () => {
    expect(localeTemperatureUnit('en-US')).toBe('f');
    expect(localeTemperatureUnit('es-US')).toBe('f');
    expect(localeTemperatureUnit('en-GB')).toBe('c');
    expect(localeTemperatureUnit('de-DE')).toBe('c');
    expect(localeTemperatureUnit('fr-CA')).toBe('c');
    expect(localeTemperatureUnit('')).toBe('c'); // unknown: Celsius
    expect(localeTemperatureUnit('not a locale')).toBe('c');
  });

  it('keeps the choice per browser and lets it override the locale', () => {
    const saved = new Map<string, string>();
    const storage = { getItem: (k: string) => saved.get(k) ?? null, setItem: (k: string, v: string) => void saved.set(k, v) };
    const first = new Settings(storage, 'en-GB');
    expect([first.temperature, first.temperatureUnit]).toEqual(['auto', 'c']);
    first.set({ temperature: 'f' });
    const again = new Settings(storage, 'en-GB');
    expect([again.temperature, again.temperatureUnit]).toEqual(['f', 'f']);
    again.set({ temperature: 'kelvin' as never }); // not a choice: back to automatic
    expect(again.temperature).toBe('auto');
    expect(new Settings(null, 'en-US').temperatureUnit).toBe('f');
  });

  it('shows the weather panel in the chosen unit', async () => {
    const h = mountHud(Shell, { snapshot: fullSnapshot() });
    try {
      h.settings.viewportWidth = 1920;
      h.settings.set({ temperature: 'f' });
      await settle();
      const weather = () => (q(document.body, '[data-panel=weather]') as HTMLElement).textContent ?? '';
      expect(weather()).toContain('45°F'); // 7.4 °C
      expect(weather()).toContain('52° / 39°'); // 11.2 and 3.9 °C
      expect(weather()).toContain('9 mph');
      h.settings.set({ temperature: 'c' });
      await settle();
      expect(weather()).toContain('7°C');
      expect(weather()).toContain('11° / 4°');
      expect(weather()).toContain('14 km/h');
    } finally {
      h.cleanup();
    }
  });
});

describe('transcript clear button', () => {
  it('clears the visible chat transcript and keeps cleared messages hidden across snapshots', async () => {
    const snap = fullSnapshot();
    const h = mountHud(Shell, { snapshot: snap });
    try {
      h.settings.viewportWidth = 1920;
      await settle();
      const log = () => (q(document.body, '[data-panel=transcript] [role=log]') as HTMLElement).textContent ?? '';
      expect(log()).toContain("what's in my inbox?");
      const clearBtn = byText(q(document.body, '[data-panel=transcript]')!, 'button', 'Clear') as HTMLButtonElement | null;
      expect(clearBtn).not.toBeNull();
      expect(clearBtn!.disabled).toBe(false);
      clearBtn!.click();
      await settle();
      expect(h.store.transcript).toEqual([]);
      expect(log()).toContain('No conversation yet');
      expect(clearBtn!.disabled).toBe(true);
      // Re-applying the same server snapshot keeps cleared entries hidden; a new message appears.
      h.store.applySnapshot(snap);
      await settle();
      expect(h.store.transcript).toEqual([]);
      h.store.apply({
        v: 1,
        seq: 10,
        ts: Date.now(),
        type: 'transcript.final',
        payload: { utterance_id: 'u-new', role: 'user', text: 'hello again', source: 'text' }
      });
      await settle();
      expect(log()).toContain('hello again');
    } finally {
      h.cleanup();
    }
  });
});
