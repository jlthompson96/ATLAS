<script lang="ts">
  import type { AuthStatus } from '../generated/events';
  import { useHud } from '../ctx';
  import { formatCountdown } from '../format/text';
  import { known } from './data';

  let { auth }: { auth: AuthStatus } = $props();
  const { store, ticker } = useHud();
  const status = $derived(known(auth.status, ['ok', 'expiring', 'expired', 'missing'] as const, 'missing'));
  const left = $derived(auth.expires_at ? auth.expires_at - store.toServer(ticker.now) : null);
  // Weekly re-authorization (PLAN §2.10, events.v1 1.8.0): only devices that may approve (not the kiosk).
  const canReconnect = $derived(store.canApprove && (status === 'expiring' || status === 'expired'));
  let starting = $state(false);

  async function reconnect(): Promise<void> {
    if (starting) return;
    starting = true;
    const r = await store.startReauth();
    starting = false;
    if (!r.ok) store.notify('error', r.message);
  }
</script>

{#if status === 'expiring'}
  <span
    class="chip"
    data-tone="warn"
    title="The Google grant for Gmail and Calendar expires soon. Reconnect on a remote device so email and calendar keep updating."
  >
    <span aria-hidden="true">▲</span> GOOGLE SIGN-IN EXPIRING{left !== null && left > 0 ? ` · ${formatCountdown(left)}` : ''}
  </span>
{:else if status === 'expired'}
  <span
    class="chip"
    data-tone="danger"
    title="Google access has expired. Email and Calendar panels will not refresh until you reconnect."
  >
    <span aria-hidden="true">✗</span> GOOGLE SIGN-IN EXPIRED
  </span>
{:else if status === 'missing'}
  <span
    class="chip"
    data-tone="danger"
    title="No Google account is linked. Connect Gmail and Calendar (read-only) from a remote device to fill those panels."
  >
    <span aria-hidden="true">✗</span> NOT SIGNED IN
  </span>
{/if}
{#if canReconnect}
  <button class="btn small" type="button" disabled={starting} onclick={reconnect}>{starting ? 'Starting…' : status === 'expired' ? 'Re-authorize' : 'Reconnect'}</button>
{/if}
