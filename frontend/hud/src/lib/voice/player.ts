import type { TtsAudio } from '../generated/events';
import { fromBase64, s16leToFloat } from './pcm';

/**
 * Plays `tts.audio` at its `t_play` (server clock), so the voice lines up with the orb's `audio.level` envelope
 * (PLAN.md §4.4). Chunks are scheduled back to back on one AudioContext; a chunk that arrives late plays as soon
 * as the previous one ends rather than overlapping it.
 *
 * Browsers only allow audio after a user gesture: `unlock()` is called from the push-to-talk press, which is
 * always the gesture that leads to a spoken reply.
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
