<script lang="ts">
  import Panel from '../ui/Panel.svelte';
  import { useHud } from '../ctx';
  import { formatClock, formatDay, safeText } from '../format/text';
  import { calendarResourceId } from '../pin';
  import { typed, type CalendarPanel } from './data';
  import AuthChip from './AuthChip.svelte';
  import GooglePanelState from './GooglePanelState.svelte';

  let { collapsible = false }: { collapsible?: boolean } = $props();
  const { store } = useHud();
  const p = $derived(typed(store.panels.calendar) as CalendarPanel | undefined);

  async function pinRow(e: { id: string; title: string }): Promise<void> {
    const resource = await calendarResourceId(e.id);
    if (!resource || store.privacy.on) return;
    await store.setPin({ kind: 'calendar', id: e.id, resource, label: e.title });
  }

  async function openRow(e: { id: string; title: string }): Promise<void> {
    const resource = await calendarResourceId(e.id);
    if (!resource || store.privacy.on) return;
    store.openReader({ kind: 'calendar', id: e.id, resource, label: e.title });
  }
</script>

<Panel id="calendar" title="Calendar" sensitivity="secret" exposed={!!p && !p.redacted} staleSince={p?.update.stale_since} {collapsible} collapsed={collapsible}>
  {#if !p}
    <p class="empty">No calendar data. The calendar panel has not arrived yet.</p>
    <button class="btn" type="button" onclick={() => store.requestSync()}>Check again</button>
  {:else if p.redacted}
    {#if p.data.next_event_start === null}
      <p class="empty">No upcoming events.</p>
    {:else}
      <p class="empty">Next event {formatDay(p.data.next_event_start)} {formatClock(p.data.next_event_start)}. Details hidden in privacy mode.</p>
    {/if}
  {:else}
    <p class="auth"><AuthChip auth={p.data.auth} /></p>
    {@const auth = p.data.auth.status}
    {@const blocked = auth === 'expired' || auth === 'missing'}
    {#if blocked || p.update.stale_since || p.data.events.length === 0}
      <GooglePanelState kind="calendar" auth={p.data.auth} staleSince={p.update.stale_since} empty={p.data.events.length === 0} />
    {/if}
    {#if p.data.events.length > 0}
      <ul class="list">
        {#each p.data.events.slice(0, 8) as e (e.id)}
          <li>
            <button
              class="cal-row"
              type="button"
              class:pinned={store.pin?.id === e.id}
              onclick={() => pinRow(e)}
              aria-pressed={store.pin?.id === e.id}
              aria-label={`Pin event ${safeText(e.title, 80)}`}
            >
              <div class="row">
                <span class="grow truncate untrusted">{safeText(e.title, 120)}</span>
                <span class="sub mono">{e.all_day ? 'ALL DAY' : formatClock(e.start)}</span>
              </div>
              <div class="sub truncate untrusted">
                {formatDay(e.start)}{#if !e.all_day} · {formatClock(e.start)}–{formatClock(e.end)}{/if}{#if e.location} · {safeText(e.location, 80)}{/if}
                {#if store.pin?.id === e.id} · Pinned{/if}
              </div>
            </button>
            <button class="btn small" type="button" onclick={() => openRow(e)}>Open</button>
          </li>
        {/each}
      </ul>
    {/if}
  {/if}
</Panel>

<style>
  .auth {
    margin: 0 0 4px;
  }
  li {
    padding: 2px 0;
    border-bottom: 1px solid rgba(31, 209, 255, 0.12);
  }
  .cal-row {
    all: unset;
    display: block;
    width: 100%;
    cursor: pointer;
    padding: 4px;
  }
  .cal-row.pinned {
    background: rgba(63, 240, 255, 0.12);
  }
</style>
