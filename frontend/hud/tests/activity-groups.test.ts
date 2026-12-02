import { describe, expect, it } from 'vitest';
import { groupJournalEntries, type JournalRow } from '../src/lib/ui/activityGroups';

function at<T>(items: readonly T[], index: number): T {
  const item = items[index];
  if (item === undefined) throw new Error(`missing index ${index}`);
  return item;
}

function row(partial: Partial<JournalRow> & Pick<JournalRow, 'ts' | 'type'>): JournalRow {
  return {
    summary: partial.summary ?? partial.type,
    payload: partial.payload ?? {},
    ...partial
  };
}

describe('groupJournalEntries', () => {
  it('pairs each user message with the following assistant reply', () => {
    // API order: newest first
    const entries: JournalRow[] = [
      row({
        ts: 4,
        type: 'transcript.final',
        summary: 'assistant: bye',
        payload: { role: 'assistant', text: 'bye' }
      }),
      row({
        ts: 3,
        type: 'transcript.final',
        summary: 'user: later',
        payload: { role: 'user', text: 'later' }
      }),
      row({
        ts: 2,
        type: 'transcript.final',
        summary: 'assistant: hi',
        payload: { role: 'assistant', text: 'hi' }
      }),
      row({
        ts: 1,
        type: 'transcript.final',
        summary: 'user: hello',
        payload: { role: 'user', text: 'hello' }
      })
    ];

    const groups = groupJournalEntries(entries);
    expect(groups).toHaveLength(2);
    const latest = at(groups, 0);
    const earlier = at(groups, 1);
    expect(latest.kind).toBe('turn');
    expect(latest.title).toBe('later');
    expect(latest.rows.map((r) => r.payload.role)).toEqual(['user', 'assistant']);
    expect(earlier.title).toBe('hello');
    expect(earlier.rows.map((r) => r.payload.role)).toEqual(['user', 'assistant']);
  });

  it('keeps research and actions inside the open turn', () => {
    const entries: JournalRow[] = [
      row({
        ts: 3,
        type: 'transcript.final',
        payload: { role: 'assistant', text: 'done' },
        summary: 'assistant: done'
      }),
      row({
        ts: 2,
        type: 'task.progress',
        payload: { status: 'running', title: 'Saturn' },
        summary: 'research running'
      }),
      row({
        ts: 1,
        type: 'transcript.final',
        payload: { role: 'user', text: 'research Saturn' },
        summary: 'user: research Saturn'
      })
    ];

    const groups = groupJournalEntries(entries);
    expect(groups).toHaveLength(1);
    expect(at(groups, 0).rows.map((r) => r.type)).toEqual([
      'transcript.final',
      'task.progress',
      'transcript.final'
    ]);
  });

  it('leaves alerts as standalone cards', () => {
    const entries: JournalRow[] = [
      row({
        ts: 2,
        type: 'alert',
        payload: { code: 'X', message: 'ping' },
        summary: 'alert X ping'
      }),
      row({
        ts: 1,
        type: 'transcript.final',
        payload: { role: 'user', text: 'hi' },
        summary: 'user: hi'
      })
    ];

    const groups = groupJournalEntries(entries);
    expect(groups.map((g) => g.kind)).toEqual(['single', 'turn']);
    expect(at(at(groups, 0).rows, 0).type).toBe('alert');
    expect(at(groups, 1).rows).toHaveLength(1);
  });
});
