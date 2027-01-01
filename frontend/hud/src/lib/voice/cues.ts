import type { StateChanged } from '../generated/events';

/**
 * State sounds (PLAN.md §4.3, "Audio cue"). `listen`: the microphone is open, speak now. `wake`: the desktop is being
 * woken, so this will take a while. `done`: a slow reply arrived without being spoken. `fail`: the turn failed.
 */
export type Cue = 'listen' | 'wake' | 'done' | 'fail';

/** One note of a cue: a sine that fades in fast and dies away. Times in seconds. */
export interface Note {
  at: number;
  freq: number;
  dur: number;
  gain: number;
}

/**
 * All short and soft, and told apart by direction: up = starting, down = finished, low = failed. `listen` stays well
 * under the endpointer's 250 ms of speech, so a chirp the microphone picks up can't count as you talking.
 */
export const CUE_NOTES: Readonly<Record<Cue, readonly Note[]>> = {
  listen: [{ at: 0, freq: 740, dur: 0.09, gain: 0.07 }],
  wake: [
    { at: 0, freq: 523, dur: 0.16, gain: 0.09 },
    { at: 0.13, freq: 784, dur: 0.26, gain: 0.09 }
  ],
  done: [
    { at: 0, freq: 1047, dur: 0.12, gain: 0.07 },
    { at: 0.1, freq: 698, dur: 0.24, gain: 0.07 }
  ],
  fail: [
    { at: 0, freq: 233, dur: 0.2, gain: 0.14 },
    { at: 0.17, freq: 175, dur: 0.34, gain: 0.14 }
  ]
};

/** A state change this long after you asked isn't about your question. */
const CLAIM_MS = 10_000;
/** Replies faster than this need no `done`: you are still looking. */
export const SLOW_TURN_MS = 3_000;

const BUSY: readonly string[] = ['listening', 'thinking', 'speaking', 'waking_host'];

/**
 * Decides which sound a state change makes. Every open HUD gets every `state.changed`, including turns from another
 * device, Discord or an overnight briefing, so only a turn asked for on this page makes a sound.
 */
export class TurnCues {
  private askedAt: number | null = null;
  private startedAt: number | null = null; // null: no turn of ours is running
  private restedIn = 'idle';

  /** You sent a message or pressed Talk here. */
  asked(now: number): void {
    this.askedAt = now;
  }

  /** The socket dropped: whatever was running is no longer ours to report. */
  reset(): void {
    this.askedAt = null;
    this.startedAt = null;
  }

  onState(prev: StateChanged['state'], next: StateChanged['state'], now: number): Cue | null {
    if (!BUSY.includes(prev)) this.restedIn = prev;
    if (BUSY.includes(next)) {
      if (this.askedAt !== null && now - this.askedAt <= CLAIM_MS) this.startedAt = this.askedAt;
      this.askedAt = null;
      return this.startedAt !== null && next === 'waking_host' && prev !== 'waking_host' ? 'wake' : null;
    }
    const startedAt = this.startedAt;
    this.startedAt = null;
    if (startedAt === null || !BUSY.includes(prev)) return null;
    if (next === 'error') return 'fail';
    // Already offline before the question: going back to that isn't a new failure.
    if (next === 'llm_unreachable' && this.restedIn !== 'llm_unreachable') return 'fail';
    const silent = prev === 'thinking' || prev === 'waking_host'; // after `speaking`, the speech was the cue
    return silent && now - startedAt >= SLOW_TURN_MS ? 'done' : null;
  }
}
