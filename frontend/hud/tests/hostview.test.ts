import { describe, expect, it } from 'vitest';
import { linkBadge, powerBadge, writesLabel } from '../src/lib/panels/hostview';
import type { HostStatus } from '../src/lib/generated/events';

const host = (link: string): HostStatus =>
  ({
    pi: { cpu_pct: 1, ram_pct: 1, temp_c: 40, disk_write_mb_24h: 1 },
    llm: { power: 'up', link, service: 'ready' },
    voice: { status: 'ok', wake_word: 'off' }
  }) as HostStatus;

describe('host badges never claim more than the HUD was told', () => {
  it('says UNKNOWN, not DOWN, before any host status arrives (2026-11-25)', () => {
    expect(linkBadge(null)).toMatchObject({ glyph: '?', text: 'LINK: UNKNOWN', tone: 'muted' });
    expect(linkBadge(null).tip.length).toBeGreaterThan(10);
    expect(powerBadge(null).text).toBe('HOST: UNKNOWN');
    expect(powerBadge(null).tip.length).toBeGreaterThan(10);
  });

  it('shows the tunnel as reported', () => {
    expect(linkBadge(host('up')).text).toBe('LINK: WG ✓');
    expect(linkBadge(host('down'))).toMatchObject({ glyph: '✗', text: 'LINK: DOWN ✗', tone: 'danger' });
    expect(linkBadge(host('sideways')).text).toBe('LINK: DOWN ✗'); // an unknown value is not "up"
  });
});

describe('the disk-write label names the window atlas-core measured (events.v1 1.11.0)', () => {
  const pi = (disk_write_window?: string): HostStatus['pi'] =>
    ({ cpu_pct: 1, ram_pct: 1, temp_c: 40, disk_write_mb_24h: 297, disk_write_window }) as HostStatus['pi'];

  it('says since boot while the machine has been up under a day', () => {
    expect(writesLabel(pi('since_boot'))).toBe('Writes since boot');
  });

  it('says 24 h for a real day, and a daily average after an atlas-core restart', () => {
    expect(writesLabel(pi('last_24h'))).toBe('Writes 24 h');
    expect(writesLabel(pi('daily_average'))).toBe('Writes / day (avg)');
  });

  it('keeps the 24 h label for an older atlas-core, an unknown value, or no status yet', () => {
    expect(writesLabel(pi())).toBe('Writes 24 h');
    expect(writesLabel(pi('sideways'))).toBe('Writes 24 h');
    expect(writesLabel(undefined)).toBe('Writes 24 h');
  });
});
