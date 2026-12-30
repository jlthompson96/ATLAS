<script lang="ts">
  import { onMount } from 'svelte';
  import { useHud } from '../ctx';
  import { safeText } from '../format/text';
  import PinDialog from './PinDialog.svelte';

  /**
   * Settings → Health (events.v1 1.24.0): Pi, desktop, tunnel, LM Studio, jobs, Discord, incidents.
   * The kiosk sees a reduced snapshot. Changing alerts needs the PIN. Allowed in privacy mode.
   */
  const { store } = useHud();

  let busy = $state(false);
  let note = $state('');
  let pinOpen = $state(false);
  let pendingAlerts = $state<boolean | null>(null);

  const listed = $derived(store.health);
  const reduced = $derived(listed?.reduced === true);

  onMount(() => {
    void refresh();
  });

  async function refresh(): Promise<void> {
    note = '';
    busy = true;
    const r = await store.getHealth();
    busy = false;
    if (!r.ok) note = r.message;
  }

  function startAlerts(on: boolean): void {
    pendingAlerts = on;
    pinOpen = true;
    note = '';
  }

  async function finishPin(): Promise<void> {
    const next = pendingAlerts;
    pinOpen = false;
    pendingAlerts = null;
    if (next === null) return;
    busy = true;
    const r = await store.setHealthAlerts(next);
    busy = false;
    if (!r.ok) note = r.message;
    else await store.getHealth();
  }

  function when(at: number): string {
    return new Date(at).toLocaleString();
  }

  function uptime(seconds: number | undefined): string {
    if (seconds === undefined) return '—';
    const h = Math.floor(seconds / 3600);
    const m = Math.floor((seconds % 3600) / 60);
    return `${h} h ${m} min`;
  }
</script>

<p class="lead">Pi, desktop, tunnel, model, jobs and Discord at a glance. Checks never wake the desktop.</p>

{#if listed}
  <p class="overall" data-tone={listed.overall}>Overall: {listed.overall}</p>

  <h3>Pi</h3>
  <dl class="kv">
    <dt>Uptime</dt>
    <dd>{uptime(listed.pi.uptime_s)}</dd>
    <dt>CPU</dt>
    <dd>{Math.round(listed.pi.cpu_pct)}%</dd>
    <dt>Memory</dt>
    <dd>{Math.round(listed.pi.ram_pct)}%</dd>
    {#if listed.pi.temp_c !== undefined}
      <dt>Temp</dt>
      <dd>{listed.pi.temp_c.toFixed(0)}°C</dd>
    {/if}
    {#if listed.pi.disk_free_mb !== undefined && listed.pi.disk_total_mb !== undefined}
      <dt>Disk free</dt>
      <dd>{listed.pi.disk_free_mb.toFixed(0)} / {listed.pi.disk_total_mb.toFixed(0)} MB</dd>
    {/if}
  </dl>
  {#if !reduced && listed.pi.stores}
    <h3>Stores</h3>
    <ul class="rows" aria-label="Core store sizes">
      {#each listed.pi.stores as storeRow (storeRow.name)}
        <li>{safeText(storeRow.name, 64)} · {(storeRow.bytes / 1024).toFixed(1)} KiB</li>
      {/each}
    </ul>
  {/if}

  <h3>Desktop</h3>
  <dl class="kv">
    <dt>Power</dt>
    <dd>{listed.desktop.power}</dd>
    <dt>hostd</dt>
    <dd>{listed.desktop.hostd}</dd>
    <dt>Expected up</dt>
    <dd>{listed.desktop.expected_up ? 'yes' : 'no'}</dd>
  </dl>

  <h3>WireGuard</h3>
  <dl class="kv">
    <dt>Interface</dt>
    <dd>{listed.tunnel.interface}</dd>
  </dl>

  <h3>LM Studio</h3>
  <dl class="kv">
    <dt>Service</dt>
    <dd>{listed.llm.service}</dd>
    {#if listed.llm.model_loaded}
      <dt>Model</dt>
      <dd>{safeText(listed.llm.model_loaded, 100)}</dd>
    {/if}
    <dt>Latency</dt>
    <dd>
      {#if listed.llm.latency_samples > 0}
        p50 {listed.llm.latency_p50_ms ?? '—'} ms · p95 {listed.llm.latency_p95_ms ?? '—'} ms
        ({listed.llm.latency_samples} turns)
      {:else}
        no turns yet
      {/if}
    </dd>
  </dl>

  <h3>Jobs</h3>
  <dl class="kv">
    <dt>Failed</dt>
    <dd>{listed.jobs.failed_count}</dd>
    <dt>Given up</dt>
    <dd>{listed.jobs.given_up_count}</dd>
  </dl>
  {#if !reduced && listed.jobs.recent && listed.jobs.recent.length > 0}
    <ul class="rows" aria-label="Recent job failures">
      {#each listed.jobs.recent as job (job.id)}
        <li>{job.id} · {safeText(job.last_status, 32)}</li>
      {/each}
    </ul>
  {/if}

  <h3>Discord</h3>
  <dl class="kv">
    <dt>Configured</dt>
    <dd>{listed.discord.configured ? 'yes' : 'no'}</dd>
    {#if !reduced && listed.discord.owner_channel !== undefined}
      <dt>Owner channel</dt>
      <dd>{listed.discord.owner_channel ? 'yes' : 'no'}</dd>
    {/if}
  </dl>

  <h3>Incidents</h3>
  {#if listed.incidents.length === 0}
    <p class="hint">No recent incidents.</p>
  {:else}
    <ol class="rows" aria-label="Recent incidents">
      {#each listed.incidents as incident (incident.id)}
        <li>
          <span class="badge">{incident.kind}</span>
          <span>{when(incident.started_at)}</span>
          {#if incident.recovered_at}<span>recovered {when(incident.recovered_at)}</span>{/if}
          {#if incident.message}<p class="hint">{safeText(incident.message, 200)}</p>{/if}
        </li>
      {/each}
    </ol>
  {/if}

  {#if store.canChangeHealthSettings && listed.settings}
    <h3>Alerts</h3>
    <p class="hint">
      Discord DMs when something breaks, and again when it recovers. Informational only.
      {listed.settings.discord_configured ? '' : ' Discord is not configured, so nothing is sent.'}
    </p>
    <label class="check" for="health-alerts">
      <input
        id="health-alerts"
        type="checkbox"
        checked={listed.settings.alerts_enabled}
        disabled={busy}
        onchange={(e) => startAlerts((e.currentTarget as HTMLInputElement).checked)}
      />
      Send Discord health alerts
    </label>
  {/if}
{:else}
  <p class="hint">Waiting for the health snapshot.</p>
{/if}

{#if note}<p class="hint" role="status">{note}</p>{/if}

<div class="actions">
  <button class="btn" type="button" disabled={busy} onclick={() => void refresh()}>Refresh</button>
</div>

{#if pinOpen}
  <PinDialog
    title="PIN to change health alerts"
    hint="Your PIN is checked by the Pi. Alerts never perform actions."
    ongranted={() => void finishPin()}
    oncancel={() => {
      pinOpen = false;
      pendingAlerts = null;
    }}
  />
{/if}

<style>
  .lead {
    margin: 0 0 8px;
  }
  h3 {
    margin: 12px 0 4px;
    font-weight: 500;
    letter-spacing: 0.08em;
    text-transform: uppercase;
    font-size: 0.78rem;
  }
  .overall[data-tone='ok'] {
    color: var(--ok, #6c6);
  }
  .overall[data-tone='warn'] {
    color: var(--warn, #e0a040);
  }
  .overall[data-tone='bad'] {
    color: var(--bad, #e06060);
  }
  .rows {
    list-style: none;
    margin: 0;
    padding: 0;
  }
  .rows li {
    padding: 4px 0;
  }
  .hint {
    margin: 4px 0;
    font-size: 0.78rem;
    color: var(--muted);
  }
  label.check {
    display: flex;
    align-items: center;
    gap: 8px;
    margin-top: 6px;
  }
  .actions {
    margin-top: 12px;
  }
</style>
