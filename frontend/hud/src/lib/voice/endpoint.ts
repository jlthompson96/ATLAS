/**
 * End of turn for tap-to-talk (PLAN.md §3.3: endpoint 300–500 ms after you stop, 700 ms at most).
 *
 * Energy-based, on the 16 ms loudness frames the microphone already produces (no model, no dependency):
 * - the first `calibrateMs` set the noise floor (never counted as speech; capped, so starting mid-word still
 *   works), and afterwards the floor follows the quiet frames slowly;
 * - a frame is speech when it is clearly above that floor;
 * - once at least `minSpeechMs` of speech has been heard, `endSilenceMs` of quiet ends the turn;
 * - if nothing that sounds like speech arrives within `noSpeechMs`, the turn is abandoned.
 *
 * Holding Space never uses this: letting go ends the turn, so a pause mid-sentence can't cut you off.
 */

export interface EndpointConfig {
  endSilenceMs: number;
  noSpeechMs: number;
  minSpeechMs: number;
  /** Speech must be at least this loud, whatever the floor (levels are 0..1, see pcm.levels). */
  minThreshold: number;
  /** ...and this far above the noise floor. */
  margin: number;
  /** The first frames only learn the room's noise. */
  calibrateMs: number;
  /** The learned floor never exceeds this (someone talking from the first frame isn't "the room"). */
  maxFloor: number;
}

export const ENDPOINT_DEFAULTS: EndpointConfig = {
  endSilenceMs: 700,
  noSpeechMs: 6000,
  minSpeechMs: 250,
  minThreshold: 0.15,
  margin: 0.08,
  calibrateMs: 160,
  maxFloor: 0.2
};

export type EndpointEvent = 'end' | 'no-speech' | null;

export class Endpointer {
  private floor = 0;
  private elapsedMs = 0;
  private speechMs = 0;
  private silenceMs = 0;
  private done = false;
  private readonly cfg: EndpointConfig;

  constructor(cfg: Partial<EndpointConfig> = {}) {
    this.cfg = { ...ENDPOINT_DEFAULTS, ...cfg };
  }

  get heardSpeech(): boolean {
    return this.speechMs >= this.cfg.minSpeechMs;
  }

  get threshold(): number {
    return Math.max(this.cfg.minThreshold, this.floor + this.cfg.margin);
  }

  /** Feed loudness frames; returns 'end' or 'no-speech' once, then null. */
  push(levels: readonly number[], frameMs = 16): EndpointEvent {
    if (this.done) return null;
    for (const raw of levels) {
      const level = Number.isFinite(raw) ? Math.min(1, Math.max(0, raw)) : 0;
      this.elapsedMs += frameMs;
      if (this.elapsedMs <= this.cfg.calibrateMs) {
        // Learn the room: the quietest calibration frame, capped. Steady fan noise then never counts as speech.
        this.floor = this.elapsedMs === frameMs ? Math.min(level, this.cfg.maxFloor) : Math.min(this.floor, level);
        continue;
      }
      if (level >= this.threshold) {
        this.speechMs += frameMs;
        this.silenceMs = 0;
      } else {
        this.floor = this.floor * 0.95 + level * 0.05; // follow the room, slowly, on quiet frames only
        if (this.heardSpeech) this.silenceMs += frameMs;
      }
      if (this.heardSpeech && this.silenceMs >= this.cfg.endSilenceMs) {
        this.done = true;
        return 'end';
      }
      if (!this.heardSpeech && this.elapsedMs >= this.cfg.noSpeechMs) {
        this.done = true;
        return 'no-speech';
      }
    }
    return null;
  }
}
