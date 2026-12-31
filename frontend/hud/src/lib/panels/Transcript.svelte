<script lang="ts">
  import Panel from '../ui/Panel.svelte';
  import { useHud } from '../ctx';
  import { humanReply, sourceChipLabel } from '../format/reply';
  import { safeText } from '../format/text';
  import Markdown from '../ui/Markdown.svelte';
  import Working from '../ui/Working.svelte';
  import { calendarResourceIds, emailResourceId, type HudPin } from '../pin';
  import { typed, type CalendarPanel, type EmailPanel, type PortfolioPanel } from './data';
  import { known } from './data';

  let { dock = false, page = false, collapsible = false }: { dock?: boolean; page?: boolean; collapsible?: boolean } =
    $props();
  const { store } = useHud();

  let text = $state('');
  let sending = $state(false);
  let log: HTMLElement | undefined = $state();

  const entries = $derived(store.transcript);
  const hidden = $derived(store.privacy.on);
  const hasChat = $derived(entries.length > 0 || store.streaming !== null || store.partial !== null);
  const live = $derived(store.connection === 'open');
  const listening = $derived(store.pttActive);
  const waking = $derived(store.orb.state === 'waking_host');
  /** ATLAS is working on a reply and none of its text is on screen yet. */
  const working = $derived(live && (waking || store.orb.state === 'thinking') && store.streaming === null);
  const voiceDown = $derived(
    store.device?.can_talk !== undefined
      ? !store.device.can_talk
      : known(store.host?.voice.status, ['ok', 'unavailable'] as const, 'ok') === 'unavailable'
  );

  const email = $derived(typed(store.panels.email) as EmailPanel | undefined);
  const calendar = $derived(typed(store.panels.calendar) as CalendarPanel | undefined);
  const portfolio = $derived(typed(store.panels.portfolio) as PortfolioPanel | undefined);
  const showUnread = $derived(!!email && !email.redacted && email.data.unread > 0);
  const showToday = $derived(!!calendar && !calendar.redacted && calendar.data.events.length > 0);
  const showMovers = $derived(
    !!portfolio && !portfolio.redacted && portfolio.data.locked === false && (portfolio.data.top_movers?.length ?? 0) > 0
  );

  let pinned = true;
  function onScroll(): void {
    if (log) pinned = log.scrollHeight - log.scrollTop - log.clientHeight < 24;
  }

  $effect(() => {
    void entries.length;
    void store.streaming?.text;
    void working;
    if (log && pinned) log.scrollTop = log.scrollHeight;
  });

  async function send(e: SubmitEvent): Promise<void> {
    e.preventDefault();
    const value = text.trim();
    if (!value || sending) return;
    sending = true;
    const r = await store.sendText(value);
    sending = false;
    if (r.ok) text = '';
  }

  async function chip(question: string): Promise<void> {
    if (sending || !live) return;
    sending = true;
    await store.sendText(question, { pin: false });
    sending = false;
  }

  function fill(prefix: string): void {
    if (!live) return;
    text = prefix;
    const id = dock || page ? 'text-input-dock' : 'text-input';
    queueMicrotask(() => document.getElementById(id)?.focus());
  }

  async function sourceFor(t: { provenance?: { sources?: { kind: string; ref: string }[] } }): Promise<HudPin | null> {
    const src = t.provenance?.sources?.find((s) => s.kind === 'email' || s.kind === 'calendar');
    if (!src) return null;
    if (src.kind === 'email' && email && !email.redacted) {
      const row = email.data.items.find((m) => emailResourceId(m.id) === src.ref || `gmail:msg/${m.id}` === src.ref);
      if (row) {
        const resource = emailResourceId(row.id);
        if (resource) return { kind: 'email', id: row.id, resource, label: row.subject };
      }
    }
    if (src.kind === 'calendar' && calendar && !calendar.redacted) {
      for (const e of calendar.data.events) {
        const ids = await calendarResourceIds(e.id);
        if (ids.includes(src.ref)) {
          return { kind: 'calendar', id: e.id, resource: ids[0] ?? src.ref, label: e.title };
        }
      }
    }
    return null;
  }

  async function openSource(t: { provenance?: { sources?: { kind: string; ref: string }[] } }): Promise<void> {
    const pin = await sourceFor(t);
    if (pin) store.openReader(pin);
  }
</script>

{#snippet body()}
  {#if hidden}
    <p class="empty">Transcript hidden in privacy mode. You can still type.</p>
    {#if working}<Working {waking} />{/if}
  {:else}
    <!-- svelte-ignore a11y_no_noninteractive_tabindex -->
    <div class="log" class:page bind:this={log} onscroll={onScroll} tabindex="0" role="log" aria-label="Conversation transcript" aria-live="polite" aria-relevant="additions">
      {#if entries.length === 0 && !store.streaming && !store.partial && !working}
        <p class="empty">
          No conversation yet. Hold Space or tap Talk, or type below. Say “remember that …”, “forget that …”, or “what do you remember”.
        </p>
      {/if}
      {#each entries as t (`${t.utterance_id}:${t.role}`)}
        <div class="line {t.role}">
          <span class="who mono">{t.role === 'user' ? 'you' : 'atlas'} ▸</span>
          {#if t.role === 'assistant' && !t.provenance?.tainted}
            <div class="txt"><Markdown text={safeText(t.text, 4000)} /></div>
          {:else if t.role === 'assistant'}
            {@const view = humanReply(safeText(t.text, 4000))}
            <span class="txt untrusted plain">{view.text}</span>
          {:else}
            <span class="txt untrusted plain">{safeText(t.text, 4000)}</span>
          {/if}
          {#if t.provenance?.tainted}
            <span class="flag bad"><span aria-hidden="true">▲</span> untrusted source</span>
            {#await sourceFor(t) then srcPin}
              <button class="chip source" type="button" onclick={() => openSource(t)}>
                {sourceChipLabel(t.provenance.sources?.[0]?.kind ?? 'source', srcPin?.label)}
              </button>
            {/await}
          {/if}
        </div>
      {/each}
      {#if store.partial && store.partial.role === 'user'}
        <div class="line user live" aria-hidden="true"><span class="who mono">you ▸</span> <span class="txt untrusted plain">{safeText(store.partial.text, 4000)}<span class="cursor">…</span></span></div>
      {/if}
      {#if store.streaming}
        <div class="line assistant live" aria-hidden="true"><span class="who mono">atlas ▸</span> <span class="txt untrusted plain">{safeText(store.streaming.text, 4000)}<span class="cursor">▌</span></span></div>
      {/if}
      {#if working}<Working {waking} />{/if}
    </div>
  {/if}
  {#if store.pin && !hidden}
    <p class="about">
      <span class="chip" data-tone="ok">About: <span class="untrusted">{safeText(store.pin.label, 80)}</span></span>
      <button class="btn small" type="button" onclick={() => store.clearPin()}>Unpin</button>
    </p>
  {/if}
  {#if !hidden && (!hasChat || showUnread || showToday || showMovers)}
    <div class="suggest" aria-label="Conversation suggestions">
      {#if !hasChat}
        <button class="btn small" type="button" disabled={!live} onclick={() => fill('remember that ')}>Remember that…</button>
        <button class="btn small" type="button" disabled={!live} onclick={() => fill('forget that ')}>Forget that…</button>
        <button class="btn small" type="button" disabled={!live} onclick={() => chip('what do you remember')}>What do you remember</button>
      {/if}
      {#if showUnread}<button class="btn small" type="button" disabled={!live} onclick={() => chip("What's unread in my inbox?")}>Unread</button>{/if}
      {#if showToday}<button class="btn small" type="button" disabled={!live} onclick={() => chip("What's on today?")}>Today</button>{/if}
      {#if showMovers}<button class="btn small" type="button" disabled={!live} onclick={() => chip('What moved in my portfolio today?')}>Movers</button>{/if}
    </div>
  {/if}
  <form class="input-row" onsubmit={send}>
    <label class="sr-only" for={dock || page ? 'text-input-dock' : 'text-input'}>Type a message to ATLAS</label>
    <input id={dock || page ? 'text-input-dock' : 'text-input'} class="input grow" type="text" maxlength="2000" autocomplete="off" placeholder="type…" bind:value={text} disabled={!live} />
    <button class="btn" type="submit" disabled={!live || sending || !text.trim()}>Send ⏎</button>
    <button class="btn" class:primary={page} type="button" aria-pressed={listening} disabled={!live || voiceDown} onclick={() => store.togglePtt()} title={voiceDown ? 'Voice is unavailable; type instead' : 'Talk: tap and speak; it sends when you stop (or hold Space; Esc cancels)'}>
      <span aria-hidden="true">{listening ? '◉' : '🎙'}</span>
      {listening ? 'Stop' : 'Talk'}
    </button>
    <button class="btn" type="button" disabled={hidden || !hasChat} onclick={() => store.clearTranscript()} title="Clear the visible conversation transcript" aria-label="Clear chat">
      Clear
    </button>
  </form>
{/snippet}

{#if page}
  <section class="page-chat" aria-label="Conversation" data-panel="transcript">
    {@render body()}
  </section>
{:else if dock}
  <section class="dock" aria-label="Transcript and input" data-panel="transcript">
    {@render body()}
  </section>
{:else}
  <Panel id="transcript" title="Transcript" sensitivity="secret" exposed={store.transcript.length > 0} {collapsible} collapsed={false}>
    {@render body()}
  </Panel>
{/if}

<style>
  .dock {
    padding: 8px 14px 10px;
    background: rgba(5, 8, 13, 0.85);
    border-top: 1px solid var(--line);
  }
  .page-chat {
    display: flex;
    flex-direction: column;
    min-height: 0;
    flex: 1 1 auto;
    width: 100%;
  }
  .log {
    max-height: 9.5rem;
    overflow-y: auto;
    overscroll-behavior: contain;
    display: grid;
    gap: 2px;
    margin-bottom: 6px;
    font-size: 0.9rem;
  }
  .log.page {
    max-height: none;
    flex: 1 1 auto;
    min-height: 8rem;
    align-content: start;
  }
  :global(.panel) .log {
    max-height: 18rem;
  }
  .line {
    margin: 0;
    display: grid;
    grid-template-columns: auto minmax(0, 1fr);
    column-gap: 4px;
    align-items: baseline;
  }
  .line .flag,
  .line .source {
    grid-column: 2;
    justify-self: start;
  }
  .plain {
    white-space: pre-wrap;
  }
  .who {
    color: var(--muted);
    font-size: 0.78rem;
    margin-right: 4px;
  }
  .assistant .who {
    color: var(--accent);
  }
  .live .txt {
    opacity: 0.85;
  }
  .cursor {
    color: var(--accent);
  }
  .input-row {
    display: flex;
    gap: 8px;
    align-items: center;
  }
  .grow {
    flex: 1 1 auto;
    min-width: 0;
  }
  .about,
  .suggest {
    display: flex;
    flex-wrap: wrap;
    gap: 6px;
    align-items: center;
    margin: 0 0 6px;
  }
  .chip.source {
    cursor: pointer;
    background: transparent;
  }
</style>
