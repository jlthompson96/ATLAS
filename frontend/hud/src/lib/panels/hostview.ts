import type { HostStatus } from '../generated/events';
import { known } from './data';

export type Tone = 'ok' | 'warn' | 'danger' | 'muted';

/**
 * Whose figures fill `host.status.pi`. The Pi's, except on the development Mac, where the dev server says so in
 * `/host-profile.json` (owner's decision 2026-11-28). Anything else, including no file, means the Pi.
 */
export type HostMachine = 'pi' | 'mac';

/** Daily microSD write budget (PLAN.md §3.5). It is the Pi's card's; a Mac SSD has no such budget here. */
export const PI_WRITE_BUDGET_MB = 100;

export interface SystemLabels {
  heading: string;
  /** The write budget to measure against, or null when there is none to show. */
  budgetMb: number | null;
}

export function systemLabels(machine: HostMachine): SystemLabels {
  return machine === 'mac' ? { heading: 'This Mac', budgetMb: null } : { heading: 'Pi', budgetMb: PI_WRITE_BUDGET_MB };
}

const WRITE_WINDOW = ['since_boot', 'last_24h', 'daily_average'] as const;

/**
 * What the disk-write figure covers (events.v1 1.11.0, `disk_write_window`). Under a day of uptime it is every write
 * since boot, not a day's. Absent (an older atlas-core) or unknown: the 24 h label, as before.
 */
export function writesLabel(pi: HostStatus['pi'] | undefined): string {
  switch (known(pi?.disk_write_window, WRITE_WINDOW, 'last_24h')) {
    case 'since_boot':
      return 'Writes since boot';
    case 'daily_average':
      return 'Writes / day (avg)';
    default:
      return 'Writes 24 h';
  }
}

export function parseHostProfile(value: unknown): HostMachine {
  return typeof value === 'object' && value !== null && (value as { machine?: unknown }).machine === 'mac' ? 'mac' : 'pi';
}
export interface Badge {
  /** Shape glyph: status never relies on colour alone. */
  glyph: string;
  text: string;
  tone: Tone;
}

const POWER = ['asleep', 'waking', 'up', 'unknown'] as const;
const LINK = ['up', 'down'] as const;
const SERVICE = ['ready', 'loading', 'degraded', 'busy', 'signed_out', 'down', 'unknown'] as const;

export function powerBadge(host: HostStatus | null): Badge {
  switch (known(host?.llm.power, POWER, 'unknown')) {
    case 'asleep':
      return { glyph: '◌', text: 'HOST: ASLEEP', tone: 'muted' };
    case 'waking':
      return { glyph: '◔', text: 'HOST: WAKING', tone: 'warn' };
    case 'up':
      return { glyph: '●', text: 'HOST: UP', tone: 'ok' };
    default:
      return { glyph: '?', text: 'HOST: UNKNOWN', tone: 'muted' };
  }
}

export function linkBadge(host: HostStatus | null): Badge {
  // No host status at all means nothing is known about the tunnel: say so instead of claiming it is down.
  if (!host) return { glyph: '?', text: 'LINK: UNKNOWN', tone: 'muted' };
  switch (known(host.llm.link, LINK, 'down')) {
    case 'up':
      return { glyph: '✓', text: 'LINK: WG ✓', tone: 'ok' };
    default:
      return { glyph: '✗', text: 'LINK: DOWN ✗', tone: 'danger' };
  }
}

/** LLM server availability (§5.6): degraded, busy and signed-out get their own labels. */
export function serviceBadge(host: HostStatus | null): Badge | null {
  switch (known(host?.llm.service, SERVICE, 'unknown')) {
    case 'ready':
      return { glyph: '●', text: 'CORE: READY', tone: 'ok' };
    case 'loading':
      return { glyph: '◔', text: 'CORE: LOADING', tone: 'warn' };
    case 'degraded':
      return { glyph: '▲', text: 'HOST: DEGRADED', tone: 'warn' };
    case 'busy':
      return { glyph: '■', text: 'HOST: BUSY', tone: 'warn' };
    case 'signed_out':
      return { glyph: '✗', text: 'CORE OFFLINE · SIGNED OUT', tone: 'danger' };
    case 'down':
      return { glyph: '✗', text: 'CORE: DOWN', tone: 'danger' };
    default:
      return null;
  }
}

export function voiceBadge(host: HostStatus | null): Badge {
  if (host && known(host.voice.status, ['ok', 'unavailable'] as const, 'ok') === 'unavailable') {
    return { glyph: '✗', text: 'VOICE UNAVAILABLE · TYPE BELOW', tone: 'danger' };
  }
  const wake = known(host?.voice.wake_word, ['active', 'suppressed', 'off'] as const, 'off');
  return {
    glyph: wake === 'active' ? '●' : '◌',
    // Wake word off but voice ok: tap-to-talk from this device (ADR 0003). No host status at all: say nothing new.
    text:
      wake === 'active'
        ? 'VOICE: LISTENING FOR WAKE WORD'
        : wake === 'suppressed'
          ? 'VOICE: WAKE WORD PAUSED'
          : host
            ? 'VOICE: TAP TO TALK'
            : 'VOICE: WAKE WORD OFF',
    tone: wake === 'active' || (wake === 'off' && host) ? 'ok' : 'muted'
  };
}
