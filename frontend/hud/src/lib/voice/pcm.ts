/**
 * PCM helpers for tap-to-talk (events.v1 1.3.0, ADR 0003). Wire format: mono, signed 16-bit little-endian,
 * base64 in JSON. Microphone audio is 16 kHz; spoken replies come at the rate their `sample_rate` says.
 */

export const MIC_RATE = 16_000;
/** Samples per `ptt.audio` chunk: 100 ms (the contract allows up to 256 ms). */
export const CHUNK_SAMPLES = 1600;
export const FRAME_MS = 16;

/**
 * Streaming downsampler from the AudioContext's rate (usually 48 kHz) to 16 kHz. Each output sample is the
 * mean of the input samples it covers (a box filter: crude, but it removes most aliasing above 8 kHz, and
 * speech recognition doesn't need more). Keeps its fractional position across blocks.
 */
export class Downsampler {
  private readonly step: number;
  private pos = 0;
  private acc = 0;
  private n = 0;

  constructor(inputRate: number, readonly outputRate = MIC_RATE) {
    if (!(inputRate >= outputRate)) throw new Error(`can't downsample ${inputRate} Hz to ${outputRate} Hz`);
    this.step = inputRate / outputRate;
  }

  push(input: Float32Array): Float32Array {
    const out: number[] = [];
    for (let i = 0; i < input.length; i++) {
      this.acc += input[i] ?? 0;
      this.n++;
      this.pos += 1;
      if (this.pos >= this.step) {
        this.pos -= this.step;
        out.push(this.acc / this.n);
        this.acc = 0;
        this.n = 0;
      }
    }
    return Float32Array.from(out);
  }
}

/** Float samples in [-1, 1] to s16le bytes. */
export function floatToS16le(input: Float32Array): Uint8Array {
  const out = new Uint8Array(input.length * 2);
  const view = new DataView(out.buffer);
  input.forEach((x, i) => {
    const v = Math.max(-1, Math.min(1, x));
    view.setInt16(i * 2, v < 0 ? Math.round(v * 32768) : Math.round(v * 32767), true);
  });
  return out;
}

/** s16le bytes to float samples. */
export function s16leToFloat(bytes: Uint8Array): Float32Array<ArrayBuffer> {
  const n = Math.floor(bytes.length / 2);
  const view = new DataView(bytes.buffer, bytes.byteOffset, n * 2);
  const out = new Float32Array(n);
  for (let i = 0; i < n; i++) out[i] = view.getInt16(i * 2, true) / 32768;
  return out;
}

export function toBase64(bytes: Uint8Array): string {
  let s = '';
  for (let i = 0; i < bytes.length; i += 0x8000) s += String.fromCharCode(...bytes.subarray(i, i + 0x8000));
  return btoa(s);
}

export function fromBase64(text: string): Uint8Array {
  const s = atob(text);
  const out = new Uint8Array(s.length);
  for (let i = 0; i < s.length; i++) out[i] = s.charCodeAt(i);
  return out;
}

/** One loudness value in 0..1 per 16 ms frame: RMS, square-root scaled (the server uses the same curve). */
export function levels(samples: Float32Array, rate: number): number[] {
  const step = Math.max(1, Math.floor((rate * FRAME_MS) / 1000));
  const out: number[] = [];
  for (let i = 0; i < samples.length; i += step) {
    let sum = 0;
    const end = Math.min(samples.length, i + step);
    for (let j = i; j < end; j++) sum += (samples[j] ?? 0) ** 2;
    out.push(Math.min(1, Math.sqrt(Math.sqrt(sum / (end - i))) * 1.6));
  }
  return out;
}

/** Collects 16 kHz samples and hands out fixed-size chunks. */
export class Chunker {
  private buf: number[] = [];

  constructor(private readonly size = CHUNK_SAMPLES) {}

  push(samples: Float32Array): Float32Array[] {
    for (const x of samples) this.buf.push(x);
    const out: Float32Array[] = [];
    while (this.buf.length >= this.size) out.push(Float32Array.from(this.buf.splice(0, this.size)));
    return out;
  }

  flush(): Float32Array | null {
    if (!this.buf.length) return null;
    const rest = Float32Array.from(this.buf);
    this.buf = [];
    return rest;
  }
}
