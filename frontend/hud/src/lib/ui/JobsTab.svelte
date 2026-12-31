<script lang="ts">
  import { onMount } from 'svelte';
  import { useHud } from '../ctx';
  import type { Job } from '../generated/events';
  import { missedRun, repeats } from '../format/repeat';
  import { safeText } from '../format/text';
  import PinDialog from './PinDialog.svelte';

  /**
   * Settings → Jobs (events.v1 1.21.0): pending, active, paused and done jobs.
   * Approve, edit and delete need the PIN. Pause and reject do not. Remote devices only.
   * List, approve and edit are refused in privacy mode. Job text is plain text.
   */
  const { store } = useHud();

  let busy = $state(false);
  let note = $state('');
  let editing = $state<string | null>(null);
  let draftPrompt = $state('');
  let pinAction = $state<'approve' | 'edit' | 'delete' | null>(null);
  let pinId = $state<string | null>(null);

  const listed = $derived(store.jobs);
  const jobs = $derived(listed?.jobs ?? []);
  const pending = $derived(jobs.filter((j) => j.status === 'pending'));
  const active = $derived(jobs.filter((j) => j.status === 'active'));
  const paused = $derived(jobs.filter((j) => j.status === 'paused'));
  const done = $derived(jobs.filter((j) => j.status === 'done'));

  onMount(() => {
    if (!store.privacy.on) void refresh();
  });

  async function refresh(): Promise<void> {
    note = '';
    const r = await store.listJobs();
    if (!r.ok) note = r.message;
  }

  async function run(work: () => Promise<{ ok: boolean; message: string }>): Promise<void> {
    busy = true;
    note = '';
    const r = await work();
    busy = false;
    if (!r.ok) note = r.message;
    else if (!store.privacy.on) await store.listJobs();
  }

  function startPin(action: 'approve' | 'edit' | 'delete', id: string): void {
    pinAction = action;
    pinId = id;
    note = '';
  }

  async function finishPin(): Promise<void> {
    const action = pinAction;
    const id = pinId;
    pinAction = null;
    pinId = null;
    if (!action || !id) return;
    if (action === 'approve') await run(() => store.approveJob(id));
    if (action === 'delete') await run(() => store.deleteJob(id));
    if (action === 'edit') {
      await run(() => store.editJob(id, { prompt: draftPrompt, title: draftPrompt.slice(0, 80) }));
      if (!note) editing = null;
    }
  }

  function startEdit(job: Job): void {
    editing = job.id;
    draftPrompt = job.prompt;
    note = '';
  }

  function when(job: Job): string {
    const stamp = new Date(job.next_run_at);
    return stamp.toLocaleString();
  }
</script>

{#if store.privacy.on}
  <p class="lead">Privacy mode is on. Leave it to see job text.</p>
  <p class="hint">Pause, reject and delete still work. Approve and edit need privacy mode off.</p>
  {#if store.jobCleanup && store.jobCleanup.length > 0}
    <ul class="rows" aria-label="Jobs to clean up">
      {#each store.jobCleanup as job (job.id)}
        <li class="row">
          <div class="meta">
            <span class="badge">{job.status}</span>
            <span>{job.id}</span>
          </div>
          <div class="row-actions">
            {#if job.status === 'pending'}
              <button class="btn" type="button" disabled={busy} onclick={() => void run(() => store.rejectJob(job.id))}>Reject</button>
            {/if}
            {#if job.status === 'active'}
              <button class="btn" type="button" disabled={busy} onclick={() => void run(() => store.pauseJob(job.id, true))}>Pause</button>
            {/if}
            {#if job.status === 'paused'}
              <button class="btn" type="button" disabled={busy} onclick={() => void run(() => store.pauseJob(job.id, false))}>Resume</button>
            {/if}
            <button class="btn danger" type="button" disabled={busy} onclick={() => startPin('delete', job.id)}>Delete…</button>
          </div>
        </li>
      {/each}
    </ul>
  {:else}
    <p class="hint">Open this tab before privacy mode to pause or delete jobs by id.</p>
  {/if}
{:else}
  <p class="lead">
    Reminders, briefings and stock news posts you asked for. Nothing runs until you approve it, and each news post asks again. Pause does not need the PIN.
  </p>
  <p class="hint">Say what and when in one sentence: “Remind me Friday to renew the registration”, “Every weekday at 8, give me a briefing”, “Every morning at 7, tell me the weather”, “Remind me every day at 9 to take my vitamins” or “Every weekday at 9, post news about AAPL and MSFT to Discord”.</p>

  {#if listed && jobs.length === 0}
    <p class="hint empty">No jobs yet.</p>
  {/if}

  {#snippet group(title: string, rows: Job[])}
    <h3 class="group">{title}</h3>
    {#if rows.length === 0}
      <p class="hint">None.</p>
    {:else}
      <ul class="rows" aria-label={title}>
        {#each rows as job (job.id)}
          <li class="row" class:draft={job.status === 'pending'} class:off={job.status === 'paused' || job.status === 'done'}>
            <div class="meta">
              <span class="badge">{job.status}</span>
              <span>{job.kind}</span>
              <span>{job.id}</span>
            </div>
            <p class="text">{safeText(job.prompt, 300)}</p>
            {#if job.tickers}<p class="hint">Tickers: {job.tickers.join(', ')}</p>{/if}
            <p class="hint">Runs {repeats(job)}. Next run: {when(job)}</p>
            {#if missedRun(job)}<p class="hint">{safeText(missedRun(job), 300)}</p>{/if}
            {#if editing === job.id}
              <textarea class="input" rows="3" bind:value={draftPrompt} maxlength="300"></textarea>
              <div class="row-actions">
                <button class="btn" type="button" onclick={() => (editing = null)}>Cancel</button>
                <button class="btn primary" type="button" disabled={busy} onclick={() => startPin('edit', job.id)}>Save…</button>
              </div>
            {:else}
              <div class="row-actions">
                {#if job.status === 'pending'}
                  <button class="btn" type="button" disabled={busy} onclick={() => void run(() => store.rejectJob(job.id))}>Reject</button>
                  <button class="btn primary" type="button" disabled={busy} onclick={() => startPin('approve', job.id)}>Approve…</button>
                {/if}
                {#if job.status === 'active'}
                  <button class="btn" type="button" disabled={busy} onclick={() => void run(() => store.pauseJob(job.id, true))}>Pause</button>
                {/if}
                {#if job.status === 'paused'}
                  <button class="btn" type="button" disabled={busy} onclick={() => void run(() => store.pauseJob(job.id, false))}>Resume</button>
                {/if}
                {#if job.status !== 'done'}
                  <button class="btn" type="button" disabled={busy} onclick={() => startEdit(job)}>Edit…</button>
                {/if}
                <button class="btn danger" type="button" disabled={busy} onclick={() => startPin('delete', job.id)}>Delete…</button>
              </div>
            {/if}
          </li>
        {/each}
      </ul>
    {/if}
  {/snippet}

  {@render group('Pending', pending)}
  {@render group('Active', active)}
  {@render group('Paused', paused)}
  {@render group('Done', done)}
  <div class="actions">
    <button class="btn" type="button" disabled={busy} onclick={() => void refresh()}>Refresh</button>
  </div>
{/if}

{#if note}<p class="hint" role="status">{note}</p>{/if}

{#if pinAction}
  <PinDialog
    title={pinAction === 'delete' ? 'PIN to delete a job' : pinAction === 'edit' ? 'PIN to edit a job' : 'PIN to approve a job'}
    hint="The PIN is checked by the Pi. Approving installs the job."
    ongranted={() => void finishPin()}
    oncancel={() => {
      pinAction = null;
      pinId = null;
    }}
  />
{/if}

<style>
  .lead {
    margin: 0 0 8px;
  }
  .hint {
    margin: 4px 0;
    font-size: 0.8rem;
    color: var(--muted);
  }
  .group {
    margin: 12px 0 0;
    font-size: 0.78rem;
    letter-spacing: 0.08em;
    text-transform: uppercase;
    color: var(--muted);
    font-weight: 600;
  }
  .rows {
    list-style: none;
    margin: 8px 0 0;
    padding: 0;
    display: grid;
    gap: 8px;
    max-height: 28vh;
    overflow-y: auto;
  }
  .row {
    border: 1px solid var(--line, rgba(120, 160, 190, 0.25));
    border-radius: 6px;
    padding: 8px 10px;
  }
  .row.draft {
    border-color: var(--warn, #e0a040);
  }
  .row.off {
    opacity: 0.75;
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
    margin-top: 8px;
  }
  textarea {
    width: 100%;
    resize: vertical;
  }
</style>
