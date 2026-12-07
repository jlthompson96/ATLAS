<script lang="ts">
  import { useHud } from '../ctx';
  import { formatCountdown, safeText } from '../format/text';
  import type { PortfolioPreview } from '../generated/events';
  import Modal from '../ui/Modal.svelte';
  import PinDialog from '../ui/PinDialog.svelte';

  /** The portfolio CSV import's confirmation step (PLAN.md §2.16): what would change, then Save (PIN) or Discard. */
  let { preview }: { preview: PortfolioPreview } = $props();

  const { store, ticker } = useHud();

  let step = $state<'review' | 'pin'>('review');
  let busy = $state(false);
  let error = $state('');

  const remaining = $derived(preview.expires_at - store.toServer(ticker.now));
  const expired = $derived(remaining <= 0);
  const added = $derived(preview.changes.filter((c) => c.before === null).length);
  const removed = $derived(preview.changes.filter((c) => c.after === null).length);
  // events.v1 1.7.0: the lists stop at 300 changes and 50 skipped rows; the totals say how many there really are.
  const changesTotal = $derived(Math.max(preview.changes_total ?? 0, preview.changes.length));
  const skippedTotal = $derived(Math.max(preview.skipped_total ?? 0, preview.skipped.length));
  const moreChanges = $derived(changesTotal - preview.changes.length);
  const moreSkipped = $derived(skippedTotal - preview.skipped.length);

  function quantity(q: string | null): string {
    return q === null ? '—' : safeText(q, 24);
  }

  async function save(): Promise<void> {
    if (busy) return;
    busy = true;
    error = '';
    const r = await store.decideImport('save');
    busy = false;
    if (!r.ok) {
      error = r.message;
      if (r.code === 'STEP_UP_REQUIRED') step = 'pin';
    }
  }

  function begin(): void {
    error = '';
    if (store.stepUpValid) void save();
    else step = 'pin';
  }

  async function discard(): Promise<void> {
    await store.decideImport('discard');
  }
</script>

{#if step === 'pin'}
  <PinDialog
    title="PIN to save the import"
    ongranted={() => {
      step = 'review';
      void save();
    }}
    oncancel={() => (step = 'review')}
  />
{:else}
  <Modal id="import" title="Import positions" onclose={discard} wide>
    <div class="head">
      <span
        class="chip"
        data-tone="muted"
        title="What this Fidelity export contains. Nothing is saved until you Confirm with your PIN."
      >
        {preview.accounts} account{preview.accounts === 1 ? '' : 's'} · {preview.positions} positions
      </span>
      {#if preview.export_date}
        <span class="chip" data-tone="muted" title="Export date from the CSV header.">EXPORT {preview.export_date}</span>
      {/if}
      <span
        class="chip"
        data-tone={expired ? 'danger' : 'muted'}
        title={expired
          ? 'This preview expired. Drop the CSV again to import.'
          : 'Time left to confirm or discard this import preview.'}
      >
        {expired ? '✗ EXPIRED' : `◔ ${formatCountdown(remaining)}`}
      </span>
    </div>

    {#if preview.changes.length}
      <p class="sub">
        {changesTotal} change{changesTotal === 1 ? '' : 's'}{!moreChanges && added ? ` · ${added} new` : ''}{!moreChanges && removed ? ` · ${removed} gone` : ''}
        · {preview.unchanged} unchanged. Quantities:
      </p>
      <table>
        <thead><tr><th scope="col">Account</th><th scope="col">Symbol</th><th scope="col">Now</th><th scope="col">After</th></tr></thead>
        <tbody>
          {#each preview.changes as c, i (i)}
            <tr class:new={c.before === null} class:gone={c.after === null}>
              <td class="mono">{safeText(c.account, 8)}</td>
              <td class="mono">{safeText(c.symbol, 12)}</td>
              <td class="mono num">{quantity(c.before)}</td>
              <td class="mono num">{quantity(c.after)}</td>
            </tr>
          {/each}
        </tbody>
      </table>
      {#if moreChanges}<p class="sub more">…and {moreChanges} more change{moreChanges === 1 ? '' : 's'} not listed here.</p>{/if}
    {:else}
      <p class="sub">No quantities change ({preview.unchanged} positions). Saving still updates prices and cost basis from the file.</p>
    {/if}

    {#if preview.skipped.length}
      <details>
        <summary class="sub">{skippedTotal} row{skippedTotal === 1 ? '' : 's'} left out</summary>
        <ul class="skipped">
          {#each preview.skipped as s, i (i)}
            <li><span class="mono untrusted">{safeText(s.what, 40)}</span>: {safeText(s.why, 200)}</li>
          {/each}
        </ul>
        {#if moreSkipped}<p class="sub more">…and {moreSkipped} more not listed here.</p>{/if}
      </details>
    {/if}

    <p class="note">Your alert rules stay as they are. Nothing is saved until you press Save and enter your PIN.</p>
    {#if error}<p class="err" role="alert">{error}</p>{/if}

    <div class="actions">
      <button class="btn" type="button" onclick={discard}>Discard</button>
      <button class="btn primary" type="button" disabled={busy || expired} onclick={begin}>{busy ? 'Saving…' : 'Save'}</button>
    </div>
  </Modal>
{/if}

<style>
  .head {
    display: flex;
    flex-wrap: wrap;
    gap: 6px;
    margin-bottom: 8px;
  }
  .sub,
  .note {
    margin: 6px 0;
  }
  .more {
    color: var(--warn);
  }
  .note {
    font-size: 0.85rem;
    color: var(--muted);
  }
  table {
    width: 100%;
    border-collapse: collapse;
    font-size: 0.9rem;
  }
  th,
  td {
    text-align: left;
    padding: 3px 6px;
    border-bottom: 1px solid var(--line-dim);
  }
  .num {
    text-align: right;
  }
  tr.new td {
    color: var(--ok);
  }
  tr.gone td {
    color: var(--danger);
  }
  .skipped {
    margin: 4px 0 0;
    padding-left: 18px;
    font-size: 0.85rem;
  }
  .err {
    margin: 6px 0 0;
    color: var(--danger);
    font-size: 0.85rem;
  }
  .actions {
    display: flex;
    justify-content: flex-end;
    gap: 8px;
    margin-top: 10px;
  }
</style>
