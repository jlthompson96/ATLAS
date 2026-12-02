<script lang="ts">
  import Panel from '../ui/Panel.svelte';
  import ImportDialog from './ImportDialog.svelte';
  import Sparkline from '../ui/Sparkline.svelte';
  import HoldingsDialog from './HoldingsDialog.svelte';
  import AlertRules from './AlertRules.svelte';
  import { useHud } from '../ctx';
  import { decimalSign, formatClock, formatDecimal, formatPct, safeText, trendGlyph } from '../format/text';
  import { portfolioUnlocked, typed, type MarketsPanel, type PortfolioPanel } from './data';
  import { MAX_IMPORT_FILE_BYTES } from '../state/hud.svelte';

  let { collapsible = false }: { collapsible?: boolean } = $props();
  const { store } = useHud();
  const p = $derived(typed(store.panels.portfolio) as PortfolioPanel | undefined);

  let passphrase = $state('');
  let busy = $state(false);
  let error = $state('');
  let refreshing = $state(false);
  let refreshError = $state('');
  const markets = $derived(typed(store.panels.markets) as MarketsPanel | undefined);
  const creditsLeft = $derived(
    markets?.data.credits
      ? Math.max(0, markets.data.credits.limit_today - markets.data.credits.used_today)
      : null
  );
  const canRefresh = $derived(
    store.canRefreshMarkets && !store.privacy.on && (creditsLeft === null || creditsLeft > 0)
  );

  async function unlock(e: SubmitEvent): Promise<void> {
    e.preventDefault();
    if (!passphrase || busy) return;
    busy = true;
    error = '';
    const r = await store.unlockPortfolio(passphrase);
    busy = false;
    passphrase = ''; // never kept around after sending
    if (!r.ok) error = r.message;
  }

  async function refreshPrices(): Promise<void> {
    if (refreshing || !canRefresh) return;
    refreshing = true;
    refreshError = '';
    const r = await store.refreshMarkets();
    refreshing = false;
    if (!r.ok) refreshError = r.message;
  }

  // --- CSV import (events.v1 1.4.0): the file is read here and sent over the WebSocket; never stored. ---
  let showAll = $state(false);
  let importing = $state(false);
  let importError = $state('');
  let dragging = $state(false);
  let picker = $state<HTMLInputElement | null>(null);
  const canImport = $derived(!!p && !p.redacted && !p.data.locked && store.canUnlock && !store.privacy.on);

  async function importFile(file: File | undefined): Promise<void> {
    if (!file || importing || !canImport) return;
    importError = '';
    if (file.size > MAX_IMPORT_FILE_BYTES) {
      importError = 'That file is too large for a positions export.'; // never read into memory
      return;
    }
    importing = true;
    try {
      const r = await store.importPortfolio(await file.text());
      if (!r.ok) importError = r.message;
    } catch {
      importError = "That file couldn't be read.";
    } finally {
      importing = false;
      if (picker) picker.value = ''; // the same file can be picked again
    }
  }

  function onDrop(e: DragEvent): void {
    e.preventDefault();
    dragging = false;
    void importFile(e.dataTransfer?.files[0]);
  }

  function onDragOver(e: DragEvent): void {
    if (!canImport) return;
    e.preventDefault();
    dragging = true;
  }
</script>

<Panel
  id="portfolio"
  title="Portfolio"
  sensitivity="secret"
  exposed={!!p && !p.redacted && !p.data.locked}
  status={p ? (p.data.locked ? '✗ LOCKED' : '● UNLOCKED') : ''}
  statusTone={p && !p.data.locked ? 'ok' : 'muted'}
  staleSince={p?.update.stale_since}
  {collapsible}
  collapsed={collapsible}
>
  {#if !p}
    <p class="empty">No portfolio yet.</p>
    {#if store.canUnlock}
      <p class="sub">
        Create it once in your terminal (that's where you choose its passphrase):
        <code>python -m atlas.integrations.market.portfolio init</code>. Then unlock it here and drop in your Fidelity
        positions CSV.
      </p>
    {/if}
  {:else if p.data.locked}
    <p class="empty">Locked until you enter the passphrase. Market data keeps updating. Unlock to import a CSV.</p>
    {#if store.canUnlock && !p.redacted}
      <form onsubmit={unlock} class="unlock">
        <label class="sub" for="pf-pass">Portfolio passphrase</label>
        <div class="row">
          <input id="pf-pass" class="input grow" type="password" autocomplete="off" autocapitalize="off" spellcheck="false" bind:value={passphrase} />
          <button class="btn primary" type="submit" disabled={busy || !passphrase}>Unlock</button>
        </div>
        {#if error}<p class="err" role="alert">{error}</p>{/if}
      </form>
    {:else if !store.canUnlock}
      <p class="sub">This device can't unlock the portfolio. Use a remote device.</p>
    {/if}
  {:else if p.redacted}
    {@const pct = (p.data as { day_change_pct: number }).day_change_pct}
    <p class="big mono" class:pos={pct > 0} class:neg={pct < 0}><span aria-hidden="true">{trendGlyph(Math.sign(pct))}</span> {formatPct(pct)} today</p>
    <p class="empty">Amounts hidden in privacy mode.</p>
  {:else if portfolioUnlocked(p.data)}
    {@const d = p.data}
    {@const ds = decimalSign(d.day_change)}
    <div class="valrow">
      <p class="value mono"><span class="sub">USD</span> {formatDecimal(d.total_value)}</p>
      {#if d.history?.length}
        <Sparkline values={[...d.history.slice(-30).map((h) => Number(h.value)), Number(d.total_value)]} label="Value, last 30 closes and now" width={96} height={26} />
      {/if}
    </div>
    <p class="mono day" class:pos={ds > 0} class:neg={ds < 0}>
      <span aria-hidden="true">{trendGlyph(ds)}</span>
      {ds > 0 ? '+' : ''}{formatDecimal(d.day_change)} ({formatPct(d.day_change_pct)}) today
    </p>
    {#if d.total_gain !== undefined}
      {@const gs = decimalSign(d.total_gain)}
      <p class="mono sub" class:pos={gs > 0} class:neg={gs < 0}>
        Total gain {gs > 0 ? '+' : ''}{formatDecimal(d.total_gain)}{d.total_gain_pct !== undefined ? ` (${formatPct(d.total_gain_pct)})` : ''}
      </p>
    {/if}
    <p class="sub">As of {formatClock(d.as_of)}{d.nav_as_of ? ` · fund NAV as of ${d.nav_as_of}` : ''}</p>
    <div class="row refresh">
      <button class="btn" type="button" disabled={refreshing || !canRefresh} onclick={refreshPrices}>
        {refreshing ? 'Refreshing…' : 'Refresh prices'}
      </button>
      {#if creditsLeft !== null}
        <span class="sub">{creditsLeft} credit{creditsLeft === 1 ? '' : 's'} left today</span>
      {/if}
    </div>
    {#if refreshError}<p class="err" role="alert">{refreshError}</p>{/if}
    {#if d.holdings?.length}
      {@const waiting = d.holdings.filter((h) => h.kind === 'equity' && h.priced !== 'live').length}
      {#if waiting}<p class="sub warn">{waiting} not priced live yet: gain and day change update at the next market round.</p>{/if}
      <button class="btn" type="button" onclick={() => (showAll = true)}>View all {d.holdings.length} holdings</button>
    {/if}
    {#if d.top_movers.length}
      <h3 class="sub">Top movers</h3>
      <ul class="list">
        {#each d.top_movers as m (m.symbol)}
          {@const s = m.change_pct > 0 ? 1 : m.change_pct < 0 ? -1 : 0}
          {@const shares = d.holdings?.find((h) => h.symbol === m.symbol)?.quantity}
          <li class="row">
            <span class="mono">{m.symbol}</span>
            <span class="sub mono"
              >{m.weight_pct !== undefined ? `${m.weight_pct.toFixed(1)}%` : ''}{shares !== undefined
                ? ` · ${formatDecimal(shares, 0)} sh`
                : m.value
                  ? ` · ${formatDecimal(m.value)}`
                  : ''}</span
            >
            <span class="mono" class:pos={s > 0} class:neg={s < 0}><span aria-hidden="true">{trendGlyph(s)}</span> {formatPct(m.change_pct)}</span>
          </li>
        {/each}
      </ul>
    {/if}
    {#if canImport}
      <!-- svelte-ignore a11y_no_static_element_interactions -->
      <div class="drop" class:dragging ondragover={onDragOver} ondragleave={() => (dragging = false)} ondrop={onDrop}>
        <button class="btn" type="button" disabled={importing} onclick={() => picker?.click()}>{importing ? 'Reading…' : 'Import CSV…'}</button>
        <span class="sub">or drop a Fidelity Positions export here</span>
        <input bind:this={picker} class="hidden" type="file" accept=".csv,text/csv" tabindex="-1" aria-label="Fidelity positions CSV file" onchange={(e) => importFile(e.currentTarget.files?.[0])} />
      </div>
      {#if importError}<p class="err" role="alert">{importError}</p>{/if}
    {/if}
    {#if d.alerts?.length}
      <ul class="list alerts" aria-label="Portfolio alerts">
        {#each d.alerts as a (a.alert_id)}
          <li><span class="flag"><span aria-hidden="true">▲</span> {a.symbol}</span> {safeText(a.message, 120)}</li>
        {/each}
      </ul>
    {/if}
    {#if d.alert_rules}
      <AlertRules rules={d.alert_rules} editable={canImport} />
    {/if}
  {/if}
</Panel>

{#if showAll && p && !p.redacted && portfolioUnlocked(p.data) && p.data.holdings?.length}
  <HoldingsDialog data={p.data} onclose={() => (showAll = false)} />
{/if}

{#if store.importPreview && canImport}
  <ImportDialog preview={store.importPreview} />
{/if}

<style>
  .unlock {
    margin-top: 8px;
    display: grid;
    gap: 4px;
  }
  .err {
    margin: 2px 0 0;
    color: var(--danger);
    font-size: 0.82rem;
  }
  .value {
    margin: 0;
    font-size: 1.5rem;
  }
  .day,
  .big {
    margin: 0 0 2px;
  }
  .big {
    font-size: 1.4rem;
  }
  h3 {
    margin: 8px 0 2px;
    font-weight: 500;
    letter-spacing: 0.1em;
    text-transform: uppercase;
  }
  .alerts {
    margin-top: 6px;
    font-size: 0.82rem;
  }
  .drop {
    margin-top: 8px;
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 8px;
    padding: 6px;
    border: 1px dashed var(--line-dim);
    border-radius: 4px;
  }
  .drop.dragging {
    border-color: var(--accent);
  }
  .hidden {
    display: none;
  }
  .warn {
    color: var(--warn);
  }
  .valrow {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 8px;
  }
  .refresh {
    margin: 6px 0;
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 8px;
  }
</style>
