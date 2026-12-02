/** Group journal rows so a user turn sits with its assistant reply (and research in between). */

export type JournalRow = {
  ts: number;
  type: string;
  summary: string;
  payload: Record<string, unknown>;
};

export type JournalGroup = {
  id: string;
  ts: number;
  kind: 'turn' | 'single';
  /** User prompt for turns; otherwise the lone entry summary. */
  title: string;
  /** At least one row. A non-empty tuple so `rows[0]` is defined under noUncheckedIndexedAccess. */
  rows: [JournalRow, ...JournalRow[]];
};

function roleOf(row: JournalRow): string {
  return row.type === 'transcript.final' ? String(row.payload.role ?? '') : '';
}

function textOf(row: JournalRow): string {
  const text = row.payload.text;
  return typeof text === 'string' && text.trim() ? text.trim() : row.summary;
}

/** True for events that belong inside an open user→assistant turn. */
function belongsInTurn(row: JournalRow): boolean {
  if (roleOf(row) === 'assistant') return true;
  if (row.type === 'task.progress') return true;
  if (row.type === 'action.pending' || row.type === 'action.resolved') return true;
  return false;
}

/**
 * Entries arrive newest-first from `/api/journal`. Returns groups newest-first:
 * each user transcript opens a turn; following assistants / research / actions
 * attach until the next user (or a standalone event).
 */
export function groupJournalEntries(entries: JournalRow[]): JournalGroup[] {
  const chrono = [...entries].reverse();
  const groups: JournalGroup[] = [];
  let open: JournalGroup | null = null;
  let n = 0;

  const flush = () => {
    if (open) {
      groups.push(open);
      open = null;
    }
  };

  for (const row of chrono) {
    if (roleOf(row) === 'user') {
      flush();
      open = {
        id: `turn-${row.ts}-${n++}`,
        ts: row.ts,
        kind: 'turn',
        title: textOf(row),
        rows: [row]
      };
      continue;
    }
    if (open && belongsInTurn(row)) {
      open.rows.push(row);
      continue;
    }
    flush();
    groups.push({
      id: `one-${row.ts}-${n++}`,
      ts: row.ts,
      kind: 'single',
      title: row.summary,
      rows: [row]
    });
  }
  flush();
  return groups.reverse();
}
