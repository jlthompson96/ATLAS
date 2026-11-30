<script lang="ts">
  import { formatDecimal, formatPct } from '../format/text';

  type Point = { date: string; value: string; cost_basis?: string };

  /**
   * The portfolio's value at each close (events.v1 1.6.0), plus today's live value. Numbers are converted only to
   * draw the line and to compute the change shown for the range; the labels use the exact strings.
   */
  let { history, today }: { history: readonly Point[]; today?: Point } = $props();

  const RANGES = [
    { key: '1M', days: 31 },
    { key: '3M', days: 92 },
    { key: '1Y', days: 366 },
    { key: 'All', days: Infinity }
  ] as const;
  let range = $state<(typeof RANGES)[number]['key']>('3M');

  const W = 640;
  const H = 160;

  const points = $derived.by(() => {
    const all = today && (history.length === 0 || (history.at(-1)?.date ?? '') < today.date) ? [...history, today] : [...history];
    const days = RANGES.find((r) => r.key === range)?.days ?? Infinity;
    if (!all.length || days === Infinity) return all;
    const last = Date.parse(all[all.length - 1]?.date ?? '');
    return all.filter((p) => last - Date.parse(p.date) <= days * 86_400_000);
  });

  const geometry = $derived.by(() => {
    const v = points.map((p) => Number(p.value));
    if (v.length < 2) return null;
    const min = Math.min(...v);
    const max = Math.max(...v);
    const span = max - min || 1;
    const xy = v.map((n, i) => [(i / (v.length - 1)) * (W - 4) + 2, H - 4 - ((n - min) / span) * (H - 8)] as const);
    return { line: xy.map(([x, y]) => `${x.toFixed(1)},${y.toFixed(1)}`).join(' '), min, max };
  });

  const change = $derived.by(() => {
    const first = points[0];
    const last = points[points.length - 1];
    if (!first || !last || points.length < 2) return null;
    const a = Number(first.value);
    const b = Number(last.value);
    return { abs: b - a, pct: a > 0 ? ((b - a) / a) * 100 : 0, from: first.date };
  });
</script>

<section class="chart" aria-label="Portfolio value over time">
  <div class="bar">
    <div class="ranges" role="group" aria-label="Range">
      {#each RANGES as r (r.key)}
        <button type="button" class="btn small" class:on={range === r.key} aria-pressed={range === r.key} onclick={() => (range = r.key)}>{r.key}</button>
      {/each}
    </div>
    {#if change}
      <span class="mono" class:pos={change.abs > 0} class:neg={change.abs < 0}>
        {change.abs >= 0 ? '+' : '−'}{formatDecimal(Math.abs(change.abs).toFixed(2))} ({formatPct(change.pct)}) since {change.from}
      </span>
    {/if}
  </div>
  {#if geometry}
    <svg viewBox={`0 0 ${W} ${H}`} preserveAspectRatio="none" role="img" aria-label={`Value from ${points[0]?.date} to ${points.at(-1)?.date}`}>
      <polyline points={geometry.line} fill="none" stroke="currentColor" stroke-width="1.5" vector-effect="non-scaling-stroke" class:pos={(change?.abs ?? 0) >= 0} class:neg={(change?.abs ?? 0) < 0} />
    </svg>
    <div class="axis mono sub">
      <span>{points[0]?.date}</span>
      <span>low {formatDecimal(geometry.min.toFixed(2))} · high {formatDecimal(geometry.max.toFixed(2))}</span>
      <span>{points.at(-1)?.date}</span>
    </div>
  {:else}
    <p class="sub">The value line starts after the portfolio has been unlocked at a market close or two (one point per trading day).</p>
  {/if}
</section>

<style>
  .chart {
    margin: 8px 0;
  }
  .bar {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    justify-content: space-between;
    gap: 8px;
    margin-bottom: 4px;
  }
  .ranges {
    display: flex;
    gap: 4px;
  }
  .small {
    padding: 2px 8px;
    font-size: 0.8rem;
  }
  .on {
    border-color: var(--accent);
    color: var(--accent);
  }
  svg {
    display: block;
    width: 100%;
    height: 160px;
    color: var(--muted);
  }
  .axis {
    display: flex;
    justify-content: space-between;
    font-size: 0.75rem;
  }
  .sub {
    margin: 4px 0;
  }
</style>
