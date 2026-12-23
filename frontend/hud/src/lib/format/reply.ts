/** Paint a tainted assistant reply as human text: drop planner dumps, keep quoted fields. */

const DUMP = /\[(?:\$?[A-Z]+_\d+\s*)?\[?tainted[^\]]*\][^\]]*\]/gi;
const BARE_VAR = /\$[A-Z]+_\d+/g;
const QUOTE = /[“"]([^”"]{1,200})[”"]/g;

export interface ReplyView {
  text: string;
  quotes: string[];
}

export function humanReply(raw: string): ReplyView {
  const cleaned = raw.replace(DUMP, '').replace(BARE_VAR, '').replace(/\s{2,}/g, ' ').trim();
  const quotes: string[] = [];
  for (const m of cleaned.matchAll(QUOTE)) {
    if (m[1]) quotes.push(m[1]);
  }
  return { text: cleaned, quotes };
}

export function sourceChipLabel(kind: string, name?: string): string {
  const head = kind === 'email' ? 'Email' : kind === 'calendar' ? 'Calendar' : kind === 'discord' ? 'Discord' : 'Source';
  return name ? `${head} · ${name}` : head;
}
