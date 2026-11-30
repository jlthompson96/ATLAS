<script lang="ts">
  import { decimalSign, formatClock, formatDecimal, formatPct, safeText } from '../format/text';
  import type { PortfolioData } from '../generated/events';
  import Modal from '../ui/Modal.svelte';
  import ValueChart from './ValueChart.svelte';

  type Unlocked = Extract<PortfolioData, { locked: false }>;
  type Row = NonNullable<Unlocked['holdings']>[number];
  type Key = 'symbol' | 'quantity' | 'price' | 'value' | 'weight_pct' | 'day_change' | 'day_change_pct' | 'cost_basis' | 'gain' | 'gain_pct';

  /** Every holding (events.v1 1.5.0), sortable. Figures come from atlas-market (Decimal); nothing is summed here. */
  let { data, onclose }: { data: Unlocked; onclose: () => void } = $props();

  let sortKey = $state<Key>('value');
  let descending = $state(true);

  const COLUMNS: { key: Key; label: string; num: boolean }[] = [
    { key: 'symbol', label: 'Symbol', num: false },
    { key: 'quantity', label: 'Qty', num: true },
    { key: 'price', label: 'Price', num: true },
    { key: 'value', label: 'Value', num: true },
    { key: 'weight_pct', label: 'Weight', num: true },
    { key: 'day_change', label: 'Day $', num: true },
    { key: 'day_change_pct', label: 'Day %', num: true },
    { key: 'cost_basis', label: 'Cost', num: true },
    { key: 'gain', label: 'Gain $', num: true },
    { key: 'gain_pct', label: 'Gain %', num: true }
  ];

  function sortValue(r: Row, key: Key): number | string {
    const v = r[key];
    if (key === 'symbol') return r.symbol;
    if (v === undefined) return Number.NEGATIVE_INFINITY; // no basis: always last when descending
    return typeof v === 'number' ? v : Number(v); // only to order rows; display uses the exact strings
  }

  const rows = $derived.by(() => {
    const list = [...(data.holdings ?? [])];
    list.sort((a, b) => {
      const x = sortValue(a, sortKey);
      const y = sortValue(b, sortKey);
      const c = typeof x === 'string' || typeof y === 'string' ? String(x).localeCompare(String(y)) : x - y;
      return descending ? -c : c;
    });
    return list;
  });
  const ts = $derived(decimalSign(data.day_change));
  const gt = $derived(decimalSign(data.total_gain));
  const notLive = $derived((data.holdings ?? []).filter((r) => r.kind === 'equity' && r.priced !== 'live').length);

  /** The trading day of a timestamp, as atlas-market dates its history (US Eastern). */
  function easternDate(ms: number): string {
    return new Intl.DateTimeFormat('en-CA', { timeZone: 'America/New_York' }).format(ms);
  }

  function sortBy(key: Key): void {
    if (sortKey === key) descending = !descending;
    else {
      sortKey = key;
      descending = key !== 'symbol';
    }
  }

  function signed(v: string | undefined): string {
    if (v === undefined) return '—';
    const s = decimalSign(v);
    return `${s > 0 ? '+' : ''}${formatDecimal(v)}`;
  }

  function mark(r: Row): string {
    if (r.kind === 'cash') return '';
    if (r.kind === 'fund') return 'NAV';
    return r.priced === 'cost' ? 'at cost' : r.priced === 'export' ? 'export price' : '';
  }
</script>

<Modal id="holdings" title="All holdings" {onclose} xwide>
  <p class="sub">
    {data.holdings?.length ?? 0} positions · as of {formatClock(data.as_of)}{data.nav_as_of ? ` · fund NAV as of ${data.nav_as_of}` : ''}
  </p>
  <ValueChart history={data.history ?? []} today={{ date: easternDate(data.as_of), value: data.total_value }} />
  {#if notLive}
    <p class="note" role="note">
      {notLive} stock{notLive === 1 ? '' : 's'} not priced live yet (shown at cost or the export price, so gain and day change stay at 0); the next
      market update while the market is open prices them.
    </p>
  {/if}
  <div class="scroll">
    <table>
      <thead>
        <tr>
          {#each COLUMNS as c (c.key)}
            <th scope="col" class:num={c.num} aria-sort={sortKey === c.key ? (descending ? 'descending' : 'ascending') : 'none'}>
              <button type="button" class="sort" onclick={() => sortBy(c.key)}>
                {c.label}{sortKey === c.key ? (descending ? ' ▼' : ' ▲') : ''}
              </button>
            </th>
          {/each}
        </tr>
      </thead>
      <tbody>
        {#each rows as r (r.symbol)}
          {@const ds = decimalSign(r.day_change)}
          {@const gs = decimalSign(r.gain)}
          <tr>
            <th scope="row" class="mono">{safeText(r.symbol, 12)}{#if mark(r)}<span class="tag">{mark(r)}</span>{/if}</th>
            <td class="mono num">{formatDecimal(r.quantity, 0)}</td>
            <td class="mono num">{formatDecimal(r.price)}</td>
            <td class="mono num">{formatDecimal(r.value)}</td>
            <td class="mono num">{r.weight_pct.toFixed(1)}%</td>
            <td class="mono num" class:pos={ds > 0} class:neg={ds < 0}>{signed(r.day_change)}</td>
            <td class="mono num" class:pos={ds > 0} class:neg={ds < 0}>{formatPct(r.day_change_pct)}</td>
            <td class="mono num">{r.cost_basis === undefined ? '—' : formatDecimal(r.cost_basis)}</td>
            <td class="mono num" class:pos={gs > 0} class:neg={gs < 0}>{signed(r.gain)}</td>
            <td class="mono num" class:pos={gs > 0} class:neg={gs < 0}>{r.gain_pct === undefined ? '—' : formatPct(r.gain_pct)}</td>
          </tr>
        {/each}
      </tbody>
      <tfoot>
        <tr>
          <th scope="row">Total</th>
          <td></td>
          <td></td>
          <td class="mono num">{formatDecimal(data.total_value)}</td>
          <td class="mono num">100%</td>
          <td class="mono num" class:pos={ts > 0} class:neg={ts < 0}>{signed(data.day_change)}</td>
          <td class="mono num" class:pos={ts > 0} class:neg={ts < 0}>{formatPct(data.day_change_pct)}</td>
          <td></td>
          <td class="mono num" class:pos={gt > 0} class:neg={gt < 0}>{signed(data.total_gain)}</td>
          <td class="mono num" class:pos={gt > 0} class:neg={gt < 0}>{data.total_gain_pct === undefined ? '—' : formatPct(data.total_gain_pct)}</td>
        </tr>
      </tfoot>
    </table>
  </div>
  <div class="actions">
    <button class="btn" type="button" onclick={onclose}>Close</button>
  </div>
</Modal>

<style>
  .sub,
  .note {
    margin: 4px 0;
  }
  .note {
    font-size: 0.85rem;
    color: var(--warn);
  }
  .scroll {
    overflow: auto;
    max-height: 65vh;
    margin-top: 6px;
  }
  table {
    width: 100%;
    border-collapse: collapse;
    font-size: 0.85rem;
    white-space: nowrap;
  }
  th,
  td {
    text-align: left;
    padding: 4px 8px;
    border-bottom: 1px solid var(--line-dim);
  }
  thead th {
    position: sticky;
    top: 0;
    background: var(--panel-solid);
  }
  tfoot th,
  tfoot td {
    border-top: 1px solid var(--line);
    border-bottom: none;
    font-weight: 600;
  }
  .num {
    text-align: right;
  }
  .sort {
    all: unset;
    cursor: pointer;
    color: var(--muted);
    font-weight: 500;
  }
  .sort:focus-visible {
    outline: 1px solid var(--focus);
  }
  .tag {
    margin-left: 6px;
    font-size: 0.7rem;
    color: var(--muted);
    text-transform: uppercase;
    letter-spacing: 0.05em;
  }
  .actions {
    display: flex;
    justify-content: flex-end;
    margin-top: 10px;
  }
</style>
