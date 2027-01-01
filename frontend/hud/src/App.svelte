<script lang="ts">
  import { onMount, setContext } from 'svelte';
  import { HUD_CONTEXT } from './lib/ctx';
  import Shell from './lib/Shell.svelte';
  import { startActivityPings } from './lib/protocol/activity';
  import { HudClient, defaultSocketUrl, type Logger } from './lib/protocol/client';
  import { HudStore } from './lib/state/hud.svelte';
  import { applySpeakTextReplies, applyTtsVoice, replyUnitsFor, Settings } from './lib/state/settings.svelte';
  import { Ticker } from './lib/state/ticker.svelte';
  import { Mic } from './lib/voice/mic';
  import { Player } from './lib/voice/player';

  const store = new HudStore();
  const settings = new Settings();
  const ticker = new Ticker();
  setContext(HUD_CONTEXT, { store, settings, ticker });
  // Replies use the unit this screen shows (events.v1 1.17.0): read at send time, so a change applies at once.
  store.replyUnits = () => replyUnitsFor(settings.temperatureUnit);

  // Push voice prefs whenever the socket is open (and again after a reconnect / Pi deploy,
  // because atlas-ui keeps speak-typed and TTS voice only in memory).
  $effect(() => {
    if (store.connection !== 'open' || !store.canApprove) return;
    const voice = settings.ttsVoice;
    const speak = settings.speakTextReplies;
    void applyTtsVoice(voice);
    void applySpeakTextReplies(speak);
  });

  // Frames can carry private content: log only types and reasons, never payloads (CLAUDE.md).
  const logger: Logger = {
    info: () => {},
    warn: (msg) => console.warn(`[atlas] ${msg}`)
  };

  const client = new HudClient({
    url: () => defaultSocketUrl(),
    logger,
    onMessage: (m) => store.apply(m),
    onStatus: (s) => store.setConnection(s),
    onConnection: (open) => store.onConnection(open)
  });
  store.attach(client);

  const mic = new Mic();
  const player = new Player((serverMs) => client.clock.toClient(serverMs));
  store.attachVoice({
    startMic: (onChunk) => mic.start(onChunk),
    stopMic: () => mic.stop(),
    unlock: () => player.unlock(),
    play: (p) => player.enqueue(p),
    stopPlayback: () => player.stop(),
    chime: () => player.chime(),
    cue: (name) => {
      if (settings.sounds) player.cue(name);
    }
  });

  /** Hold Space to talk (not while typing or on a focused control), Escape to cancel. */
  function typing(t: EventTarget | null): boolean {
    return t instanceof HTMLElement && (t.isContentEditable || ['INPUT', 'TEXTAREA', 'SELECT', 'BUTTON'].includes(t.tagName));
  }
  function onKeyDown(e: KeyboardEvent): void {
    if (e.code === 'Space' && !e.repeat && !typing(e.target) && store.canTalk && store.connection === 'open') {
      e.preventDefault();
      void store.startTalk('hold');
    } else if (e.key === 'Escape' && (store.pttActive || store.talkBusy)) {
      void store.stopTalk(true);
    }
  }
  function onKeyUp(e: KeyboardEvent): void {
    if (e.code === 'Space' && (store.pttActive || store.talkBusy) && !typing(e.target)) {
      e.preventDefault();
      void store.stopTalk();
    }
  }

  onMount(() => {
    store.resetSpokenPin();
    ticker.start();
    const mq = window.matchMedia('(prefers-reduced-motion: reduce)');
    const onMq = (): void => {
      settings.systemReducedMotion = mq.matches;
    };
    onMq();
    mq.addEventListener('change', onMq);
    const onResize = (): void => {
      settings.viewportWidth = window.innerWidth;
    };
    onResize();
    window.addEventListener('resize', onResize);
    window.addEventListener('keydown', onKeyDown);
    window.addEventListener('keyup', onKeyUp);
    client.connect();
    const stopPings = startActivityPings({
      target: window,
      send: () => client.send('activity.ping', {}),
      isHidden: () => document.hidden
    });
    return () => {
      stopPings();
      client.close();
      ticker.stop();
      mq.removeEventListener('change', onMq);
      window.removeEventListener('resize', onResize);
      window.removeEventListener('keydown', onKeyDown);
      window.removeEventListener('keyup', onKeyUp);
      mic.stop();
      player.stop();
    };
  });
</script>

<Shell />
