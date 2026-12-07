<script lang="ts">
  import Panel from '../ui/Panel.svelte';
  import { useHud } from '../ctx';
  import { safeText } from '../format/text';
  import { onMount } from 'svelte';
  import { known } from './data';
  import { systemLabels, voiceBadge, writesLabel, type HostMachine } from './hostview';
  import { hostMachine } from '../state/hostprofile';

  let { collapsible = false }: { collapsible?: boolean } = $props();
  const { store } = useHud();
  const host = $derived(store.host);
  const gpu = $derived(host?.llm.gpu);
  const asleep = $derived(known(host?.llm.power, ['asleep', 'waking', 'up', 'unknown'] as const, 'unknown') === 'asleep');
  const voice = $derived(voiceBadge(host));
  const writes = $derived(writesLabel(host?.pi));
  let machine = $state<HostMachine>('pi');
  const labels = $derived(systemLabels(machine));
  onMount(() => {
    void hostMachine().then((m) => (machine = m));
  });
</script>

<Panel
  id="system"
  title="System"
  {collapsible}
  collapsed={collapsible}
  status={host?.pi.throttled ? '▲ THROTTLED' : ''}
  statusTone="warn"
  statusTitle={host?.pi.throttled ? 'The Pi is thermally or power throttling; expect slower responses until it cools.' : ''}
>
  {#if host}
    <h3 class="sub">{labels.heading}</h3>
    <dl class="kv">
      <dt><label for="m-cpu">CPU</label></dt>
      <dd>{Math.round(host.pi.cpu_pct)}%</dd>
    </dl>
    <meter id="m-cpu" min="0" max="100" low="70" high="90" optimum="10" value={host.pi.cpu_pct}>{host.pi.cpu_pct}%</meter>
    <dl class="kv">
      <dt><label for="m-ram">RAM</label></dt>
      <dd>{Math.round(host.pi.ram_pct)}%</dd>
    </dl>
    <meter id="m-ram" min="0" max="100" low="70" high="90" optimum="10" value={host.pi.ram_pct}>{host.pi.ram_pct}%</meter>
    <dl class="kv">
      <dt>Temp</dt>
      <dd class:neg={host.pi.temp_c > 75}>{host.pi.temp_c.toFixed(0)}°C{host.pi.temp_c > 75 ? ' ▲' : ''}</dd>
      {#if labels.budgetMb !== null}
        <dt><label for="m-disk">{writes}</label></dt>
        <dd>{host.pi.disk_write_mb_24h.toFixed(0)} / {labels.budgetMb} MB</dd>
      {:else}
        <dt>{writes}</dt>
        <dd>{host.pi.disk_write_mb_24h.toFixed(0)} MB</dd>
      {/if}
    </dl>
    {#if labels.budgetMb !== null}
      <meter id="m-disk" min="0" max={labels.budgetMb} low={labels.budgetMb * 0.7} high={labels.budgetMb * 0.9} optimum="10" value={Math.min(host.pi.disk_write_mb_24h, labels.budgetMb)}>{host.pi.disk_write_mb_24h} MB</meter>
    {/if}

    <h3 class="sub">GPU (core host)</h3>
    {#if gpu}
      <dl class="kv">
        <dt>Util</dt>
        <dd>{Math.round(gpu.util_pct)}%</dd>
        <dt>VRAM</dt>
        <dd>{gpu.vram_used_mb} / {gpu.vram_total_mb} MB</dd>
        <dt>Temp</dt>
        <dd>{gpu.temp_c.toFixed(0)}°C</dd>
        {#if host.llm.model_loaded}<dt>Model</dt><dd class="truncate">{safeText(host.llm.model_loaded, 100)}</dd>{/if}
      </dl>
    {:else}
      <p class="empty">{asleep ? '— asleep —' : '— no GPU data —'}</p>
    {/if}

    <p class="voice"><span class="chip" data-tone={voice.tone} title={voice.tip}><span aria-hidden="true">{voice.glyph}</span> {voice.text}</span></p>
  {:else}
    <p class="empty">Waiting for host status.</p>
  {/if}
</Panel>

<style>
  h3 {
    margin: 6px 0 2px;
    font-weight: 500;
    letter-spacing: 0.1em;
    text-transform: uppercase;
  }
  .voice {
    margin: 8px 0 0;
  }
  .voice .chip {
    white-space: normal;
  }
</style>
