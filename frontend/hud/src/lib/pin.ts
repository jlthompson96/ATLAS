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

/** Calendar panel ids are `e-` plus a plain id or a 40-hex hash (`panel_event_id`). */
export async function calendarResourceId(panelId: string): Promise<string | null> {
  if (!panelId.startsWith('e-')) return null;
  const rest = panelId.slice(2);
  if (/^[0-9a-f]{40}$/.test(rest)) return `gcal:event/h${rest}`;
  if (!PLAIN_EVENT.test(rest)) return null;
  const digest = await sha256Hex(rest);
  return `gcal:event/h${digest.slice(0, 40)}`;
}

export function pinSuffix(resource: string): string {
  return `\n[[atlas-pin:${resource}]]`;
}

export function withPin(text: string, resource: string | null, maxLen = 2000): string {
  const clipped = text.slice(0, maxLen);
  if (!resource) return clipped;
  const suffix = pinSuffix(resource);
  if (suffix.length >= maxLen) return clipped;
  return `${clipped.slice(0, maxLen - suffix.length)}${suffix}`;
}

async function sha256Hex(value: string): Promise<string> {
  const bytes = new TextEncoder().encode(value);
  const hash = await crypto.subtle.digest('SHA-256', bytes);
  return Array.from(new Uint8Array(hash), (b) => b.toString(16).padStart(2, '0')).join('');
}

export async function applyHudPin(resource: string | null): Promise<void> {
  const q = resource ? `set=${encodeURIComponent(resource)}` : 'set=';
  try {
    await fetch(`/api/pin?${q}`, { credentials: 'same-origin', headers: { Accept: 'application/json' } });
  } catch {
    /* mock server has no /api/pin; typed turns still carry the suffix */
  }
}
