<script lang="ts">
  import { useHud } from './ctx';
  import type { LayoutPanelId } from './generated/events';
  import Orb from './orb/Orb.svelte';
  import Transcript from './panels/Transcript.svelte';
  import { FALLBACK_LAYOUTS, REGISTRY, sanitizeSlots } from './panels/registry';
  import { typed, type DiscordPanel, type EgressPanel } from './panels/data';
  import { breakpoint, resolveProfile } from './state/settings.svelte';
  import Alerts from './ui/Alerts.svelte';
  import LiveRegions from './ui/LiveRegions.svelte';
  import Notices from './ui/Notices.svelte';
  import ReaderSheet from './ui/ReaderSheet.svelte';
  import HealthReauthDialog from './panels/HealthReauthDialog.svelte';
  import ReauthDialog from './panels/ReauthDialog.svelte';
  import TopBar from './ui/TopBar.svelte';

  const { store, settings } = useHud();

  const profile = $derived(resolveProfile(settings.profile, store.device?.role, settings.viewportWidth));
  const bp = $derived(breakpoint(settings.viewportWidth));
  const slots = $derived(sanitizeSlots(store.layouts[profile] ?? FALLBACK_LAYOUTS[profile]));
  const clockInBar = $derived(slots.top === 'clock' || slots.top === undefined);
  const kiosk = $derived(profile === 'kiosk');
  const phone = $derived(!kiosk && bp === 'compact');
  const desk = $derived(!kiosk && !phone);
  const collapsible = $derived(bp === 'compact' && !phone);

  const discord = $derived(typed(store.panels.discord) as DiscordPanel | undefined);
  const egress = $derived(typed(store.panels.egress_audit) as EgressPanel | undefined);
  const discordEmpty = $derived(!discord || discord.redacted || discord.data.items.length === 0);
  const researchEmpty = $derived(store.tasks.length === 0);
  const egressQuiet = $derived(
    !!egress && egress.data.egress.proxy === 'up' && egress.data.audit.chain === 'ok' && egress.data.egress.blocked_24h === 0
  );

  /** The conversation has something in it: the orb shrinks to a mark so the words get the room. */
  const talking = $derived(store.transcript.length > 0 || store.streaming !== null || store.partial !== null);

  let moreOpen = $state(false);

  $effect(() => {
    const root = document.documentElement;
    if (settings.motion === 'system') delete root.dataset.motion;
    else root.dataset.motion = settings.motion === 'reduce' ? 'reduce' : 'full';
  });
</script>

{#snippet panel(id: LayoutPanelId)}
  {@const C = REGISTRY[id].component}
  <C {collapsible} />
{/snippet}

<a class="skip" href="#main">Skip to main content</a>
<LiveRegions />

<div
  class="shell"
  data-bp={bp}
  data-profile={profile}
  data-layout={kiosk ? 'kiosk' : phone ? 'phone' : 'desk'}
  data-privacy={store.privacy.on ? 'on' : 'off'}
  data-connection={store.connection}
>
  <TopBar showClock={clockInBar} />
  {#if slots.top && slots.top !== 'clock'}
    <div class="strip">{@render panel(slots.top)}</div>
  {/if}

  {#if phone}
    <nav class="phone-tabs" aria-label="Phone destinations">
      {#each [['talk', 'Talk'], ['mail', 'Mail'], ['today', 'Today'], ['portfolio', 'Portfolio']] as [id, label] (id)}
        <button
          class="tab"
          type="button"
          class:active={store.phoneTab === id}
          aria-current={store.phoneTab === id ? 'page' : undefined}
          onclick={() => (store.phoneTab = id as typeof store.phoneTab)}
        >
          {label}
        </button>
      {/each}
    </nav>
    <main id="main" tabindex="-1" class="phone-main">
      {#if store.phoneTab === 'talk'}
        <Orb mark={talking} />
        {#if store.privacy.on}
          <p class="privacy-tag mono"><span aria-hidden="true">◐</span> PRIVACY</p>
        {/if}
        <Alerts />
        {#if store.pendingCount}
          {@render panel('pending')}
        {/if}
        <Transcript page />
      {:else if store.phoneTab === 'mail'}
        {@render panel('email')}
      {:else if store.phoneTab === 'today'}
        {@render panel('calendar')}
      {:else}
        {@render panel('portfolio')}
      {/if}
    </main>
  {:else if desk}
    <main id="main" tabindex="-1" class="desk-main">
      <!-- svelte-ignore a11y_no_noninteractive_tabindex -->
      <!-- A scrollable region must be keyboard-focusable (WCAG 2.1.1). -->
      <aside class="side left" aria-label="Glance" tabindex="0">
        {@render panel('email')}
        {@render panel('calendar')}
        {@render panel('portfolio')}
      </aside>
      <section class="center conversation" aria-label="Conversation">
        <Orb mark={talking} />
        {#if store.privacy.on}
          <p class="privacy-tag mono" title="Privacy mode is on: sensitive panels and transcripts are hidden on this device.">
            <span aria-hidden="true">◐</span> PRIVACY
          </p>
        {/if}
        <Alerts />
        <Transcript page />
      </section>
      <!-- svelte-ignore a11y_no_noninteractive_tabindex -->
      <!-- A scrollable region must be keyboard-focusable (WCAG 2.1.1). -->
      <aside class="side right" aria-label="To do and more" tabindex="0">
        {@render panel('pending')}
        <section class="more" data-panel="more">
          <button class="btn" type="button" aria-expanded={moreOpen} onclick={() => (moreOpen = !moreOpen)}>More</button>
          {#if !moreOpen}
            <p class="sub">Weather, markets, system{#if !discordEmpty}, Discord{/if}{#if !researchEmpty}, research{/if}{#if !egressQuiet}, egress{/if}</p>
          {/if}
          <div class="more-body" hidden={!moreOpen}>
            {@render panel('weather')}
            {@render panel('markets')}
            {@render panel('system')}
            {@render panel('host')}
            {@render panel('digest')}
            {#if discordEmpty}
              <p class="empty">Discord has nothing new.</p>
            {/if}
            {@render panel('discord')}
            {#if researchEmpty}
              <p class="empty">No research tasks.</p>
            {/if}
            {@render panel('research')}
            {#if egressQuiet}
              <p class="empty">Egress and audit are quiet.</p>
            {/if}
            {@render panel('egress_audit')}
          </div>
        </section>
      </aside>
    </main>
  {:else}
    <main id="main" tabindex="-1">
      <!-- svelte-ignore a11y_no_noninteractive_tabindex -->
      <!-- A scrollable region must be keyboard-focusable (WCAG 2.1.1). -->
      <aside class="side left" aria-label="Left panels" tabindex="0">
        {#each slots.left as id (id)}
          {#if id === 'discord' && discordEmpty}
            <!-- folded into More on the kiosk too when empty -->
          {:else}
            {@render panel(id)}
          {/if}
        {/each}
      </aside>

      <section class="center" aria-label="ATLAS core">
        <Orb />
        {#if store.privacy.on}
          <p
            class="privacy-tag mono"
            title="Privacy mode is on: sensitive panels and transcripts are hidden on this device."
          >
            <span aria-hidden="true">◐</span> PRIVACY
          </p>
        {/if}
        <Alerts />
      </section>

      <!-- svelte-ignore a11y_no_noninteractive_tabindex -->
      <!-- A scrollable region must be keyboard-focusable (WCAG 2.1.1). -->
      <aside class="side right" aria-label="Right panels" tabindex="0">
        {#each slots.right as id (id)}
          {#if (id === 'research' && researchEmpty) || (id === 'egress_audit' && egressQuiet)}
            <!-- folded -->
          {:else}
            {@render panel(id)}
          {/if}
        {/each}
        {#if discordEmpty || researchEmpty || egressQuiet}
          <section class="more" data-panel="more">
            <button class="btn" type="button" aria-expanded={moreOpen} onclick={() => (moreOpen = !moreOpen)}>More</button>
            <div hidden={!moreOpen}>
              {#if discordEmpty}{@render panel('discord')}{/if}
              {#if researchEmpty}{@render panel('research')}{/if}
              {#if egressQuiet}{@render panel('egress_audit')}{/if}
            </div>
          </section>
        {/if}
      </aside>
    </main>
    {#if slots.bottom === 'transcript'}
      <Transcript dock />
    {:else if slots.bottom}
      <div class="strip">{@render panel(slots.bottom)}</div>
    {/if}
  {/if}
</div>

<Notices />
<ReaderSheet />
{#if store.reauth}<ReauthDialog />{/if}
{#if store.healthReauth}<HealthReauthDialog />{/if}

<style>
  .skip {
    position: absolute;
    left: 8px;
    top: -48px;
    z-index: 100;
    padding: 6px 10px;
    background: var(--panel-solid);
    border: 1px solid var(--accent);
    color: var(--text);
  }
  .skip:focus {
    top: 8px;
  }

  .shell {
    display: flex;
    flex-direction: column;
    height: 100%;
    min-height: 0;
    background:
      radial-gradient(ellipse at 50% 38%, rgba(31, 209, 255, 0.07), transparent 60%),
      var(--bg);
  }
  .shell[data-connection='reconnecting'] main,
  .shell[data-connection='closed'] main {
    opacity: 0.7;
  }
  .strip {
    padding: 8px 14px 0;
  }

  main {
    flex: 1 1 auto;
    min-height: 0;
    display: grid;
    grid-template-columns: minmax(230px, 310px) minmax(0, 1fr) minmax(230px, 310px);
    gap: 12px;
    padding: 12px 14px;
    outline: none;
  }
  .side {
    display: grid;
    gap: 10px;
    align-content: start;
    min-height: 0;
    overflow-y: auto;
    padding: 2px;
  }
  .center {
    --orb-size: min(46vh, 460px);
    display: grid;
    align-content: center;
    justify-items: center;
    gap: 14px;
    min-width: 0;
    min-height: 0;
  }
  .center.conversation {
    --orb-size: min(40vh, 380px); /* while the conversation is empty; the mark sets its own size */
    display: flex;
    flex-direction: column;
    align-items: stretch;
    justify-items: stretch;
    align-content: stretch;
    gap: 8px;
  }
  .privacy-tag {
    margin: 0;
    padding: 2px 10px;
    border: 1px solid var(--line);
    letter-spacing: 0.2em;
    font-size: 0.8rem;
    color: var(--muted);
  }

  .phone-tabs {
    display: flex;
    border-bottom: 1px solid var(--line-dim);
  }
  .tab {
    flex: 1;
    min-height: 40px;
    background: transparent;
    border: 0;
    border-bottom: 2px solid transparent;
    color: var(--muted);
    letter-spacing: 0.08em;
    text-transform: uppercase;
    font-size: 0.75rem;
  }
  .tab.active {
    color: var(--text);
    border-bottom-color: var(--accent);
  }
  .phone-main {
    --orb-size: min(28vh, 220px);
    display: flex;
    flex-direction: column;
    overflow: hidden;
    gap: 8px;
    padding: 8px 12px 12px;
  }
  .more {
    padding: 8px 10px;
    border: 1px solid var(--line-dim);
  }
  .more-body:not([hidden]) {
    display: grid;
    gap: 10px;
    margin-top: 8px;
  }

  .shell[data-bp='medium'] main:not(.desk-main):not(.phone-main) {
    grid-template-columns: 1fr 1fr;
    grid-template-rows: auto 1fr;
    overflow-y: auto;
    align-content: start;
  }
  .shell[data-bp='medium'] .center:not(.conversation) {
    --orb-size: min(340px, 36vh);
    grid-column: 1 / -1;
    grid-row: 1;
  }
  .shell[data-bp='medium'] .side {
    overflow: visible;
    grid-row: 2;
  }

  .shell[data-bp='compact'] main:not(.phone-main) {
    display: flex;
    flex-direction: column;
    overflow-y: auto;
    gap: 10px;
    padding: 8px 12px;
  }
  .shell[data-bp='compact'] .center:not(.conversation) {
    --orb-size: min(30vh, 220px);
    order: 0;
    flex: 0 0 auto;
  }
</style>
