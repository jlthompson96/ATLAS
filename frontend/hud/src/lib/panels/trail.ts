import { safeText } from '../format/text';
import type { TrailEntry } from '../generated/events';

/** One line of the research trail (events.v1 1.12.0), for people. Every string from the server is plain text. */
export interface TrailLine {
  label: string;
  /** The page address, plain text and never a link (untrusted; contracts/README.md "Research trail"). */
  url?: string;
  detail: string;
  tone: 'ok' | 'muted' | 'warn' | 'danger';
}

/** Why a page was skipped: the runner's codes and the research gateway's own refusals. */
export const SKIP_REASONS: Record<string, string> = {
  REFUSED: 'refused the request',
  UNREADABLE: 'had no readable text',
  EMPTY_TEXT: 'had no readable text',
  REDIRECT: 'redirected elsewhere (not followed)',
  FETCH_FAILED: 'could not be downloaded',
  BUDGET_PAGES: 'page budget used up',
  BUDGET_BYTES: 'download budget used up',
  BUDGET_TIME: 'time budget used up',
  BUDGET_STEPS: 'step budget used up',
  DENYLIST: 'on the blocked-sites list',
  DNS_FAILED: 'address not found',
  PRIVATE_HOST: 'points into a private network',
  BAD_URL: 'not a usable address',
  NOT_FOUND: 'not found',
  NO_PROVENANCE: 'not a result of this search'
};

const SEARCH_FAILURES: Record<string, string> = {
  SEARCH_FAILED: 'the search engine did not answer or refused the query',
  SEARCH_UNCONFIGURED: 'no search engine is configured',
  BAD_QUERY: 'the question could not be used as a search query'
};

const ENDINGS: Record<string, { text: string; tone: TrailLine['tone'] }> = {
  DONE: { text: 'done', tone: 'ok' },
  FAILED: { text: 'failed', tone: 'danger' },
  NO_SOURCES: { text: 'failed: no usable sources', tone: 'danger' },
  KILLED: { text: 'stopped', tone: 'muted' },
  KILL_SWITCH: { text: 'stopped by the kill switch', tone: 'muted' }
};

/** "+0.4 s", "+31.0 s", "+2 min 05 s": time since the first entry. */
export function trailOffset(at: number, t0: number): string {
  const ms = Math.max(0, at - t0);
  if (ms < 60_000) return `+${(ms / 1000).toFixed(1)} s`;
  const s = Math.floor(ms / 1000);
  return `+${Math.floor(s / 60)} min ${String(s % 60).padStart(2, '0')} s`;
}

export function formatBytes(n: number): string {
  if (n < 1024) return `${n} B`;
  if (n < 1024 * 1024) return `${Math.round(n / 1024)} KB`;
  return `${(n / (1024 * 1024)).toFixed(1)} MB`;
}

function took(ms: number | undefined): string {
  if (ms === undefined) return '';
  return ms < 1000 ? `${ms} ms` : `${(ms / 1000).toFixed(1)} s`;
}

function join(...parts: (string | false | undefined)[]): string {
  return parts.filter((p): p is string => typeof p === 'string' && p !== '').join(' · ');
}

function plural(n: number, one: string, many = `${one}s`): string {
  return `${n} ${n === 1 ? one : many}`;
}

export function skipReason(code: string | undefined, httpStatus?: number): string {
  const text = (code && SKIP_REASONS[code]) || (code ? safeText(code.toLowerCase().replace(/_/g, ' '), 48) : 'skipped');
  return httpStatus ? `${text} (HTTP ${httpStatus})` : text;
}

export function trailLine(e: TrailEntry): TrailLine {
  const c = e.counts ?? {};
  const url = e.url ? safeText(e.url, 300) : undefined;
  switch (e.kind) {
    case 'queued':
      return { label: 'queued', detail: '', tone: 'muted' };
    case 'started':
      return { label: 'started', detail: e.unattended ? 'unattended' : 'interactive', tone: 'muted' };
    case 'search': {
      const query = e.query ? `“${safeText(e.query, 200)}”` : '';
      if (e.code) return { label: 'search failed', detail: join(query, SEARCH_FAILURES[e.code] ?? safeText(e.code, 48), took(e.ms)), tone: 'danger' };
      return { label: 'searched', detail: join(query, plural(e.hits ?? 0, 'result'), took(e.ms)), tone: 'ok' };
    }
    case 'fetch':
      return {
        label: 'fetched',
        url,
        detail: join(e.source_id ? `→ ${e.source_id}` : '', e.bytes !== undefined && formatBytes(e.bytes), took(e.ms)),
        tone: 'ok'
      };
    case 'skip':
      return { label: 'skipped', url, detail: join(skipReason(e.code, e.http_status), took(e.ms)), tone: 'warn' };
    case 'checked': {
      const quotes = c.verified !== undefined && c.claims !== undefined ? `${c.verified} of ${plural(c.claims, 'quote')} verified` : '';
      return { label: 'checked', detail: join(quotes, c.sources !== undefined && `from ${plural(c.sources, 'source')}`), tone: c.verified === c.claims ? 'ok' : 'warn' };
    }
    case 'summarized':
      if (e.fallback) return { label: 'summarized', detail: join('the model gave no usable summary; a short fallback was used', took(e.ms)), tone: 'warn' };
      return {
        label: 'summarized',
        detail: join(
          c.statements !== undefined && c.linked !== undefined && `${c.linked} of ${plural(c.statements, 'statement')} linked to a source`,
          took(e.ms)
        ),
        tone: c.statements !== undefined && c.linked !== undefined && c.linked < c.statements ? 'warn' : 'ok'
      };
    case 'finished': {
      const end = (e.code && ENDINGS[e.code]) || { text: e.code ? safeText(e.code.toLowerCase(), 48) : 'finished', tone: 'muted' as const };
      return { label: 'finished', detail: join(end.text, c.sources !== undefined && e.code === 'DONE' && plural(c.sources, 'source')), tone: end.tone };
    }
    default:
      return { label: 'step', detail: '', tone: 'muted' };
  }
}
