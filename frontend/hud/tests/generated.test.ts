import { execFileSync } from 'node:child_process';
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { describe, expect, it } from 'vitest';
import { CLIENT_TYPES, SCHEMA_REVISION, SENSITIVE_KEYS, SERVER_TYPES, STATE_TRANSITIONS, StateValues } from '../src/lib/generated/events';
import { redactForLog } from '../src/lib/protocol/messages';

const ROOT = join(__dirname, '..');
const schema = JSON.parse(readFileSync(join(ROOT, '../../contracts/events.v1.schema.json'), 'utf8')) as {
  'x-atlas-schema-revision': string;
  $defs: Record<string, { enum?: string[]; allOf?: { properties?: { type?: { enum?: string[] } } }[]; 'x-atlas-state-transitions'?: Record<string, string[]> }>;
};

describe('generated event types', () => {
  it('are not stale: regenerating from contracts/events.v1.schema.json changes nothing', () => {
    // Exits non-zero (and execFileSync throws) if src/lib/generated/events.ts differs from a fresh generation.
    const out = execFileSync('node', ['scripts/gen-types.mjs', '--check'], { cwd: ROOT, encoding: 'utf8' });
    expect(out).toContain('up to date');
  });

  it('carry the contract revision and message lists straight from the schema', () => {
    expect(SCHEMA_REVISION).toBe(schema['x-atlas-schema-revision']);
    const serverTypes = schema.$defs.ServerMessage?.allOf?.find((p) => p.properties?.type?.enum)?.properties?.type?.enum;
    const clientTypes = schema.$defs.ClientMessage?.allOf?.find((p) => p.properties?.type?.enum)?.properties?.type?.enum;
    expect([...SERVER_TYPES]).toEqual(serverTypes);
    expect([...CLIENT_TYPES]).toEqual(clientTypes);
    expect([...StateValues]).toEqual(schema.$defs.State?.enum);
    expect(STATE_TRANSITIONS).toEqual(schema.$defs.State?.['x-atlas-state-transitions']);
  });

  it('list the sensitive fields from the schema (never logged)', () => {
    expect([...SENSITIVE_KEYS].sort()).toEqual([
      'assistant_text', 'csv', 'description', 'device_name', 'instruction', 'keywords', 'last_result', 'markdown', 'pairing_code', 'passphrase', 'pcm', 'pin', 'prompt', 'query', 'redirect_url', 'step_up_token', 'text', 'tickers', 'title', 'token', 'triggers', 'url', 'user_text'
    ]);
  });

  it('keeps an exported memory file out of the console log (events.v1 1.14.0)', () => {
    const frame = {
      v: 1,
      type: 'memory.exported',
      seq: 4,
      ts: 1,
      payload: { format: 'markdown', markdown: 'call me Ada', filename: 'atlas-memories.md', count: 1, truncated: false }
    };
    const out = JSON.stringify(redactForLog(frame));
    expect(out).not.toContain('call me Ada');
    expect(out).toContain('atlas-memories.md');
  });

  it('keeps a research query and page addresses out of the console log (events.v1 1.12.0)', () => {
    const entries = [
      { at: 1, step: 1, kind: 'search', query: 'my private topic', hits: 3 },
      { at: 2, step: 2, kind: 'fetch', url: 'https://example.org/private-page', source_id: 'src-1' }
    ];
    const frame = { v: 1, type: 'task.trail', seq: 4, ts: 1, payload: { task_id: 'task-1', entries, truncated: false } };
    const out = JSON.stringify(redactForLog(frame));
    expect(out).not.toContain('my private topic');
    expect(out).not.toContain('private-page');
    expect(out).toContain('src-1');
  });

  it('keeps a pairing code and a device name out of the console log (events.v1 1.10.0)', () => {
    const frame = { v: 1, type: 'pairing.code', seq: 4, ts: 1, payload: { code_id: 'pc-1', pairing_code: 'K7QM-4XTR', device_name: 'iPad' } };
    const out = JSON.stringify(redactForLog(frame));
    expect(out).not.toContain('K7QM');
    expect(out).not.toContain('iPad');
    expect(out).toContain('pc-1');
  });

  it('keeps an imported CSV out of the console log (events.v1 1.4.0)', () => {
    const frame = { v: 1, type: 'portfolio.import', seq: 4, ts: 1, payload: { csv: 'X00000001,EXMPL,10' } };
    expect(JSON.stringify(redactForLog(frame))).not.toContain('X00000001');
  });

  it('keeps what the user typed out of the console log (events.v1 1.2.0)', () => {
    const frame = { v: 1, type: 'text.input', seq: 3, ts: 1, payload: { text: 'my private question' } };
    expect(JSON.stringify(redactForLog(frame))).not.toContain('my private question');
    expect(redactForLog(frame)).toEqual({ ...frame, payload: { text: '[REDACTED]' } });
  });

  it('is checked by `npm run lint`', () => {
    const pkg = JSON.parse(readFileSync(join(ROOT, 'package.json'), 'utf8')) as { scripts: Record<string, string> };
    expect(pkg.scripts.lint).toContain('gen-types.mjs --check');
    expect(pkg.scripts['gen:types']).toContain('gen-types.mjs');
  });
});
