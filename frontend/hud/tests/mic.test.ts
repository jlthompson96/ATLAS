import { afterEach, describe, expect, it, vi } from 'vitest';
import { HudStore } from '../src/lib/state/hud.svelte';
import { Mic } from '../src/lib/voice/mic';
import { FakeTransport, frame, snapshot } from './helpers';

interface FakeTrack {
  stop: ReturnType<typeof vi.fn>;
}

interface FakeStream {
  getTracks: () => FakeTrack[];
}

function fakeStream(): { stream: FakeStream; track: FakeTrack } {
  const track = { stop: vi.fn() };
  return { stream: { getTracks: () => [track] }, track };
}

class FakeAudioContext {
  state = 'running';
  sampleRate = 48_000;
  audioWorklet = { addModule: async () => undefined };
  createMediaStreamSource() {
    return { connect() {} };
  }
  async resume() {}
  async close() {}
}

class FakeWorkletNode {
  port: { onmessage: ((e: MessageEvent<Float32Array>) => void) | null } = { onmessage: null };
  disconnect() {}
}

function stubMicGlobals(getUserMedia: () => Promise<FakeStream>): void {
  vi.stubGlobal('AudioWorkletNode', FakeWorkletNode);
  vi.stubGlobal('AudioContext', FakeAudioContext);
  vi.stubGlobal('navigator', {
    mediaDevices: { getUserMedia }
  });
}

afterEach(() => {
  vi.unstubAllGlobals();
});

describe('Mic start and stop race', () => {
  it('stops a stream that arrives after stop during getUserMedia', async () => {
    const { stream, track } = fakeStream();
    let release!: (value: FakeStream) => void;
    stubMicGlobals(
      () =>
        new Promise<FakeStream>((resolve) => {
          release = resolve;
        })
    );
    const mic = new Mic();
    const started = mic.start(() => {});
    await vi.waitFor(() => expect(release).toBeTypeOf('function'));
    expect(mic.active).toBe(false);
    mic.stop();
    release(stream);
    expect(await started).toBeNull();
    expect(track.stop).toHaveBeenCalledOnce();
    expect(mic.active).toBe(false);
  });

  it('lets a later start keep its own stream after an aborted getUserMedia', async () => {
    const first = fakeStream();
    const second = fakeStream();
    const pending: Array<(value: FakeStream) => void> = [];
    stubMicGlobals(
      () =>
        new Promise<FakeStream>((resolve) => {
          pending.push(resolve);
        })
    );
    const mic = new Mic();
    const aborted = mic.start(() => {});
    await vi.waitFor(() => expect(pending).toHaveLength(1));
    mic.stop();
    const next = mic.start(() => {});
    await vi.waitFor(() => expect(pending).toHaveLength(2));
    pending[0]?.(first.stream);
    expect(await aborted).toBeNull();
    expect(first.track.stop).toHaveBeenCalledOnce();
    expect(mic.active).toBe(false);
    pending[1]?.(second.stream);
    expect(await next).toBeNull();
    expect(second.track.stop).not.toHaveBeenCalled();
    expect(mic.active).toBe(true);
    mic.stop();
    expect(second.track.stop).toHaveBeenCalledOnce();
    expect(mic.active).toBe(false);
  });
});

describe('Talk abort while the microphone is still opening', () => {
  it('stops a late stream after a failed pin sync, then starts a following Talk', async () => {
    const first = fakeStream();
    const second = fakeStream();
    const pending: Array<(value: FakeStream) => void> = [];
    stubMicGlobals(
      () =>
        new Promise<FakeStream>((resolve) => {
          pending.push(resolve);
        })
    );
    let pinOk = false;
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL) => {
        if (!pinOk) return new Response('no', { status: 500 });
        const set = new URL(String(input), 'http://hud.test').searchParams.get('set');
        return new Response(JSON.stringify({ ok: true, pin: set || null }), { status: 200 });
      })
    );

    const store = new HudStore(() => 1_000);
    const transport = new FakeTransport(store);
    const mic = new Mic();
    store.attach(transport);
    store.attachVoice({
      startMic: (onChunk) => mic.start(onChunk),
      stopMic: () => mic.stop(),
      unlock() {},
      play() {},
      stopPlayback() {}
    });
    store.apply(frame('sync.snapshot', snapshot()));

    const failed = store.startTalk('hold');
    await vi.waitFor(() => expect(pending).toHaveLength(1));
    await failed;
    expect(store.pttActive).toBe(false);
    expect(store.talkBusy).toBe(false);
    expect(transport.sent.some((s) => s.type === 'ptt.start')).toBe(false);

    pending[0]?.(first.stream);
    await vi.waitFor(() => expect(first.track.stop).toHaveBeenCalledOnce());
    expect(mic.active).toBe(false);

    pinOk = true;
    const started = store.startTalk('hold');
    await vi.waitFor(() => expect(pending).toHaveLength(2));
    pending[1]?.(second.stream);
    await started;
    expect(store.pttActive).toBe(true);
    expect(mic.active).toBe(true);
    expect(second.track.stop).not.toHaveBeenCalled();
    await store.stopTalk();
    expect(second.track.stop).toHaveBeenCalledOnce();
    expect(mic.active).toBe(false);
  });

  it('stops a late stream after Escape during pin sync', async () => {
    const { stream, track } = fakeStream();
    let releaseMic!: (value: FakeStream) => void;
    stubMicGlobals(
      () =>
        new Promise<FakeStream>((resolve) => {
          releaseMic = resolve;
        })
    );
    let releasePin!: (value: Response) => void;
    vi.stubGlobal(
      'fetch',
      vi.fn(
        () =>
          new Promise<Response>((resolve) => {
            releasePin = resolve;
          })
      )
    );

    const store = new HudStore(() => 1_000);
    const transport = new FakeTransport(store);
    const mic = new Mic();
    store.attach(transport);
    store.attachVoice({
      startMic: (onChunk) => mic.start(onChunk),
      stopMic: () => mic.stop(),
      unlock() {},
      play() {},
      stopPlayback() {}
    });
    store.apply(frame('sync.snapshot', snapshot()));

    const started = store.startTalk('hold');
    await vi.waitFor(() => expect(releaseMic).toBeTypeOf('function'));
    await vi.waitFor(() => expect(releasePin).toBeTypeOf('function'));
    const stopped = store.stopTalk(true);
    releasePin(new Response(JSON.stringify({ ok: true, pin: null }), { status: 200 }));
    await Promise.all([started, stopped]);
    expect(store.pttActive).toBe(false);
    expect(transport.sent.some((s) => s.type === 'ptt.start')).toBe(false);

    releaseMic(stream);
    await vi.waitFor(() => expect(track.stop).toHaveBeenCalledOnce());
    expect(mic.active).toBe(false);
  });
});
