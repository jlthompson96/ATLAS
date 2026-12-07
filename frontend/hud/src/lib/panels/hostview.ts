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
  /** Short explanation for a hover / long-press tooltip (`title`). */
  tip: string;
}

const POWER = ['asleep', 'waking', 'up', 'unknown'] as const;
const LINK = ['up', 'down'] as const;
const SERVICE = ['ready', 'loading', 'degraded', 'busy', 'signed_out', 'down', 'unknown'] as const;

export function powerBadge(host: HostStatus | null): Badge {
  switch (known(host?.llm.power, POWER, 'unknown')) {
    case 'asleep':
      return {
        glyph: '◌',
        text: 'HOST: ASLEEP',
        tone: 'muted',
        tip: 'The Windows desktop that runs the LLM is asleep. ATLAS can wake it when you ask something that needs the model.'
      };
    case 'waking':
      return {
        glyph: '◔',
        text: 'HOST: WAKING',
        tone: 'warn',
        tip: 'Wake-on-LAN was sent; waiting for the desktop and model to come up (about a minute).'
      };
    case 'up':
      return {
        glyph: '●',
        text: 'HOST: UP',
        tone: 'ok',
        tip: 'The Windows desktop that runs the LLM is powered on and reachable over the private tunnel.'
      };
    default:
      return {
        glyph: '?',
        text: 'HOST: UNKNOWN',
        tone: 'muted',
        tip: 'ATLAS has not received a clear power status from the desktop yet (or hostd is not reporting).'
      };
  }
}

export function linkBadge(host: HostStatus | null): Badge {
  // No host status at all means nothing is known about the tunnel: say so instead of claiming it is down.
  if (!host) {
    return {
      glyph: '?',
      text: 'LINK: UNKNOWN',
      tone: 'muted',
      tip: 'No host status yet, so the WireGuard tunnel state between the Pi and the desktop is unknown.'
    };
  }
  switch (known(host.llm.link, LINK, 'down')) {
    case 'up':
      return {
        glyph: '✓',
        text: 'LINK: WG ✓',
        tone: 'ok',
        tip: 'The WireGuard tunnel between the Pi and the desktop is up. Model and hostd traffic use this private link.'
      };
    default:
      return {
        glyph: '✗',
        text: 'LINK: DOWN ✗',
        tone: 'danger',
        tip: 'The WireGuard tunnel to the desktop is down. Chat that needs the LLM cannot reach the model until it recovers.'
      };
  }
}

/** LLM server availability (§5.6): degraded, busy and signed-out get their own labels. */
export function serviceBadge(host: HostStatus | null): Badge | null {
  switch (known(host?.llm.service, SERVICE, 'unknown')) {
    case 'ready':
      return {
        glyph: '●',
        text: 'CORE: READY',
        tone: 'ok',
        tip: 'The LLM server on the desktop is ready for chat and tool calls.'
      };
    case 'loading':
      return {
        glyph: '◔',
        text: 'CORE: LOADING',
        tone: 'warn',
        tip: 'The model is still loading into memory on the desktop. Wait a moment before expecting answers.'
      };
    case 'degraded':
      return {
        glyph: '▲',
        text: 'HOST: DEGRADED',
        tone: 'warn',
        tip: 'The LLM host is up but reporting problems (slow, thermal, or partial failure). Answers may be delayed or fail.'
      };
    case 'busy':
      return {
        glyph: '■',
        text: 'HOST: BUSY',
        tone: 'warn',
        tip: 'The desktop GPU or LLM process is busy with another workload. ATLAS may wait or refuse new model work.'
      };
    case 'signed_out':
      return {
        glyph: '✗',
        text: 'CORE OFFLINE · SIGNED OUT',
        tone: 'danger',
        tip: 'No one is signed into Windows on the desktop, so the LLM helper cannot run. Sign in there to restore chat.'
      };
    case 'down':
      return {
        glyph: '✗',
        text: 'CORE: DOWN',
        tone: 'danger',
        tip: 'The LLM server is not responding. Check LM Studio (or the model server) on the desktop.'
      };
    default:
      return null;
  }
}

export function voiceBadge(host: HostStatus | null): Badge {
  if (host && known(host.voice.status, ['ok', 'unavailable'] as const, 'ok') === 'unavailable') {
    return {
      glyph: '✗',
      text: 'VOICE UNAVAILABLE · TYPE BELOW',
      tone: 'danger',
      tip: 'Speech-to-text / text-to-speech is not reachable. Type in the box below; Talk will stay disabled until voice is back.'
    };
  }
  const wake = known(host?.voice.wake_word, ['active', 'suppressed', 'off'] as const, 'off');
  if (wake === 'active') {
    return {
      glyph: '●',
      text: 'VOICE: LISTENING FOR WAKE WORD',
      tone: 'ok',
      tip: 'A room microphone is listening for “Hey Atlas”. You can also use Talk or type.'
    };
  }
  if (wake === 'suppressed') {
    return {
      glyph: '◌',
      text: 'VOICE: WAKE WORD PAUSED',
      tone: 'muted',
      tip: 'Wake-word listening is paused (for example while ATLAS is speaking). Tap Talk or type instead.'
    };
  }
  if (host) {
    return {
      glyph: '◌',
      text: 'VOICE: TAP TO TALK',
      tone: 'ok',
      tip: 'Hold Space or press Talk to speak; ATLAS answers out loud. Typing still works. Optional: Settings → Speak typed replies.'
    };
  }
  return {
    glyph: '◌',
    text: 'VOICE: WAKE WORD OFF',
    tone: 'muted',
    tip: 'No host status yet for voice. Once connected, tap-to-talk from this browser is the usual path.'
  };
}
