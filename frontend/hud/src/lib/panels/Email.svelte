<script lang="ts">
  import Panel from '../ui/Panel.svelte';
  import { useHud } from '../ctx';
  import { formatClock, safeText } from '../format/text';
  import { emailResourceId } from '../pin';
  import { typed, type EmailPanel } from './data';
  import AuthChip from './AuthChip.svelte';
  import GooglePanelState from './GooglePanelState.svelte';

  let { collapsible = false }: { collapsible?: boolean } = $props();
  const { store } = useHud();
  const p = $derived(typed(store.panels.email) as EmailPanel | undefined);
  const unread = $derived(p ? p.data.unread : 0);
  const FLAG_TEXT: Record<string, string> = { new_sender: 'NEW SENDER', suspicious: 'SUSPICIOUS' };

  async function pinRow(m: { id: string; subject: string }): Promise<void> {
    const resource = emailResourceId(m.id);
    if (!resource || store.privacy.on) return;
    const pin = { kind: 'email' as const, id: m.id, resource, label: m.subject };
    await store.setPin(pin);
  }

  function openRow(m: { id: string; subject: string }): void {
    const resource = emailResourceId(m.id);
    if (!resource || store.privacy.on) return;
    store.openReader({ kind: 'email', id: m.id, resource, label: m.subject });
  }
</script>

<Panel id="email" title="Email" sensitivity="secret" exposed={!!p && !p.redacted} status={p ? `${unread} new` : ''} staleSince={p?.update.stale_since} {collapsible} collapsed={collapsible}>
  {#if !p}
    <p class="empty">No email data. The mail panel has not arrived yet.</p>
    <button class="btn" type="button" onclick={() => store.requestSync()}>Check again</button>
  {:else if p.redacted}
    <p class="empty">{p.data.unread} unread. Details hidden in privacy mode.</p>
  {:else}
    <p class="auth"><AuthChip auth={p.data.auth} /></p>
    {@const auth = p.data.auth.status}
    {@const blocked = auth === 'expired' || auth === 'missing'}
    {#if blocked || p.update.stale_since || p.data.items.length === 0}
      <GooglePanelState kind="email" auth={p.data.auth} staleSince={p.update.stale_since} empty={p.data.items.length === 0} />
    {/if}
    {#if p.data.items.length > 0}
      <ul class="list">
        {#each p.data.items.slice(0, 8) as m (m.id)}
          <li>
            <button
              class="mail-row"
              type="button"
              class:pinned={store.pin?.id === m.id}
              onclick={() => pinRow(m)}
              ondblclick={() => openRow(m)}
              aria-pressed={store.pin?.id === m.id}
            >
              <!-- No aria-label: it would replace the row's own text, sender and ▲ flags included. -->
              <span class="sr-only">Pin email: </span>
              <div class="row">
                <span class="grow truncate untrusted" class:unread={m.unread}>
                  <span aria-hidden="true">{m.unread ? '●' : '○'}</span>
                  <span class="sr-only">{m.unread ? 'Unread: ' : 'Read: '}</span>
                  {safeText(m.from_display, 80)}
                </span>
                <span class="sub mono">{formatClock(m.received_at)}</span>
              </div>
              <div class="subject truncate untrusted">{safeText(m.subject, 200)}</div>
              <div class="sub truncate">
                {safeText(m.from_domain, 100)}
                {#each m.flags ?? [] as f (f)}
                  <span class="flag" class:bad={f === 'suspicious'}>▲ {FLAG_TEXT[f] ?? 'FLAGGED'}</span>
                {/each}
                {#if store.pin?.id === m.id}<span class="sub"> · Pinned</span>{/if}
              </div>
            </button>
            <button class="btn small" type="button" onclick={() => openRow(m)}>Open</button>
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
  .unread {
    font-weight: 600;
  }
  .subject {
    font-size: 0.85rem;
  }
  li {
    padding: 2px 0;
    border-bottom: 1px solid rgba(31, 209, 255, 0.12);
  }
  .mail-row {
    all: unset;
    display: block;
    width: 100%;
    cursor: pointer;
    padding: 4px;
    border-radius: 2px;
  }
  .mail-row.pinned {
    background: rgba(63, 240, 255, 0.12);
  }
  .mail-row:focus-visible {
    outline: 2px solid var(--focus);
  }
</style>
