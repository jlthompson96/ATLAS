<script lang="ts">
  import { useHud } from '../ctx';
  import { formatDecimal, safeText } from '../format/text';
  import type { AlertRuleKind, PortfolioData } from '../generated/events';

  /**
   * The portfolio's alert rules (events.v1 1.7.0, PLAN.md §2.16): the default for every holding and your own rules.
   * Changing them needs an unlocked portfolio on a device that may unlock it, outside privacy mode; no PIN (owner).
   */
  type Rules = NonNullable<Extract<PortfolioData, { locked: false }>['alert_rules']>;
  let { rules, editable }: { rules: Rules; editable: boolean } = $props();
  const { store } = useHud();

  let busy = $state(false);
  let error = $state('');
  let symbol = $state('');
  let kind = $state<AlertRuleKind>('move');
  let value = $state('');
  let defaultPct = $state('');

  const KIND_TEXT: Record<AlertRuleKind, string> = { move: 'moves ±', above: 'rises to', below: 'falls to' };

  function describe(k: AlertRuleKind, v: string): string {
    return k === 'move' ? `${KIND_TEXT[k]}${formatDecimal(v, 0)}% in a day` : `${KIND_TEXT[k]} ${formatDecimal(v)}`;
  }

  async function run(change: Parameters<typeof store.changeAlertRule>[0]): Promise<boolean> {
    if (busy) return false;
    busy = true;
    error = '';
    const r = await store.changeAlertRule(change);
    busy = false;
    if (!r.ok) error = r.message;
    return r.ok;
  }

  async function add(e: SubmitEvent): Promise<void> {
    e.preventDefault();
    const sym = symbol.trim().toUpperCase();
    if (await run({ change: 'add', symbol: sym, kind, value: value.trim() })) {
      symbol = '';
      value = '';
    }
  }

  async function setDefault(e: SubmitEvent): Promise<void> {
    e.preventDefault();
    if (await run({ change: 'default', move_pct: defaultPct.trim() })) defaultPct = '';
  }
</script>

<details class="rules">
  <summary class="sub">Alert rules ({rules.rules.length + (rules.move_pct === null ? 0 : 1)})</summary>
  <p class="sub line">
    Every holding:
    {#if rules.move_pct === null}<span class="off">off</span>{:else}<span class="mono">±{formatDecimal(rules.move_pct, 0)}% in a day</span>{/if}
  </p>
  {#if rules.rules.length}
    <ul class="list" aria-label="Your alert rules">
      {#each rules.rules as r (r.rule_id)}
        <li class="row">
          <span class="mono">{safeText(r.symbol, 12)}</span>
          <span class="sub grow">{describe(r.kind, r.value)}</span>
          {#if editable}
            <button class="btn small danger" type="button" disabled={busy} aria-label={`Remove the ${r.symbol} rule`} onclick={() => run({ change: 'remove', rule_id: r.rule_id })}>✕</button>
          {/if}
        </li>
      {/each}
    </ul>
  {/if}
  {#if editable}
    <form class="row add" onsubmit={add} aria-label="Add an alert rule">
      <input class="input sym" aria-label="Symbol" placeholder="NVDA" autocomplete="off" autocapitalize="characters" spellcheck="false" maxlength="12" bind:value={symbol} />
      <select class="input" aria-label="When" bind:value={kind}>
        <option value="move">moves ±%</option>
        <option value="above">rises to $</option>
        <option value="below">falls to $</option>
      </select>
      <input class="input num" aria-label={kind === 'move' ? 'Percent' : 'Price'} inputmode="decimal" placeholder={kind === 'move' ? '3' : '500'} maxlength="21" bind:value />
      <button class="btn small" type="submit" disabled={busy || !symbol.trim() || !value.trim()}>Add</button>
    </form>
    <form class="row add" onsubmit={setDefault} aria-label="Default for every holding">
      <input class="input num" aria-label="Default percent for every holding" inputmode="decimal" placeholder={rules.move_pct ?? '5'} maxlength="12" bind:value={defaultPct} />
      <button class="btn small" type="submit" disabled={busy || !defaultPct.trim()}>Set default %</button>
      {#if rules.move_pct !== null}
        <button class="btn small" type="button" disabled={busy} onclick={() => run({ change: 'default', move_pct: null })}>Turn default off</button>
      {/if}
    </form>
    {#if error}<p class="err" role="alert">{error}</p>{/if}
  {/if}
</details>

<style>
  .rules {
    margin-top: 6px;
  }
  .line {
    margin: 4px 0;
  }
  .off {
    color: var(--warn);
  }
  .add {
    margin-top: 6px;
    gap: 6px;
    flex-wrap: wrap;
  }
  .sym {
    width: 6.5em;
  }
  .num {
    width: 5.5em;
  }
  .grow {
    flex: 1;
  }
  .err {
    margin: 4px 0 0;
    color: var(--danger);
    font-size: 0.82rem;
  }
</style>
