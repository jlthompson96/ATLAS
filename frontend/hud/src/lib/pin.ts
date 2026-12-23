/** Map a panel row to the ATLAS resource id the planner index uses. Never includes a body. */

const GMAIL_HEX = /^[0-9a-f]{6,32}$/;
const PLAIN_EVENT = /^[A-Za-z0-9_-]{1,60}$/;

export type PinKind = 'email' | 'calendar';

export interface HudPin {
  kind: PinKind;
  id: string;
  resource: string;
  /** Quoted subject or title for the composer. Untrusted: render as plain text. */
  label: string;
}

export function emailResourceId(panelId: string): string | null {
  if (!panelId.startsWith('m-')) return null;
  const hex = panelId.slice(2);
  return GMAIL_HEX.test(hex) ? `gmail:msg/${hex}` : null;
}

const HASHED_EVENT = /^[0-9a-f]{40}$/;

/** Calendar panel ids are `e-` plus a plain id or a 40-hex hash (`panel_event_id`). */
export async function calendarResourceId(panelId: string): Promise<string | null> {
  const ids = await calendarResourceIds(panelId);
  return ids[0] ?? null;
}

/**
 * Resource ids a panel row might use. The index always hashes the provider id.
 * A 40-hex panel suffix can be that provider id (plain) or the hash of a non-plain id.
 */
export async function calendarResourceIds(panelId: string): Promise<string[]> {
  if (!panelId.startsWith('e-')) return [];
  const rest = panelId.slice(2);
  const out: string[] = [];
  if (PLAIN_EVENT.test(rest)) {
    const digest = await sha256Hex(rest);
    out.push(`gcal:event/h${digest.slice(0, 40)}`);
  }
  if (HASHED_EVENT.test(rest)) {
    const asHash = `gcal:event/h${rest}`;
    if (!out.includes(asHash)) out.push(asHash);
  }
  return out;
}

export function pinSuffix(resource: string): string {
  return `\n[[atlas-pin:${resource}]]`;
}

export function withPin(text: string, resource: string | null, maxLen = 2000): string {
  const clipped = text.slice(0, maxLen);
  if (!resource) return clipped;
  const suffix = pinSuffix(resource);
  if (clipped.length + suffix.length > maxLen) return clipped;
  return `${clipped}${suffix}`;
}

async function sha256Hex(value: string): Promise<string> {
  const bytes = new TextEncoder().encode(value);
  const hash = await crypto.subtle.digest('SHA-256', bytes);
  return Array.from(new Uint8Array(hash), (b) => b.toString(16).padStart(2, '0')).join('');
}

export async function applyHudPin(resource: string | null): Promise<boolean> {
  const q = resource ? `set=${encodeURIComponent(resource)}` : 'set=';
  try {
    const r = await fetch(`/api/pin?${q}`, { credentials: 'same-origin', headers: { Accept: 'application/json' } });
    // The mock HUD has no /api/pin. Typed turns still carry the suffix.
    if (r.status === 404) return true;
    // Privacy mode refuses /api/pin and drops the stored pin. A clear is already done.
    if (r.status === 403) return resource === null;
    if (!r.ok) return false;
    const body: unknown = await r.json().catch(() => null);
    if (!body || typeof body !== 'object' || !('pin' in body)) return false;
    const pin = (body as { pin: unknown }).pin;
    if (resource === null) return pin === null || pin === undefined;
    return pin === resource;
  } catch {
    return false;
  }
}
