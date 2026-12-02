<script lang="ts">
  import { SvelteURLSearchParams } from 'svelte/reactivity';
  import { useHud } from '../ctx';
  import { groupJournalEntries, type JournalRow } from './activityGroups';

  const FILTERS = [
    { id: 'all', label: 'All' },
    { id: 'transcript.final', label: 'Chat' },
    { id: 'task.progress', label: 'Research' },
    { id: 'action.pending', label: 'Pending' },
    { id: 'action.resolved', label: 'Resolved' },
    { id: 'alert', label: 'Alerts' }
  ] as const;

  const { store } = useHud();

  let filter = $state<(typeof FILTERS)[number]['id']>('all');
  let entries = $state<JournalRow[]>([]);
  let loading = $state(false);
  let error = $state<string | null>(null);
  let expanded = $state<string | null>(null);
  let loadedOnce = $state(false);

  const privacyOn = $derived(store.privacy.on);
  const canBrowse = $derived(store.canApprove && !privacyOn);
  const groups = $derived(groupJournalEntries(entries));

  function fmtTime(ts: number): string {
    try {
      return new Date(ts).toLocaleString(undefined, {
        month: 'short',
        day: 'numeric',
        hour: '2-digit',
        minute: '2-digit',
        second: '2-digit'
      });
    } catch {
      return String(ts);
    }
  }

  function typeClass(type: string): string {
    if (type.startsWith('transcript')) return 'chat';
    if (type.startsWith('task')) return 'research';
    if (type.startsWith('action')) return 'action';
    if (type === 'alert') return 'alert';
    return 'other';
  }

  function speaker(row: JournalRow): string {
    if (row.type === 'transcript.final') {
      const role = String(row.payload.role ?? '');
      if (role === 'user') return 'You';
      if (role === 'assistant') return 'Atlas';
    }
    if (row.type === 'task.progress') return 'Research';
    if (row.type.startsWith('action')) return 'Action';
    if (row.type === 'alert') return 'Alert';
    return row.type;
  }

  function lineText(row: JournalRow): string {
    if (row.type === 'transcript.final') {
      const text = row.payload.text;
      if (typeof text === 'string' && text.trim()) return text.trim();
    }
    return row.summary.replace(/^(user|assistant):\s*/i, '');
  }

  async function load() {
    if (!canBrowse) return;
    loading = true;
    error = null;
    try {
      const qs = new SvelteURLSearchParams({ limit: '150' });
      if (filter !== 'all') qs.set('type', filter);
      const res = await fetch(`/api/journal?${qs}`, { credentials: 'same-origin' });
      if (!res.ok) {
        const text = (await res.text()).trim() || res.statusText;
        throw new Error(text);
      }
      const data = (await res.json()) as { ok?: boolean; entries?: JournalRow[] };
      entries = Array.isArray(data.entries) ? data.entries : [];
      expanded = null;
      loadedOnce = true;
    } catch (err) {
      error = err instanceof Error ? err.message : 'Failed to load journal';
      entries = [];
    } finally {
      loading = false;
    }
  }

  $effect(() => {
    void filter;
    void canBrowse;
    if (canBrowse) void load();
  });
</script>

{#if privacyOn}
  <p class="hint">Leave privacy mode to browse the interaction journal.</p>
{:else if !store.canApprove}
  <p class="hint">Activity is available on a remote (approving) device only.</p>
{:else}
  <div class="toolbar">
    <div class="filters" role="tablist" aria-label="Journal filters">
      {#each FILTERS as f (f.id)}
        <button
          type="button"
          class="chip"
          class:on={filter === f.id}
          role="tab"
          aria-selected={filter === f.id}
          onclick={() => (filter = f.id)}
        >
          {f.label}
        </button>
      {/each}
    </div>
    <button class="btn small" type="button" onclick={() => load()} disabled={loading}>
      {loading ? 'Loading…' : 'Refresh'}
    </button>
  </div>

  {#if error}
    <p class="err" role="alert">{error}</p>
  {:else if loading && !loadedOnce}
    <p class="hint">Loading journal…</p>
  {:else if groups.length === 0}
    <p class="hint">No journal entries yet. Chat, research, and approvals will show up here.</p>
  {:else}
    <ul class="log" aria-label="Journal turns">
      {#each groups as group (group.id)}
        <li class="group" class:turn={group.kind === 'turn'} class:single={group.kind === 'single'}>
          <div class="group-head">
            <span class="when mono">{fmtTime(group.ts)}</span>
            {#if group.kind === 'turn'}
              <span class="badge">Turn</span>
              <span class="title" title={group.title}>{group.title}</span>
            {:else}
              <span class="badge soft">{speaker(group.rows[0])}</span>
              <span class="title" title={group.title}>{group.title}</span>
            {/if}
          </div>
          <ul class="lines">
            {#each group.rows as row, i (`${group.id}:${i}`)}
              {@const key = `${group.id}:${i}`}
              <li class="line">
                <button
                  type="button"
                  class="head"
                  aria-expanded={expanded === key}
                  onclick={() => (expanded = expanded === key ? null : key)}
                >
                  <span class="who" data-kind={typeClass(row.type)}>{speaker(row)}</span>
                  <span class="sum">{lineText(row)}</span>
                </button>
                {#if expanded === key}
                  <pre class="detail mono">{JSON.stringify(row.payload, null, 2)}</pre>
                {/if}
              </li>
            {/each}
          </ul>
        </li>
      {/each}
    </ul>
  {/if}
{/if}

<style>
  .hint,
  .err {
    margin: 8px 0 0;
    font-size: 0.85rem;
    color: var(--muted);
  }
  .err {
    color: var(--danger, #ff6b7a);
  }
  .toolbar {
    display: flex;
    flex-wrap: wrap;
    gap: 8px;
    align-items: center;
    justify-content: space-between;
    margin-top: 4px;
  }
  .filters {
    display: flex;
    flex-wrap: wrap;
    gap: 6px;
  }
  .chip {
    border: 1px solid var(--line, rgba(120, 160, 190, 0.35));
    background: transparent;
    color: var(--muted);
    font: inherit;
    font-size: 0.75rem;
    letter-spacing: 0.04em;
    text-transform: uppercase;
    padding: 4px 9px;
    border-radius: 999px;
    cursor: pointer;
  }
  .chip.on {
    border-color: var(--accent);
    color: var(--accent);
    background: rgba(63, 240, 255, 0.08);
  }
  .log {
    list-style: none;
    margin: 12px 0 0;
    padding: 0;
    max-height: min(55vh, 520px);
    overflow: auto;
    display: grid;
    gap: 10px;
  }
  .group {
    border: 1px solid var(--line, rgba(120, 160, 190, 0.25));
    border-radius: 8px;
    background: rgba(8, 16, 24, 0.35);
  }
  .group.turn {
    border-color: rgba(63, 240, 255, 0.28);
  }
  .group-head {
    display: grid;
    grid-template-columns: 7.5rem auto 1fr;
    gap: 8px;
    align-items: baseline;
    padding: 8px 10px 6px;
    border-bottom: 1px solid var(--line, rgba(120, 160, 190, 0.18));
  }
  .when {
    color: var(--muted);
    font-size: 0.72rem;
  }
  .badge {
    font-size: 0.65rem;
    letter-spacing: 0.06em;
    text-transform: uppercase;
    color: var(--accent);
    border: 1px solid rgba(63, 240, 255, 0.35);
    border-radius: 999px;
    padding: 1px 7px;
  }
  .badge.soft {
    color: var(--muted);
    border-color: var(--line, rgba(120, 160, 190, 0.35));
  }
  .title {
    font-size: 0.82rem;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
    color: var(--fg, inherit);
  }
  .lines {
    list-style: none;
    margin: 0;
    padding: 4px 0;
  }
  .head {
    width: 100%;
    display: grid;
    grid-template-columns: 5.5rem 1fr;
    gap: 8px;
    align-items: baseline;
    text-align: left;
    border: 0;
    background: transparent;
    color: inherit;
    font: inherit;
    padding: 6px 10px;
    cursor: pointer;
  }
  .head:hover {
    background: rgba(63, 240, 255, 0.05);
  }
  .who {
    font-size: 0.68rem;
    letter-spacing: 0.04em;
    text-transform: uppercase;
    color: var(--muted);
  }
  .who[data-kind='chat'] {
    color: var(--accent);
  }
  .who[data-kind='research'] {
    color: #9ad0ff;
  }
  .who[data-kind='action'] {
    color: #ffd48a;
  }
  .who[data-kind='alert'] {
    color: #ff8f9a;
  }
  .sum {
    font-size: 0.82rem;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
  .detail {
    margin: 0;
    padding: 0 10px 10px 10px;
    font-size: 0.72rem;
    color: var(--muted);
    white-space: pre-wrap;
    word-break: break-word;
    max-height: 220px;
    overflow: auto;
  }
  @media (max-width: 720px) {
    .group-head,
    .head {
      grid-template-columns: 1fr;
      gap: 2px;
    }
    .title,
    .sum {
      white-space: normal;
    }
  }
</style>
