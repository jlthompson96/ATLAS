import workletUrl from './capture.worklet.ts?worker&url';
import { Chunker, Downsampler, floatToS16le, levels, MIC_RATE, toBase64 } from './pcm';

/** One 100 ms piece of microphone audio, ready for `ptt.audio`, plus its loudness for the orb. */
export interface MicChunk {
  pcm: string;
  levels: number[];
}

export type MicError = 'denied' | 'unsupported' | 'failed';

/**
 * Microphone capture for tap-to-talk. The stream is opened when a recording starts and closed when it stops,
 * so the browser's "microphone in use" indicator is on only while you are talking. The browser's own echo
 * cancellation replaces the hardware AEC of the original speakerphone plan (ADR 0003). Audio goes nowhere
 * but the callback: never stored, never logged.
 */
export class Mic {
  private stream: MediaStream | null = null;
  private ctx: AudioContext | null = null;
  private node: AudioWorkletNode | null = null;
  private chunker = new Chunker();
  private onChunk: ((c: MicChunk) => void) | null = null;

  static get supported(): boolean {
    return typeof navigator !== 'undefined' && !!navigator.mediaDevices?.getUserMedia && typeof AudioWorkletNode !== 'undefined';
  }

  get active(): boolean {
    return this.stream !== null;
  }

  async start(onChunk: (c: MicChunk) => void): Promise<MicError | null> {
    if (!Mic.supported) return 'unsupported';
    this.stop();
    try {
      this.stream = await navigator.mediaDevices.getUserMedia({
        audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true, autoGainControl: true }
      });
    } catch (err) {
      this.stream = null;
      return err instanceof DOMException && (err.name === 'NotAllowedError' || err.name === 'SecurityError') ? 'denied' : 'failed';
    }
    try {
      const ctx = new AudioContext();
      this.ctx = ctx;
      if (ctx.state === 'suspended') await ctx.resume(); // Safari starts contexts suspended after an await
      await ctx.audioWorklet.addModule(workletUrl);
      const source = ctx.createMediaStreamSource(this.stream);
      const node = new AudioWorkletNode(ctx, 'atlas-capture');
      const down = new Downsampler(ctx.sampleRate, MIC_RATE);
      this.chunker = new Chunker();
      this.onChunk = onChunk;
      node.port.onmessage = (e: MessageEvent<Float32Array>) => {
        for (const c of this.chunker.push(down.push(e.data))) this.emit(c);
      };
      source.connect(node);
      this.node = node;
      return null;
    } catch {
      this.stop();
      return 'failed';
    }
  }

  private emit(samples: Float32Array): void {
    this.onChunk?.({ pcm: toBase64(floatToS16le(samples)), levels: levels(samples, MIC_RATE) });
  }

  /** Stop capturing; the last partial chunk is delivered first. */
  stop(): void {
    if (this.node) {
      this.node.port.onmessage = null;
      this.node.disconnect();
    }
    const rest = this.chunker.flush();
    if (rest && this.onChunk) this.emit(rest);
    this.onChunk = null;
    this.node = null;
    this.stream?.getTracks().forEach((t) => t.stop());
    this.stream = null;
    void this.ctx?.close().catch(() => {});
    this.ctx = null;
  }
}
