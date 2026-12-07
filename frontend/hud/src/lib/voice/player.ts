import type { TtsAudio } from '../generated/events';
import { fromBase64, s16leToFloat } from './pcm';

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
    if (!Player.supported || this.playing) return;
    this.unlock();
    const ctx = this.ctx;
    if (!ctx || ctx.state !== 'running') return;
    const t0 = ctx.currentTime + 0.02;
    for (const [i, freq] of [880, 1320].entries()) {
      const start = t0 + i * 0.16;
      const osc = ctx.createOscillator();
      const gain = ctx.createGain();
      osc.type = 'sine';
      osc.frequency.value = freq;
      gain.gain.setValueAtTime(0.0001, start);
      gain.gain.exponentialRampToValueAtTime(0.12, start + 0.015);
      gain.gain.exponentialRampToValueAtTime(0.0001, start + 0.22);
      osc.connect(gain).connect(ctx.destination);
      osc.start(start);
      osc.stop(start + 0.24);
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
