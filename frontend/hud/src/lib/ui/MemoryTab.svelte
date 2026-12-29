<script lang="ts">
  import { onMount } from 'svelte';
  import { useHud } from '../ctx';
  import type { MemoryRow } from '../generated/events';
  import { safeText } from '../format/text';
  import { MAX_MEMORY_EDIT } from '../state/hud.svelte';
  import PinDialog from './PinDialog.svelte';

  /**
   * Settings → Memory (events.v1 1.20.0): what ATLAS has stored, with forget, pin, and edit; the settings; wipe.
   * Episode notes (category "episode") are ATLAS's own notes of a quiet stretch: forget only.
   * Conversation history: search, forget one turn, wipe with the PIN.
   * Pending learned changes wait here until Approve (PIN), Edit-then-approve (PIN), or Reject.
   * Remote devices only. List, pin, edit and history search are refused in privacy mode; forget, the toggles and wipe are not.
   * Row and turn text is plain text (never Markdown or links) and is not logged or kept beyond this store.
   */
  const { store } = useHud();

  let editing = $state<string | null>(null);
  let draft = $state('');
  let busy = $state(false);
  let note = $state('');
  let wipeConfirm = $state(false);
  let wipePin = $state(false);
  let historyQuery = $state('');
  let historyWipeConfirm = $state(false);
  let historyWipePin = $state(false);
  let pendingEdit = $state<string | null>(null);
  let pendingDraft = $state('');
  let pendingPin = $state<{ id: string; text?: string } | null>(null);

  const listed = $derived(store.memories);
  const rows = $derived(listed?.rows ?? []);
  const settings = $derived(listed?.settings ?? null);
  const turns = $derived(store.history?.turns ?? []);
  const pending = $derived(store.pendingMemories?.items ?? []);

  onMount(() => {
    if (!store.privacy.on) void refresh();
  });

  async function refresh(): Promise<void> {
    note = '';
    const r = await store.listMemories();
    if (!r.ok) note = r.message;
    const h = await store.searchHistory(historyQuery);
    if (!h.ok && !note) note = h.message;
    const p = await store.listPendingMemories();
    if (!p.ok && !note) note = p.message;
  }

  async function run(work: () => Promise<{ ok: boolean; message: string }>): Promise<void> {
    busy = true;
    note = '';
    const r = await work();
    busy = false;
    if (!r.ok) note = r.message;
  }

  function startEdit(row: MemoryRow): void {
    editing = row.id;
    draft = row.text;
    note = '';
  }

  async function saveEdit(id: string): Promise<void> {
    await run(() => store.editMemory(id, draft));
    if (!note) editing = null;
  }

  function day(at: number): string {
    return new Date(at).toLocaleDateString(undefined, { year: 'numeric', month: 'short', day: 'numeric' });
  }

  function kind(row: MemoryRow): string {
    if (row.category === 'episode') return 'Note';
    if (row.tainted) return 'Untrusted';
    return row.pinned ? 'Kept' : 'Learned';
  }

  async function finishWipe(): Promise<void> {
    wipePin = false;
    wipeConfirm = false;
    await run(() => store.wipeMemories());
    if (!note) note = 'Every memory was deleted.';
  }

  async function finishPendingApprove(): Promise<void> {
    const action = pendingPin;
    pendingPin = null;
    if (!action) return;
    await run(() => store.approvePendingMemory(action.id, action.text));
    if (!note) {
      pendingEdit = null;
      await refresh();
    }
  }

  async function finishHistoryWipe(): Promise<void> {
    historyWipePin = false;
    historyWipeConfirm = false;
    await run(() => store.wipeHistory());
    if (!note) note = 'Every stored conversation was deleted.';
  }
</script>

{#if store.privacy.on}
  <p class="lead">Privacy mode is on. Leave it to see what ATLAS remembers.</p>
  <p class="hint">“Forget that …” still works by voice while privacy mode is on. Rejecting a pending change still works.</p>
  {#if store.pendingCleanup && store.pendingCleanup.length > 0}
    <ul class="rows" aria-label="Pending memories to clean up">
      {#each store.pendingCleanup as item (item.id)}
        <li class="row">
          <div class="meta">
            <span class="badge">{item.kind}</span>
            <span>{item.id}</span>
          </div>
          <div class="row-actions">
            <button class="btn" type="button" disabled={busy} onclick={() => void run(() => store.rejectPendingMemory(item.id))}>Reject</button>
          </div>
        </li>
      {/each}
    </ul>
  {:else}
    <p class="hint">Open this tab before privacy mode to reject pending memories by id.</p>
  {/if}
{:else}
  <p class="lead">
    What ATLAS remembers about you. Kept rows stay until you delete them; learned rows expire. Untrusted rows came from
    mail or other outside text and are never used as instructions.
  </p>

  {#if settings}
    <div class="form">
      <label class="check" for="mem-inject">
        <input
          id="mem-inject"
          type="checkbox"
          checked={settings.inject}
          disabled={busy}
          onchange={(e) => void run(() => store.setMemorySettings({ inject: e.currentTarget.checked }))}
        />
        Use memories when answering
      </label>
      <label class="check" for="mem-learn">
        <input
          id="mem-learn"
          type="checkbox"
          checked={settings.auto_extract}
          disabled={busy}
          onchange={(e) => void run(() => store.setMemorySettings({ auto_extract: e.currentTarget.checked }))}
        />
        Learn from what I say
      </label>
      <label for="mem-extract-mode">Learned facts</label>
      <select
        id="mem-extract-mode"
        class="input"
        value={settings.auto_extract_mode}
        disabled={busy}
        onchange={(e) =>
          void run(() =>
            store.setMemorySettings({ auto_extract_mode: e.currentTarget.value as 'review' | 'save' })
          )}
      >
        <option value="review">Wait for my approval</option>
        <option value="save">Save immediately</option>
      </select>
      <label class="check" for="mem-review">
        <input
          id="mem-review"
          type="checkbox"
          checked={settings.review_enabled}
          disabled={busy}
          onchange={(e) => void run(() => store.setMemorySettings({ review_enabled: e.currentTarget.checked }))}
        />
        Review recent conversations after a quiet stretch
      </label>
      <p class="hint">Only from your own lines, and only while the desktop is already awake. Nothing is used until you approve it.</p>
      <label for="mem-review-quiet">Review after</label>
      <select
        id="mem-review-quiet"
        class="input"
        value={String(settings.review_quiet_hours)}
        disabled={busy}
        onchange={(e) =>
          void run(() =>
            store.setMemorySettings({ review_quiet_hours: Number(e.currentTarget.value) as 1 | 2 | 4 | 8 })
          )}
      >
        <option value="1">1 hour</option>
        <option value="2">2 hours</option>
        <option value="4">4 hours</option>
        <option value="8">8 hours</option>
      </select>
      <label for="mem-pending-retention">Keep pending changes for</label>
      <select
        id="mem-pending-retention"
        class="input"
        value={String(settings.pending_retention_days)}
        disabled={busy}
        onchange={(e) =>
          void run(() =>
            store.setMemorySettings({ pending_retention_days: Number(e.currentTarget.value) as 7 | 30 | 90 })
          )}
      >
        <option value="7">7 days</option>
        <option value="30">30 days</option>
        <option value="90">90 days</option>
      </select>
      <label for="mem-skill-stale">Mark unused skills stale after</label>
      <select
        id="mem-skill-stale"
        class="input"
        value={String(settings.skill_stale_days)}
        disabled={busy}
        onchange={(e) =>
          void run(() =>
            store.setMemorySettings({ skill_stale_days: Number(e.currentTarget.value) as 7 | 14 | 30 | 60 | 90 })
          )}
      >
        <option value="7">7 days</option>
        <option value="14">14 days</option>
        <option value="30">30 days</option>
        <option value="60">60 days</option>
        <option value="90">90 days</option>
      </select>
      <label for="mem-skill-archive">Archive unused skills after</label>
      <select
        id="mem-skill-archive"
        class="input"
        value={String(settings.skill_archive_days)}
        disabled={busy}
        onchange={(e) =>
          void run(() =>
            store.setMemorySettings({ skill_archive_days: Number(e.currentTarget.value) as 30 | 60 | 90 | 180 })
          )}
      >
        <option value="30">30 days</option>
        <option value="60">60 days</option>
        <option value="90">90 days</option>
        <option value="180">180 days</option>
      </select>
      <label for="mem-discord-reply">Discord replies</label>
      <select
        id="mem-discord-reply"
        class="input"
        value={settings.discord_reply_mode}
        disabled={busy}
        onchange={(e) =>
          void run(() =>
            store.setMemorySettings({ discord_reply_mode: e.currentTarget.value as 'approve' | 'auto_safe' })
          )}
      >
        <option value="approve">Ask me in the HUD first</option>
        <option value="auto_safe">Reply on Discord when nothing sensitive is in the answer</option>
      </select>
      <label for="mem-retention">Keep learned memories for</label>
      <select
        id="mem-retention"
        class="input"
        value={String(settings.extracted_retention_days)}
        disabled={busy}
        onchange={(e) =>
          void run(() =>
            store.setMemorySettings({
              extracted_retention_days: Number(e.currentTarget.value) as 7 | 30 | 90 | 365
            })
          )}
      >
        <option value="7">7 days</option>
        <option value="30">30 days</option>
        <option value="90">90 days</option>
        <option value="365">1 year</option>
      </select>
      <label class="check" for="mem-episodes">
        <input
          id="mem-episodes"
          type="checkbox"
          checked={settings.episodes}
          disabled={busy}
          onchange={(e) => void run(() => store.setMemorySettings({ episodes: e.currentTarget.checked }))}
        />
        Write a note after each quiet stretch
      </label>
      <p class="hint">
        Only from your own words, and only while the desktop is already awake. Notes are never used when answering.
      </p>
      <label for="mem-history-retention">Keep conversation history for</label>
      <select
        id="mem-history-retention"
        class="input"
        value={String(settings.history_retention_days)}
        disabled={busy}
        onchange={(e) =>
          void run(() =>
            store.setMemorySettings({
              history_retention_days: Number(e.currentTarget.value) as 7 | 30 | 90 | 365
            })
          )}
      >
        <option value="7">7 days</option>
        <option value="30">30 days</option>
        <option value="90">90 days</option>
        <option value="365">1 year</option>
      </select>
      <label for="mem-episode-retention">Keep notes for</label>
      <select
        id="mem-episode-retention"
        class="input"
        value={String(settings.episode_retention_days)}
        disabled={busy}
        onchange={(e) =>
          void run(() =>
            store.setMemorySettings({ episode_retention_days: Number(e.currentTarget.value) as 7 | 30 | 90 })
          )}
      >
        <option value="7">7 days</option>
        <option value="30">30 days</option>
        <option value="90">90 days</option>
      </select>
    </div>
  {/if}

  <h3 class="lead">Waiting for approval</h3>
  <p class="hint">Learned changes stay here until you approve them. Nothing in this list is used when answering.</p>
  {#if store.pendingMemories && pending.length === 0}
    <p class="hint empty">Nothing is waiting.</p>
  {/if}
  <ul class="rows" aria-label="Pending memories">
    {#each pending as item (item.id)}
      <li class="row">
        <div class="meta">
          <span class="badge">{item.kind}</span>
          <span>{item.origin}</span>
          <span>· expires {day(item.expires_at)}</span>
        </div>
        {#if pendingEdit === item.id}
          <textarea class="input" rows="2" maxlength="200" bind:value={pendingDraft} aria-label="Pending memory text"></textarea>
          <div class="row-actions">
            <button class="btn primary" type="button" disabled={busy} onclick={() => (pendingPin = { id: item.id, text: pendingDraft })}>Approve edited…</button>
            <button class="btn" type="button" disabled={busy} onclick={() => (pendingEdit = null)}>Cancel</button>
          </div>
        {:else}
          <p class="text">{safeText(item.text, 200)}</p>
          <div class="row-actions">
            <button class="btn primary" type="button" disabled={busy} onclick={() => (pendingPin = { id: item.id })}>Approve…</button>
            {#if item.kind !== 'expire'}
              <button class="btn" type="button" disabled={busy} onclick={() => { pendingEdit = item.id; pendingDraft = item.text; }}>Edit</button>
            {/if}
            <button class="btn" type="button" disabled={busy} onclick={() => void run(() => store.rejectPendingMemory(item.id))}>Reject</button>
          </div>
        {/if}
      </li>
    {/each}
  </ul>

  {#if listed && rows.length === 0}
    <p class="hint empty">Nothing is stored yet. Say “remember that …” to add something.</p>
  {/if}

  <ul class="rows" aria-label="Memories">
    {#each rows as row (row.id)}
      <li class="row" class:tainted={row.tainted} class:episode={row.category === 'episode'}>
        <div class="meta">
          <span class="badge">{kind(row)}</span>
          <span>{day(row.created_at)}</span>
          {#if row.expires_at !== undefined}<span>· expires {day(row.expires_at)}</span>{/if}
        </div>
        {#if editing === row.id}
          <textarea class="input" rows="2" maxlength={MAX_MEMORY_EDIT} bind:value={draft} aria-label="Memory text"></textarea>
          <div class="row-actions">
            <button class="btn primary" type="button" disabled={busy} onclick={() => void saveEdit(row.id)}>Save</button>
            <button class="btn" type="button" disabled={busy} onclick={() => (editing = null)}>Cancel</button>
          </div>
        {:else}
          <p class="text">{safeText(row.text, 2000)}</p>
          <div class="row-actions">
            {#if !row.tainted && row.category !== 'episode'}
              <button class="btn" type="button" disabled={busy} onclick={() => startEdit(row)}>Edit</button>
              <button class="btn" type="button" disabled={busy} onclick={() => void run(() => store.pinMemory(row.id, !row.pinned))}>
                {row.pinned ? 'Let it expire' : 'Keep'}
              </button>
            {/if}
            <button class="btn" type="button" disabled={busy} onclick={() => void run(() => store.forgetMemory(row.id))}>Forget</button>
          </div>
        {/if}
      </li>
    {/each}
  </ul>
  {#if listed?.truncated}<p class="hint">Showing the first {rows.length}. Export the file to see every memory.</p>{/if}

  <h3 class="lead">Conversation history</h3>
  <p class="hint">What you asked and what ATLAS answered. Turns from privacy mode are not stored. History is not included in the memories export.</p>
  <div class="form">
    <label for="hist-query">Search past conversations</label>
    <input
      id="hist-query"
      class="input"
      maxlength="200"
      bind:value={historyQuery}
      disabled={busy}
      onkeydown={(e) => {
        if (e.key === 'Enter') void run(() => store.searchHistory(historyQuery));
      }}
    />
    <button class="btn" type="button" disabled={busy} onclick={() => void run(() => store.searchHistory(historyQuery))}>Search history</button>
  </div>
  {#if store.history && turns.length === 0}
    <p class="hint empty">No stored conversations match.</p>
  {/if}
  <ul class="rows" aria-label="Conversation history">
    {#each turns as turn (turn.id)}
      <li class="row" class:tainted={turn.tainted}>
        <div class="meta">
          <span class="badge">{turn.tainted ? 'Untrusted reply' : 'Turn'}</span>
          <span>{day(turn.created_at)}</span>
          <span>· expires {day(turn.expires_at)}</span>
        </div>
        <p class="text">{safeText(turn.user_text, 2000)}</p>
        <p class="text">{safeText(turn.assistant_text, 4000)}</p>
        <div class="row-actions">
          <button class="btn" type="button" disabled={busy} onclick={() => void run(() => store.forgetHistory(turn.id))}>Forget</button>
        </div>
      </li>
    {/each}
  </ul>
  {#if store.history?.truncated}<p class="hint">Showing the first {turns.length} turns.</p>{/if}
  <div class="actions">
    {#if historyWipeConfirm}
      <span class="hint">Delete every stored conversation? Backups still hold them for a few weeks.</span>
      <button class="btn danger" type="button" disabled={busy} onclick={() => (historyWipePin = true)}>Wipe history…</button>
      <button class="btn" type="button" onclick={() => (historyWipeConfirm = false)}>Cancel</button>
    {:else}
      <button class="btn" type="button" disabled={busy} onclick={() => (historyWipeConfirm = true)}>Wipe history…</button>
    {/if}
  </div>
{/if}

{#if note}<p class="hint" role="status">{note}</p>{/if}

<div class="actions">
  {#if !store.privacy.on}
    <button class="btn" type="button" disabled={busy} onclick={() => void refresh()}>Refresh</button>
  {/if}
  {#if wipeConfirm}
    <span class="hint">Delete every memory? Backups still hold them for a few weeks.</span>
    <button class="btn danger" type="button" disabled={busy} onclick={() => (wipePin = true)}>Wipe all…</button>
    <button class="btn" type="button" onclick={() => (wipeConfirm = false)}>Cancel</button>
  {:else}
    <button class="btn" type="button" disabled={busy} onclick={() => (wipeConfirm = true)}>Wipe memories…</button>
  {/if}
</div>

{#if wipePin}
  <PinDialog
    title="PIN to wipe memories"
    hint="Every stored memory is deleted from the Pi. This can't be undone here."
    ongranted={() => void finishWipe()}
    oncancel={() => (wipePin = false)}
  />
{/if}

{#if pendingPin}
  <PinDialog
    title="PIN to approve a memory"
    hint="This writes the fact into memory. Nothing is used until you approve it."
    ongranted={() => void finishPendingApprove()}
    oncancel={() => (pendingPin = null)}
  />
{/if}

{#if historyWipePin}
  <PinDialog
    title="PIN to wipe conversation history"
    hint="Every stored conversation is deleted from the Pi. This can't be undone here."
    ongranted={() => void finishHistoryWipe()}
    oncancel={() => (historyWipePin = false)}
  />
{/if}

<style>
  .lead {
    margin: 0 0 6px;
    font-size: 0.82rem;
    color: var(--muted);
  }
  .hint {
    margin: 4px 0 0;
    font-size: 0.78rem;
    color: var(--muted);
  }
  .form {
    display: grid;
    gap: 4px;
    margin-bottom: 10px;
  }
  label {
    color: var(--muted);
    font-size: 0.78rem;
    letter-spacing: 0.06em;
    text-transform: uppercase;
    margin-top: 6px;
  }
  label.check {
    display: flex;
    align-items: center;
    gap: 8px;
    text-transform: none;
    letter-spacing: 0;
    font-size: 0.85rem;
    color: var(--text, inherit);
    cursor: pointer;
  }
  label.check input {
    width: 1rem;
    height: 1rem;
    accent-color: var(--accent);
  }
  .rows {
    list-style: none;
    margin: 8px 0 0;
    padding: 0;
    display: grid;
    gap: 8px;
    max-height: 50vh;
    overflow-y: auto;
  }
  .row {
    border: 1px solid var(--line, rgba(120, 160, 190, 0.25));
    border-radius: 6px;
    padding: 8px 10px;
  }
  .row.tainted {
    border-style: dashed;
  }
  .meta {
    display: flex;
    gap: 6px;
    font-size: 0.72rem;
    color: var(--muted);
  }
  .badge {
    text-transform: uppercase;
    letter-spacing: 0.08em;
    color: var(--accent);
  }
  .episode .badge {
    color: var(--muted);
  }
  .tainted .badge {
    color: var(--warn, #e0a040);
  }
  .text {
    margin: 4px 0;
    white-space: pre-wrap;
    overflow-wrap: anywhere;
  }
  .row-actions,
  .actions {
    display: flex;
    gap: 8px;
    justify-content: flex-end;
    flex-wrap: wrap;
    align-items: center;
  }
  .actions {
    margin-top: 12px;
  }
  textarea {
    width: 100%;
    resize: vertical;
  }
</style>
