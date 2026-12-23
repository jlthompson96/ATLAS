<script lang="ts">
  import { useHud } from '../ctx';
  import { formatAge } from '../format/text';
  import { known } from './data';
  import type { AuthStatus } from '../generated/events';

  let {
    kind,
    auth,
    staleSince,
    empty
  }: { kind: 'email' | 'calendar'; auth: AuthStatus; staleSince?: number; empty: boolean } = $props();

  const { store, ticker } = useHud();
  const status = $derived(known(auth.status, ['ok', 'expiring', 'expired', 'missing'] as const, 'missing'));
  const canReconnect = $derived(store.canApprove && (status === 'expiring' || status === 'expired' || status === 'missing'));
  let starting = $state(false);

  async function reconnect(): Promise<void> {
    if (starting) return;
    starting = true;
    const r = await store.startReauth();
    starting = false;
    if (!r.ok) store.notify('error', r.message);
  }
</script>

{#if status === 'missing'}
  <p class="empty">Google is not signed in. Mail and calendar stay empty until you connect read access.</p>
  {#if canReconnect}
    <button class="btn" type="button" disabled={starting} onclick={reconnect}>{starting ? 'Starting…' : 'Re-authorize'}</button>
  {/if}
{:else if status === 'expired'}
  <p class="empty">Google sign-in expired. {kind === 'email' ? 'The last mail list stays until you re-authorize.' : 'The last calendar stays until you re-authorize.'}</p>
  {#if canReconnect}
    <button class="btn primary" type="button" disabled={starting} onclick={reconnect}>{starting ? 'Starting…' : 'Re-authorize'}</button>
  {:else}
    <p class="sub">Re-authorize on a remote device.</p>
  {/if}
{:else if staleSince}
  <p class="empty">
    Last good {kind === 'email' ? 'list' : 'calendar'}, {formatAge(staleSince, store.toServer(ticker.now))}. The latest check failed. This is not {kind === 'email' ? 'an empty inbox' : 'an empty calendar'}.
  </p>
  <button class="btn" type="button" onclick={() => store.requestSync()}>Check again</button>
{:else if empty && (status === 'ok' || status === 'expiring')}
  {#if kind === 'email'}
    <p class="empty">Inbox is clear. Nothing unread in the last check.</p>
  {:else}
    <p class="empty">Nothing scheduled.</p>
  {/if}
{/if}
