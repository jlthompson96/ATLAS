import { describe, expect, it } from 'vitest';
import { RELEASE_LABEL, releaseLabel } from '../src/lib/release';

describe('release label (Settings → About)', () => {
  it('shows the release number and the short commit of a Pi release', () => {
    expect(releaseLabel('1', '174b9df0a1b2')).toBe('1 · 174b9df');
    expect(releaseLabel('42', undefined)).toBe('42');
  });

  it('reads as a development build without a release number', () => {
    expect(releaseLabel(undefined, undefined)).toBe('development build');
    expect(releaseLabel(undefined, '174b9df')).toBe('development build');
    expect(releaseLabel('', '')).toBe('development build');
  });

  it('ignores anything that is not a release number or a git hash', () => {
    expect(releaseLabel('DRY-RUN', '174b9df')).toBe('development build');
    expect(releaseLabel('0', '174b9df')).toBe('development build');
    expect(releaseLabel('1<script>', '174b9df')).toBe('development build');
    expect(releaseLabel('20261204T173119Z-c631b44e690a', undefined)).toBe('development build');
    expect(releaseLabel('3', 'not-a-hash')).toBe('3');
    expect(releaseLabel('3', 'ABCDEF1')).toBe('3');
  });

  it('is a development build under the test runner, which sets no release', () => {
    expect(RELEASE_LABEL).toBe('development build');
  });
});
