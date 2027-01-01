import type { TtsAudio } from '../generated/events';
import { CUE_NOTES, type Cue, type Note } from './cues';
import { fromBase64, s16leToFloat } from './pcm';

const ALERT_NOTES: readonly Note[] = [
  { at: 0, freq: 880, dur: 0.22, gain: 0.12 },
  { at: 0.16, freq: 1320, dur: 0.22, gain: 0.12 }
];

/**
 * Plays `tts.audio` at its `t_play` (server clock), so the voice lines up with the orb's `audio.level` envelope
 * (PLAN.md §4.4). Chunks are scheduled back to back on one AudioContext; a chunk that arrives late plays as soon
 * as the previous one ends rather than overlapping it.
 *
 * Browsers only allow audio after a user gesture: `unlock()` runs on Talk and on typed send (so
 * Settings → Speak typed replies can play without a prior mic turn).
 */
export class Player {
  private ctx: AudioContext | null = null;
  private sources = new Set<AudioBufferSourceNode>();
  private nextStart = 0;

  constructor(
    /** Server-clock ms -> client-clock ms. */
    private readonly toClient: (serverMs: number) => number,
    private readonly clientNow: () => number = () => performance.timeOrigin + performance.now()
  ) {}

  static get supported(): boolean {
    return typeof AudioContext !== 'undefined';
  }

  unlock(): void {
    if (!Player.supported) return;
    this.ctx ??= new AudioContext();
    if (this.ctx.state === 'suspended') void this.ctx.resume().catch(() => {});
  }

  get playing(): boolean {
    return this.sources.size > 0;
  }

  enqueue(p: TtsAudio): void {
    if (!p.pcm || !Player.supported) return;
    this.unlock();
    const ctx = this.ctx;
    if (!ctx) return;
    const samples = s16leToFloat(fromBase64(p.pcm));
    if (!samples.length) return;
    const buffer = ctx.createBuffer(1, samples.length, p.sample_rate);
    buffer.copyToChannel(samples, 0);
    const src = ctx.createBufferSource();
    src.buffer = buffer;
    src.connect(ctx.destination);
    const delayS = Math.max(0, (this.toClient(p.t_play) - this.clientNow()) / 1000);
    const when = Math.max(ctx.currentTime + delayS, this.nextStart);
    this.nextStart = when + buffer.duration;
    src.onended = () => this.sources.delete(src);
    this.sources.add(src);
    src.start(when);
  }

  /**
   * The alert earcon (PLAN.md §2.16): two short soft notes, made here (no audio file). Silent until the page has
   * had a user gesture (browsers block audio before that), and never over a reply that is playing.
   */
  chime(): void {
    this.notes(ALERT_NOTES);
  }

  /** A state sound (see cues.ts). Same rules as the chime. */
  cue(name: Cue): void {
    this.notes(CUE_NOTES[name]);
  }

  private notes(notes: readonly Note[]): void {
    if (!Player.supported || this.playing) return;
    this.unlock();
    const ctx = this.ctx;
    if (!ctx || ctx.state !== 'running') return;
    const t0 = ctx.currentTime + 0.02;
    for (const n of notes) {
      const start = t0 + n.at;
      const osc = ctx.createOscillator();
      const gain = ctx.createGain();
      osc.type = 'sine';
      osc.frequency.value = n.freq;
      gain.gain.setValueAtTime(0.0001, start);
      gain.gain.exponentialRampToValueAtTime(n.gain, start + 0.015);
      gain.gain.exponentialRampToValueAtTime(0.0001, start + n.dur);
      osc.connect(gain).connect(ctx.destination);
      osc.start(start);
      osc.stop(start + n.dur + 0.02);
    }
  }

  /** Barge-in or a new turn: silence now. */
  stop(): void {
    for (const src of this.sources) {
      try {
        src.stop();
      } catch {
        /* not started yet */
      }
    }
    this.sources.clear();
    this.nextStart = 0;
  }
}
