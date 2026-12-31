import { describe, expect, it } from 'vitest';
import type { Job } from '../src/lib/generated/events';
import { repeats } from '../src/lib/format/repeat';

describe('how often a job repeats', () => {
  it('names each repeat before it is approved', () => {
    expect(repeats({ recurrence: 'once' })).toBe('once');
    expect(repeats({ recurrence: 'daily' })).toBe('every day');
    expect(repeats({ recurrence: 'weekdays' })).toBe('every weekday');
    expect(repeats({ recurrence: 'weekly', weekday: 0 })).toBe('every Monday');
    expect(repeats({ recurrence: 'weekly', weekday: 6 })).toBe('every Sunday');
    expect(repeats({ recurrence: 'weekly' })).toBe('every week');
  });

  it('does not guess at a value from a newer server', () => {
    expect(repeats({ recurrence: 'monthly' as Job['recurrence'] })).toBe('unknown');
  });
});
