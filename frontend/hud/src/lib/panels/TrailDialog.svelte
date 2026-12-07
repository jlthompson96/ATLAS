<script lang="ts">
  import { useHud } from '../ctx';
  import { safeText } from '../format/text';
  import Modal from '../ui/Modal.svelte';
  import { trailLine, trailOffset } from './trail';

  /**
   * The research trail of one task (events.v1 1.12.0): every step it took, in order. Asked for when opened, and again
   * after each `task.progress` while the task is active. Addresses are plain text with a Copy button, never links.
   */
  let { taskId, onclose }: { taskId: string; onclose: () => void } = $props();
  const { store } = useHud();

  const task = $derived(store.tasks.find((t) => t.task_id === taskId));
  const trail = $derived(store.trails[taskId]);
  const title = $derived(task && !task.redacted ? safeText(task.title, 120) : 'Research task');
  const active = $derived(task ? ['queued', 'running', 'blocked'].includes(task.status) : false);
  const t0 = $derived(trail?.entries[0]?.at ?? 0);
  let error = $state('');
  let copied = $state<number | null>(null);

  // Ask on open, then whenever the task moves (its step or status changes). A finished task stops moving, so the
  // last ask is the one that brings its final entry.
  let asked = '';
  $effect(() => {
    const key = `${task?.status ?? ''}:${task?.step ?? ''}`;
    if (key === asked) return;
    asked = key;
    void store.loadTrail(taskId).then((r) => {
      error = r.ok ? '' : r.message;
    });
  });

  // Privacy mode drops the trail and closes the dialog: someone else may be looking.
  $effect(() => {
    if (store.privacy.on) onclose();
  });

  async function copy(url: string, i: number): Promise<void> {
    try {
      await navigator.clipboard.writeText(url);
      copied = i;
      setTimeout(() => {
        if (copied === i) copied = null;
      }, 1500);
    } catch {
      error = 'Copying needs a secure connection and clipboard permission.';
    }
  }
</script>

<Modal id="trail" title="Research trail" {onclose} wide>
  <p class="sub"><span class="untrusted">{title}</span>{#if task} · {task.status}{/if}{#if active} · updating{/if}</p>
  {#if error}
    <p class="note" role="alert">{error}</p>
  {/if}
  {#if !trail}
    {#if !error}<p class="hint">Loading the trail…</p>{/if}
  {:else if trail.entries.length === 0}
    <p class="hint">Nothing recorded for this task.</p>
  {:else}
    <ol class="trail">
      {#each trail.entries as e, i (i)}
        {@const line = trailLine(e)}
        <li data-tone={line.tone}>
          <span class="mono when">{trailOffset(e.at, t0)}</span>
          <span class="what">{line.label}</span>
          <span class="detail">
            {#if line.url}
              <span class="mono untrusted url">{line.url}</span>
              <button class="btn small copy" type="button" onclick={() => copy(line.url ?? '', i)} aria-label={`Copy address: ${line.url}`}>
                {copied === i ? 'Copied' : 'Copy'}
              </button>
            {/if}
            {#if line.detail}<span>{line.detail}</span>{/if}
          </span>
        </li>
      {/each}
    </ol>
    {#if trail.truncated}
      <p class="hint">This task took more than 200 steps: the first 199 and the last are shown.</p>
    {/if}
  {/if}
  <div class="actions">
    <button class="btn" type="button" onclick={onclose}>Close</button>
  </div>
</Modal>

<style>
  .sub,
  .note,
  .hint {
    margin: 4px 0;
  }
  .note {
    color: var(--warn);
  }
  .hint {
    color: var(--muted);
    font-size: 0.85rem;
  }
  .trail {
    list-style: none;
    margin: 8px 0 0;
    padding: 0;
    max-height: 65vh;
    overflow: auto;
    font-size: 0.85rem;
  }
  .trail li {
    display: grid;
    grid-template-columns: 6.5em 7.5em 1fr;
    gap: 2px 10px;
    padding: 3px 0;
    border-bottom: 1px solid var(--line-dim);
  }
  .when {
    color: var(--muted);
    text-align: right;
  }
  li[data-tone='ok'] .what {
    color: var(--ok);
  }
  li[data-tone='warn'] .what {
    color: var(--warn);
  }
  li[data-tone='danger'] .what {
    color: var(--danger);
  }
  li[data-tone='muted'] .what {
    color: var(--muted);
  }
  .detail {
    display: flex;
    flex-wrap: wrap;
    gap: 2px 8px;
    align-items: baseline;
    min-width: 0;
  }
  .url {
    overflow-wrap: anywhere;
  }
  .copy {
    padding: 0 6px;
  }
  .actions {
    display: flex;
    justify-content: flex-end;
    margin-top: 10px;
  }
</style>
