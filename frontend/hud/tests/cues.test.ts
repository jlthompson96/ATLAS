// @vitest-environment jsdom
import { afterEach, describe, expect, it, vi } from 'vitest';
import Shell from '../src/lib/Shell.svelte';
import SettingsMenu from '../src/lib/ui/SettingsMenu.svelte';
import { Settings } from '../src/lib/state/settings.svelte';
import { HudStore, type VoiceIO } from '../src/lib/state/hud.svelte';
import { CUE_NOTES, SLOW_TURN_MS, TurnCues, type Cue } from '../src/lib/voice/cues';
import { Endpointer } from '../src/lib/voice/endpoint';
import { Player } from '../src/lib/voice/player';
import { FakeTransport, frame, mountHud, q, settle, snapshot, type Harness } from './helpers';

describe('TurnCues: which state change makes which sound', () => {
  const run = (asked: boolean, steps: [string, number][], from = 'idle'): (Cue | null)[] => {
    const c = new TurnCues();
    if (asked) c.asked(0);
    let prev = from;
    return steps.map(([state, at]) => {
      const cue = c.onState(prev as never, state as never, at);
      prev = state;
      return cue;
    });
  };

  it('rises once when the desktop is being woken, not at every stage', () => {
    expect(run(true, [['waking_host', 100], ['waking_host', 4_000], ['thinking', 20_000], ['idle', 22_000]])).toEqual(['wake', null, null, 'done']);
  });

  it('marks a slow silent reply, but not a quick or a spoken one', () => {
    expect(run(true, [['thinking', 50], ['idle', SLOW_TURN_MS - 1]])).toEqual([null, null]);
    expect(run(true, [['thinking', 50], ['idle', SLOW_TURN_MS]])).toEqual([null, 'done']);
    expect(run(true, [['listening', 50], ['thinking', 4_000], ['speaking', 9_000], ['idle', 15_000]])).toEqual([null, null, null, null]);
  });

  it('sounds low when the turn fails', () => {
    expect(run(true, [['thinking', 50], ['error', 200], ['idle', 5_200]])).toEqual([null, 'fail', null]);
    expect(run(true, [['waking_host', 50], ['llm_unreachable', 120_000]])).toEqual(['wake', 'fail']);
  });

  it('does not call it a failure to return to an already offline core', () => {
    expect(run(true, [['thinking', 50], ['llm_unreachable', 300]], 'llm_unreachable')).toEqual([null, null]);
  });

  it('is silent for turns from another device, Discord or an overnight briefing', () => {
    const wake: [string, number][] = [['waking_host', 100], ['thinking', 20_000], ['idle', 30_000], ['thinking', 31_000], ['error', 32_000]];
    expect(run(false, wake)).toEqual([null, null, null, null, null]);
    // You asked, got an answer without any state change, and a briefing starts a minute later.
    expect(run(true, [['waking_host', 60_000], ['error', 180_000]])).toEqual([null, null]);
  });

  it('forgets the turn when the connection drops', () => {
    const c = new TurnCues();
    c.asked(0);
    c.onState('idle', 'thinking', 10);
    c.reset();
    expect(c.onState('thinking', 'error', 20)).toBeNull();
  });
});

describe('the listening chirp', () => {
  it('is too short to count as you talking, even if the microphone hears all of it', () => {
    const e = new Endpointer();
    const loudFrames = Math.ceil((CUE_NOTES.listen[0]!.dur * 1000) / 16) + 3; // plus some echo
    expect(e.push(new Array<number>(10).fill(0.02))).toBeNull();
    expect(e.push(new Array<number>(loudFrames).fill(0.9))).toBeNull();
    expect(e.push(new Array<number>(100).fill(0.02))).toBeNull();
    expect(e.heardSpeech).toBe(false);
  });
});

describe('state sounds in the store', () => {
  const make = (micError: 'denied' | null = null) => {
    const store = new HudStore(() => Date.now());
    const transport = new FakeTransport(store);
    const cues: Cue[] = [];
    const io: VoiceIO = { startMic: async () => micError, stopMic() {}, unlock() {}, play() {}, stopPlayback() {}, cue: (c) => cues.push(c) };
    store.attach(transport);
    store.attachVoice(io);
    store.applySnapshot(snapshot({ privacy: { on: true, reason: 'user' } })); // no /api/pin round trip
    return { store, cues };
  };

  it('chirps when the microphone is really open, and not when it is blocked', async () => {
    const ok = make();
    await ok.store.startTalk();
    expect(ok.cues).toEqual(['listen']);
    const blocked = make('denied');
    await blocked.store.startTalk();
    expect(blocked.cues).toEqual([]);
  });

  it('a typed question that fails sounds low; the same failure unasked is silent', async () => {
    const { store, cues } = make();
    await store.sendText('hello');
    store.apply(frame('state.changed', { state: 'thinking' }));
    store.apply(frame('state.changed', { state: 'error', code: 'X' }));
    expect(cues).toEqual(['fail']);
    store.apply(frame('state.changed', { state: 'idle' }));
    store.apply(frame('state.changed', { state: 'thinking' }));
    store.apply(frame('state.changed', { state: 'error', code: 'X' }));
    expect(cues).toEqual(['fail']);
  });
});

describe('Player.cue', () => {
  afterEach(() => vi.unstubAllGlobals());
  const stub = (state: string) => {
    const freqs: number[] = [];
    const param = () => ({ value: 0, setValueAtTime() {}, exponentialRampToValueAtTime() {} });
    class Ctx {
      state = state;
      currentTime = 0;
      destination = {};
      resume = async () => {};
      createGain = () => ({ gain: param(), connect: (x: unknown) => x });
      createOscillator = () => {
        const frequency = param();
        return { type: '', frequency, connect: (x: unknown) => x, start: () => freqs.push(frequency.value), stop() {} };
      };
    }
    vi.stubGlobal('AudioContext', Ctx);
    return freqs;
  };

  it('plays the notes of each cue, and nothing before the browser allows audio', () => {
    const freqs = stub('running');
    const p = new Player((ms) => ms);
    p.cue('wake');
    expect(freqs).toEqual(CUE_NOTES.wake.map((n) => n.freq));
    const blocked = stub('suspended');
    new Player((ms) => ms).cue('wake');
    expect(blocked).toEqual([]);
  });
});

describe('Settings → Sounds', () => {
  let h: Harness | undefined;
  afterEach(() => h?.cleanup());

  it('is on by default, can be turned off, and is remembered', async () => {
    const kept = new Map<string, string>();
    const storage = { getItem: (k: string) => kept.get(k) ?? null, setItem: (k: string, v: string) => void kept.set(k, v) };
    const s = new Settings(storage);
    expect(s.sounds).toBe(true);
    s.set({ sounds: false });
    expect(new Settings(storage).sounds).toBe(false);

    h = mountHud(SettingsMenu, { snapshot: snapshot(), props: { onclose: () => {} } } as never);
    await settle();
    const box = q<HTMLInputElement>(document.body, '#set-sounds') as HTMLInputElement;
    expect(box.checked).toBe(true);
    box.click();
    await settle();
    expect(h.settings.sounds).toBe(false);
  });
});

describe('the orb beside the conversation', () => {
  let h: Harness | undefined;
  afterEach(() => h?.cleanup());

  it.each([1600, 390])('is large while the conversation is empty and a mark once it is not (%i px)', async (width) => {
    h = mountHud(Shell, { snapshot: snapshot() });
    h.settings.viewportWidth = width;
    await settle();
    const mark = () => q(document.body, '.orb-wrap')?.classList.contains('mark');
    expect(mark()).toBe(false);
    h.store.apply(frame('transcript.final', { utterance_id: 'u1', role: 'user', text: 'hello', source: 'text' }));
    await settle();
    expect(mark()).toBe(true);
    h.store.clearTranscript();
    await settle();
    expect(mark()).toBe(false);
  });
});
