<script lang="ts">
  import { onMount } from 'svelte';
  import { useHud } from '../ctx';
  import { safeText } from '../format/text';

  /**
   * Settings → Learning (events.v1 1.22.0): memories and skills over time.
   * Remote devices only. Privacy mode keeps structure and hides text.
   */
  const { store } = useHud();

  let busy = $state(false);
  let note = $state('');
  let filter = $state<'all' | 'memory' | 'skill'>('all');

  const listed = $derived(store.timeline);
  const events = $derived(listed?.events ?? []);

  let privacyWasOn = $state(store.privacy.on);

  onMount(() => {
    void refresh();
  });

  $effect(() => {
    const on = store.privacy.on;
    if (privacyWasOn && !on) void refresh();
    privacyWasOn = on;
  });

  async function refresh(): Promise<void> {
    note = '';
    busy = true;
    const r = await store.listTimeline(filter === 'all' ? undefined : filter);
    busy = false;
    if (!r.ok) note = r.message;
  }

  function when(at: number): string {
    return new Date(at).toLocaleString();
  }
</script>

<p class="lead">When memories and skills were learned, approved, edited, archived, rejected or forgotten.</p>

<div class="filters" role="group" aria-label="Filter by type">
  <button class="btn" class:on={filter === 'all'} type="button" disabled={busy} onclick={() => { filter = 'all'; void refresh(); }}>All</button>
  <button class="btn" class:on={filter === 'memory'} type="button" disabled={busy} onclick={() => { filter = 'memory'; void refresh(); }}>Memories</button>
  <button class="btn" class:on={filter === 'skill'} type="button" disabled={busy} onclick={() => { filter = 'skill'; void refresh(); }}>Skills</button>
</div>

{#if store.privacy.on}
  <p class="hint">Privacy mode is on. Times and kinds stay; the text is hidden.</p>
{/if}

{#if listed && events.length === 0}
  <p class="hint empty">No learning events yet.</p>
{:else}
  <ol class="rows" aria-label="Learning timeline">
    {#each events as event (event.id)}
      <li class="row">
        <div class="meta">
          <span class="badge">{event.kind}</span>
          <span class="badge">{event.action}</span>
          <span>{when(event.at)}</span>
        </div>
        <p class="hint">{event.resource_id}</p>
        {#if event.text}
          <p class="text">{safeText(event.text, 200)}</p>
        {/if}
      </li>
    {/each}
  </ol>
{/if}

{#if listed?.truncated}<p class="hint">Showing the newest {events.length} events.</p>{/if}
{#if note}<p class="hint" role="status">{note}</p>{/if}

<div class="actions">
  <button class="btn" type="button" disabled={busy} onclick={() => void refresh()}>Refresh</button>
</div>

<style>
  .lead {
    margin: 0 0 6px;
  }
  .filters {
    display: flex;
    gap: 8px;
    margin: 0 0 12px;
  }
  .btn.on {
    outline: 1px solid currentColor;
  }
  .rows {
    list-style: none;
    margin: 0;
    padding: 0;
  }
  .row {
    padding: 8px 0;
    border-top: 1px solid color-mix(in srgb, currentColor 18%, transparent);
  }
  .meta {
    display: flex;
    gap: 8px;
    flex-wrap: wrap;
    align-items: center;
  }
  .badge {
    font-size: 0.75rem;
    letter-spacing: 0.04em;
    text-transform: uppercase;
  }
  .text,
  .hint,
  .empty {
    margin: 4px 0 0;
  }
</style>
