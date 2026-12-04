import { describe, expect, it } from 'vitest';
import { builtLabel, RELEASE_LABEL, releaseLabel } from '../src/lib/release';

const NY = { locale: 'en-US', timeZone: 'America/New_York' };
const BUILT = '2026-12-04T18:45:00Z'; // 1:45 PM in New York

describe('release label (Settings → About)', () => {
  it('shows the release number, the local build time and the short commit of a Pi release', () => {
    expect(releaseLabel('2', '286e8a2f00aa', BUILT, NY)).toBe('2 · Dec 4, 2026, 1:45 PM · 286e8a2');
  });

  it('shows the build time in the given time zone and locale', () => {
    expect(builtLabel(BUILT, { locale: 'en-US', timeZone: 'UTC' })).toBe('Dec 4, 2026, 6:45 PM');
    expect(builtLabel('2026-12-05T02:30:00Z', NY)).toBe('Dec 4, 2026, 9:30 PM'); // the local date, not the UTC one
  });

  it('leaves out a missing or malformed part', () => {
    expect(releaseLabel('2', '286e8a2', undefined, NY)).toBe('2 · 286e8a2');
    expect(releaseLabel('2', undefined, BUILT, NY)).toBe('2 · Dec 4, 2026, 1:45 PM');
    expect(releaseLabel('42', undefined)).toBe('42');
    expect(releaseLabel('3', 'not-a-hash', 'yesterday', NY)).toBe('3');
    expect(releaseLabel('3', 'ABCDEF1', '2026-12-04 18:45', NY)).toBe('3');
    expect(builtLabel('2026-13-45T99:99:99Z', NY)).toBeNull();
  });

  it('reads as a development build without a release number', () => {
    expect(releaseLabel(undefined, undefined)).toBe('development build');
    expect(releaseLabel(undefined, '286e8a2', BUILT, NY)).toBe('development build');
    expect(releaseLabel('', '', '', NY)).toBe('development build');
  });

  it('ignores release values that are not a release number', () => {
    expect(releaseLabel('DRY-RUN', '286e8a2', BUILT, NY)).toBe('development build');
    expect(releaseLabel('0', '286e8a2', BUILT, NY)).toBe('development build');
    expect(releaseLabel('1<script>', '286e8a2', BUILT, NY)).toBe('development build');
    expect(releaseLabel('20261204T173119Z-c631b44e690a', undefined)).toBe('development build');
  });

  it('is a development build under the test runner, which sets no release', () => {
    expect(RELEASE_LABEL).toBe('development build');
  });
});
