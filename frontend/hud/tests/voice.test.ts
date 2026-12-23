import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { HudStore, type VoiceIO } from '../src/lib/state/hud.svelte';
import { voiceBadge } from '../src/lib/panels/hostview';
import { Chunker, Downsampler, floatToS16le, fromBase64, levels, s16leToFloat, toBase64 } from '../src/lib/voice/pcm';
import type { TtsAudio } from '../src/lib/generated/events';
import { FakeTransport, frame, snapshot } from './helpers';

describe('voice PCM helpers', () => {
  it('downsamples 48 kHz to 16 kHz across blocks without drift', () => {
    const d = new Downsampler(48_000);
    let n = 0;
    for (let i = 0; i < 10; i++) n += d.push(new Float32Array(441).fill(0.5)).length; // odd block sizes
    expect(n).toBe(1470);
    const out = d.push(new Float32Array(300).fill(0.5));
    expect(Array.from(out).every((x) => Math.abs(x - 0.5) < 1e-6)).toBe(true);
    expect(() => new Downsampler(8_000)).toThrow();
  });

  it('converts float <-> s16le little-endian and clips', () => {
    const bytes = floatToS16le(Float32Array.from([0, 1, -1, 2, -2, 0.5]));
    expect(Array.from(bytes.slice(0, 6))).toEqual([0, 0, 0xff, 0x7f, 0x00, 0x80]);
    const back = s16leToFloat(bytes);
    expect(back[3]).toBeCloseTo(1, 3);
    expect(back[4]).toBe(-1);
    expect(back[5]).toBeCloseTo(0.5, 3);
  });

  it('base64 round-trips binary', () => {
    const data = Uint8Array.from({ length: 70_000 }, (_, i) => i % 256);
    expect(Array.from(fromBase64(toBase64(data)))).toEqual(Array.from(data));
  });

  it('levels are one per 16 ms frame and within 0..1', () => {
    expect(levels(new Float32Array(1600), 16_000)).toHaveLength(7);
    expect(levels(new Float32Array(1600).fill(1), 16_000).every((x) => x > 0.9 && x <= 1)).toBe(true);
  });

  it('chunks into 100 ms pieces and flushes the rest', () => {
    const c = new Chunker();
    expect(c.push(new Float32Array(1000))).toHaveLength(0);
    expect(c.push(new Float32Array(2500)).map((x) => x.length)).toEqual([1600, 1600]);
    expect(c.flush()?.length).toBe(300);
    expect(c.flush()).toBeNull();
  });
});

class FakeVoice implements VoiceIO {
  onChunk: ((c: { pcm: string; levels: number[] }) => void) | null = null;
  micError: 'denied' | 'unsupported' | 'failed' | null = null;
  played: TtsAudio[] = [];
  log: string[] = [];

  async startMic(onChunk: (c: { pcm: string; levels: number[] }) => void) {
    this.log.push('mic on');
    this.onChunk = onChunk;
    return this.micError;
  }
  stopMic() {
    this.onChunk?.({ pcm: 'TEFTVA==', levels: [0.1] }); // the last partial chunk
    this.onChunk = null;
    this.log.push('mic off');
  }
  unlock() {
    this.log.push('unlock');
  }
  play(p: TtsAudio) {
    this.played.push(p);
  }
  stopPlayback() {
    this.log.push('silence');
  }
  speak(pcm = 'QUJD') {
    this.onChunk?.({ pcm, levels: [0.4, 0.5] });
  }
}

beforeEach(() => {
  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: RequestInfo | URL) => {
      const set = new URL(String(input), 'http://hud.test').searchParams.get('set');
      return new Response(JSON.stringify({ ok: true, pin: set || null }), { status: 200 });
    })
  );
});
afterEach(() => {
  vi.unstubAllGlobals();
});

function rig(device = snapshot().device) {
  const store = new HudStore(() => 1_000);
  const t = new FakeTransport(store);
  const voice = new FakeVoice();
  store.attach(t);
  store.attachVoice(voice);
  store.apply(frame('sync.snapshot', snapshot({ device })));
  return { store, t, voice };
}

describe('reply units (events.v1 1.17.0)', () => {
  it('sends metric by default with typed and spoken questions', async () => {
    const { store, t } = rig();
    t.reply = (_type, _p, seq) => [frame('request.result', { ref_seq: seq, ok: true })];
    await store.sendText('how is the weather');
    expect(t.last('text.input')?.payload).toEqual({ text: 'how is the weather', units: 'metric' });
    await store.startTalk();
    expect(t.last('ptt.start')?.payload).toEqual({ units: 'metric' });
    await store.stopTalk();
  });

  it('sends imperial when the screen shows Fahrenheit, read at send time', async () => {
    const { store, t } = rig();
    t.reply = (_type, _p, seq) => [frame('request.result', { ref_seq: seq, ok: true })];
    let unit: 'metric' | 'imperial' = 'metric';
    store.replyUnits = () => unit;
    unit = 'imperial';
    await store.sendText('how is the weather');
    expect(t.last('text.input')?.payload).toMatchObject({ units: 'imperial' });
    await store.startTalk();
    expect(t.last('ptt.start')?.payload).toEqual({ units: 'imperial' });
    await store.stopTalk();
  });
});

describe('tap-to-talk in the store', () => {
  it('holds early audio until ptt.start is accepted, then streams numbered chunks and stops cleanly', async () => {
    const { store, t, voice } = rig();
    t.reply = (type, _p, seq) => {
      if (type === 'ptt.start') voice.speak('RUFSTFk='); // audio captured while the request is in flight
      return [frame('request.result', { ref_seq: seq, ok: true })];
    };
    await store.startTalk();
    expect(store.pttActive).toBe(true);
    expect(voice.log.slice(0, 3)).toEqual(['unlock', 'silence', 'mic on']);
    voice.speak();
    voice.speak();
    await store.stopTalk();
    const audio = t.sent.filter((s) => s.type === 'ptt.audio').map((s) => s.payload as { chunk: number; pcm: string });
    expect(audio.map((a) => a.chunk)).toEqual([0, 1, 2, 3]);
    expect(audio[0]?.pcm).toBe('RUFSTFk=');
    expect(audio.at(-1)?.pcm).toBe('TEFTVA=='); // flushed before ptt.stop
    expect(t.sent.at(-1)).toMatchObject({ type: 'ptt.stop', payload: {} });
    expect(store.pttActive).toBe(false);
    expect(store.audio.mic.size).toBeGreaterThan(0);
  });

  it('a refused ptt.start closes the microphone and sends no audio', async () => {
    const { store, t, voice } = rig();
    t.reply = (_type, _p, seq) => [frame('request.result', { ref_seq: seq, ok: false, code: 'BUSY' })];
    await store.startTalk();
    voice.speak();
    expect(store.pttActive).toBe(false);
    expect(voice.log).toContain('mic off');
    expect(t.sent.some((s) => s.type === 'ptt.audio')).toBe(false);
  });

  it('a blocked microphone cancels the recording and says how to fix it', async () => {
    const { store, t, voice } = rig();
    voice.micError = 'denied';
    await store.startTalk();
    expect(store.pttActive).toBe(false);
    expect(t.last('ptt.stop')?.payload).toEqual({ cancel: true });
    expect(store.notices.at(-1)?.text).toMatch(/Microphone blocked/);
  });

  it('Escape cancels instead of sending', async () => {
    const { store, t } = rig();
    await store.startTalk();
    await store.stopTalk(true);
    expect(t.last('ptt.stop')?.payload).toEqual({ cancel: true });
  });

  it('plays spoken replies unless privacy mode is on, and goes quiet when a new turn starts', () => {
    const { store, voice } = rig();
    const audio: TtsAudio = { utterance_id: 'a1', chunk: 0, t_play: 5, sample_rate: 22050, pcm: 'AAAA', final: false };
    store.apply(frame('tts.audio', audio));
    expect(voice.played).toHaveLength(1);
    store.apply(frame('state.changed', { state: 'listening' }));
    expect(voice.log).toContain('silence');
    store.apply(frame('privacy.mode', { on: true, reason: 'user' }));
    store.apply(frame('tts.audio', { ...audio, chunk: 1 }));
    expect(voice.played).toHaveLength(1);
  });

  it('follows the server on whether this device may talk', () => {
    expect(rig().store.canTalk).toBe(true); // an older server says nothing: allowed, the server decides
    expect(rig({ ...snapshot().device, can_talk: false }).store.canTalk).toBe(false);
  });
});

describe('voice badge', () => {
  it('says tap to talk when voice is up without a wake word', () => {
    const host = snapshot().host;
    expect(voiceBadge({ ...host, voice: { status: 'ok', wake_word: 'off' } }).text).toBe('VOICE: TAP TO TALK');
    expect(voiceBadge({ ...host, voice: { status: 'unavailable', wake_word: 'off' } }).text).toMatch(/UNAVAILABLE/);
  });
});

import { Endpointer } from '../src/lib/voice/endpoint';

const quiet = (ms: number, level = 0.05): number[] => Array(Math.round(ms / 16)).fill(level);
const loud = (ms: number, level = 0.4): number[] => Array(Math.round(ms / 16)).fill(level);

describe('end of turn (tap mode)', () => {
  it('ends about 700 ms after speech stops', () => {
    const e = new Endpointer();
    expect(e.push(quiet(300))).toBeNull();
    expect(e.push(loud(1200))).toBeNull();
    expect(e.push(quiet(600))).toBeNull(); // a pause shorter than the end window
    expect(e.push(loud(400))).toBeNull();
    expect(e.push(quiet(720))).toBe('end');
    expect(e.push(quiet(1000))).toBeNull(); // only once
  });

  it('gives up when nothing sounds like speech', () => {
    const e = new Endpointer();
    expect(e.push(quiet(5900))).toBeNull();
    expect(e.push(quiet(200))).toBe('no-speech');
  });

  it('ignores clicks shorter than real speech', () => {
    const e = new Endpointer();
    e.push(quiet(200));
    e.push(loud(100)); // a tap on the phone, a cough
    expect(e.push(quiet(2000))).toBeNull();
    expect(e.heardSpeech).toBe(false);
  });

  it('adapts to a noisy room and still hears speech above it', () => {
    const e = new Endpointer();
    e.push(quiet(500, 0.2)); // fan noise above the minimum threshold
    expect(e.threshold).toBeGreaterThan(0.25);
    expect(e.push(loud(800, 0.55))).toBeNull();
    expect(e.heardSpeech).toBe(true);
    expect(e.push(quiet(720, 0.2))).toBe('end');
  });

  it('starting to talk on the very first frame still works', () => {
    const e = new Endpointer();
    expect(e.push(loud(600))).toBeNull();
    expect(e.heardSpeech).toBe(true);
  });
});

describe('tap mode in the store', () => {
  it('the Talk button stops by itself when you stop talking', async () => {
    const { store, t, voice } = rig();
    await store.togglePtt();
    expect(store.pttActive).toBe(true);
    for (let i = 0; i < 12; i++) voice.onChunk?.({ pcm: 'QUJD', levels: loud(100) });
    for (let i = 0; i < 8; i++) voice.onChunk?.({ pcm: 'QUJD', levels: quiet(100) });
    await Promise.resolve();
    await Promise.resolve();
    expect(store.pttActive).toBe(false);
    expect(t.last('ptt.stop')?.payload).toEqual({});
  });

  it('tap mode with silence cancels and says so', async () => {
    const { store, t, voice } = rig();
    await store.togglePtt();
    for (let i = 0; i < 64; i++) voice.onChunk?.({ pcm: 'QUJD', levels: quiet(100) }); // 64 x 96 ms > 6 s
    await Promise.resolve();
    expect(t.last('ptt.stop')?.payload).toEqual({ cancel: true });
    expect(store.notices.at(-1)?.text).toMatch(/didn't hear anything/);
  });

  it('holding Space never ends on silence', async () => {
    const { store, voice } = rig();
    await store.startTalk('hold');
    for (let i = 0; i < 12; i++) voice.onChunk?.({ pcm: 'QUJD', levels: loud(100) });
    for (let i = 0; i < 30; i++) voice.onChunk?.({ pcm: 'QUJD', levels: quiet(100) });
    await Promise.resolve();
    expect(store.pttActive).toBe(true);
  });

  it('unlocks and opens the mic before the pin round trip', async () => {
    let release!: (value: Response) => void;
    vi.stubGlobal(
      'fetch',
      vi.fn(
        () =>
          new Promise<Response>((resolve) => {
            release = resolve;
          })
      )
    );
    const { store, voice } = rig();
    const started = store.startTalk('hold');
    await vi.waitFor(() => expect(release).toBeTypeOf('function'));
    expect(voice.log.slice(0, 3)).toEqual(['unlock', 'silence', 'mic on']);
    release(new Response(JSON.stringify({ ok: true, pin: null }), { status: 200 }));
    await started;
    expect(store.pttActive).toBe(true);
    await store.stopTalk();
  });

  it('sends a short utterance released while the pin is still syncing', async () => {
    let release!: (value: Response) => void;
    vi.stubGlobal(
      'fetch',
      vi.fn(
        () =>
          new Promise<Response>((resolve) => {
            release = resolve;
          })
      )
    );
    const { store, t, voice } = rig();
    const started = store.startTalk('hold');
    await vi.waitFor(() => expect(release).toBeTypeOf('function'));
    voice.speak('RUFSTFk=');
    const stopped = store.stopTalk();
    release(new Response(JSON.stringify({ ok: true, pin: null }), { status: 200 }));
    await Promise.all([started, stopped]);
    expect(store.pttActive).toBe(false);
    expect(t.sent.some((s) => s.type === 'ptt.audio')).toBe(true);
    expect(t.last('ptt.stop')?.payload).toEqual({});
  });

  it('sends a short utterance released while ptt.start is still in flight', async () => {
    const { store, t, voice } = rig();
    let release!: () => void;
    const orig = t.request.bind(t);
    t.request = async (type, payload, opts) => {
      if (type === 'ptt.start') await new Promise<void>((resolve) => (release = resolve));
      return orig(type, payload, opts);
    };
    const started = store.startTalk('hold');
    await vi.waitFor(() => expect(release).toBeTypeOf('function'));
    voice.speak('RUFSTFk=');
    const stopped = store.stopTalk();
    release();
    await Promise.all([started, stopped]);
    expect(store.pttActive).toBe(false);
    expect(t.sent.some((s) => s.type === 'ptt.audio')).toBe(true);
    expect(t.last('ptt.stop')?.payload).toEqual({});
  });

  it('Escape during pin sync cancels instead of sending', async () => {
    let release!: (value: Response) => void;
    vi.stubGlobal(
      'fetch',
      vi.fn(
        () =>
          new Promise<Response>((resolve) => {
            release = resolve;
          })
      )
    );
    const { store, t } = rig();
    const started = store.startTalk('hold');
    await vi.waitFor(() => expect(release).toBeTypeOf('function'));
    const stopped = store.stopTalk(true);
    release(new Response(JSON.stringify({ ok: true, pin: null }), { status: 200 }));
    await Promise.all([started, stopped]);
    expect(store.pttActive).toBe(false);
    expect(t.sent.some((s) => s.type === 'ptt.start')).toBe(false);
  });

  it('a second Talk tap during pin sync does not start another recording', async () => {
    let release!: (value: Response) => void;
    vi.stubGlobal(
      'fetch',
      vi.fn(
        () =>
          new Promise<Response>((resolve) => {
            release = resolve;
          })
      )
    );
    const { store, voice } = rig();
    const first = store.startTalk('tap');
    const second = store.startTalk('tap');
    await vi.waitFor(() => expect(release).toBeTypeOf('function'));
    release(new Response(JSON.stringify({ ok: true, pin: null }), { status: 200 }));
    await Promise.all([first, second]);
    expect(voice.log.filter((line) => line === 'mic on')).toHaveLength(1);
    await store.stopTalk();
  });

  it('clears the server pin before Talk when About is empty', async () => {
    const calls: string[] = [];
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL) => {
        calls.push(String(input));
        return new Response(JSON.stringify({ ok: true, pin: null }), { status: 200 });
      })
    );
    const { store } = rig();
    store.clearPin();
    await store.startTalk();
    expect(calls.some((url) => url.includes('/api/pin?set='))).toBe(true);
    expect(store.pttActive).toBe(true);
    await store.stopTalk();
  });

  it('does not start Talk if the leftover server pin cannot be cleared', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => new Response('no', { status: 500 }))
    );
    const { store, t, voice } = rig();
    await store.startTalk();
    expect(store.pttActive).toBe(false);
    expect(voice.log).toContain('mic on');
    expect(voice.log).toContain('mic off');
    expect(t.sent.some((s) => s.type === 'ptt.start')).toBe(false);
  });

  it('does not treat a leftover pin in a 200 clear response as success', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => new Response(JSON.stringify({ ok: true, pin: 'gmail:msg/aabbcc01' }), { status: 200 }))
    );
    const { store, t } = rig();
    await store.startTalk();
    expect(store.pttActive).toBe(false);
    expect(t.sent.some((s) => s.type === 'ptt.start')).toBe(false);
    expect(store.notices.at(-1)?.text).toMatch(/clear the spoken pin/);
  });

  it('starts Talk in privacy mode without calling /api/pin', async () => {
    const calls: string[] = [];
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL) => {
        calls.push(String(input));
        return new Response('Privacy mode is on', { status: 403 });
      })
    );
    const { store, voice } = rig();
    store.apply(frame('privacy.mode', { on: true, reason: 'user' }));
    await store.startTalk();
    expect(store.pttActive).toBe(true);
    expect(voice.log).toContain('mic on');
    expect(calls.some((url) => url.includes('/api/pin'))).toBe(false);
    await store.stopTalk();
  });
});
