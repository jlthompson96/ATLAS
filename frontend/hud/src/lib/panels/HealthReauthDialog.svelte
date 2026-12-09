<script lang="ts">
  import { useHud } from '../ctx';
  import { resultMessage } from '../format/codes';
  import { formatCountdown } from '../format/text';
  import { HEALTH_CONSENT_URL_RE } from '../state/hud.svelte';
  import Modal from '../ui/Modal.svelte';
  import PinDialog from '../ui/PinDialog.svelte';

  /** Reconnect Withings or Oura (events.v1 1.13.0): same paste pattern as Google. */
  const { store, ticker } = useHud();

  let step = $state<'steps' | 'pin'>('steps');
  let address = $state('');
  let busy = $state(false);
  let error = $state('');

  const flow = $derived(store.healthReauth);
  const label = $derived(flow?.vendor === 'oura' ? 'Oura' : 'Withings');
  const consentUrl = $derived(
    flow?.state === 'consent' && HEALTH_CONSENT_URL_RE.test(flow.consent_url) ? flow.consent_url : null
  );
  const remaining = $derived(flow?.state === 'consent' ? flow.expires_at - store.toServer(ticker.now) : 0);
  const expired = $derived(flow?.state === 'consent' && remaining <= 0);
  const until = $derived(
    flow?.state === 'done'
      ? new Date(flow.expires_at).toLocaleString(undefined, {
          weekday: 'short',
          month: 'short',
          day: 'numeric',
          hour: 'numeric',
          minute: '2-digit'
        })
      : ''
  );

  async function finish(): Promise<void> {
    if (busy) return;
    busy = true;
    error = '';
    const r = await store.finishHealthReauth(address);
    busy = false;
    if (r.ok) {
      address = '';
      return;
    }
    error = r.message;
    if (r.code === 'STEP_UP_REQUIRED') step = 'pin';
  }

  function begin(e: SubmitEvent): void {
    e.preventDefault();
    error = '';
    if (!address.trim()) {
      error = 'Paste the address of the tab the vendor sent you to.';
      return;
    }
    if (store.stepUpValid) void finish();
    else step = 'pin';
  }

  function openConsent(): void {
    if (consentUrl && HEALTH_CONSENT_URL_RE.test(consentUrl)) {
      window.open(consentUrl, '_blank', 'noopener,noreferrer');
    }
  }

  function close(): void {
    address = '';
    void store.cancelHealthReauth();
  }
</script>

{#if step === 'pin'}
  <PinDialog
    title="PIN to reconnect {label}"
    ongranted={() => {
      step = 'steps';
      void finish();
    }}
    oncancel={() => (step = 'steps')}
  />
{:else if flow}
  <Modal id="health-reauth" title="Reconnect {label}" onclose={close}>
    {#if flow.state === 'done'}
      <p class="ok" role="status"><span aria-hidden="true">✓</span> {label} is connected until {until}.</p>
      <div class="actions"><button class="btn primary" type="button" onclick={() => (store.healthReauth = null)}>Done</button></div>
    {:else if flow.state === 'failed'}
      <p class="err" role="alert">{resultMessage(flow.code, undefined)}</p>
      <div class="actions">
        <button class="btn" type="button" onclick={close}>Close</button>
        <button class="btn primary" type="button" onclick={() => void store.startHealthReauth(flow.vendor)}>Start again</button>
      </div>
    {:else}
      <p class="head">
        <span class="chip" data-tone={expired ? 'danger' : 'muted'}>
          {expired ? '✗ EXPIRED' : `◔ ${formatCountdown(remaining)}`}
        </span>
      </p>
      <ol class="steps">
        <li>
          {#if consentUrl}
            <button class="btn primary" type="button" onclick={openConsent}>Open {label} sign-in</button>
          {/if}
          <p class="sub">Allow ATLAS to <strong>read</strong> daily summaries only. Nothing is written back to {label}.</p>
        </li>
        <li>
          <p class="sub">
            The tab then ends on a page that won't load (it starts with <span class="mono">http://127.0.0.1</span>).
            Copy that address and paste it below.
          </p>
        </li>
        <li>
          <form onsubmit={begin}>
            <label class="sub" for="health-reauth-address">Paste the tab address:</label>
            <input
              id="health-reauth-address"
              class="input mono"
              type="url"
              autocomplete="off"
              spellcheck="false"
              maxlength="2048"
              placeholder="http://127.0.0.1:…"
              bind:value={address}
            />
            {#if error}<p class="err" role="alert">{error}</p>{/if}
            <div class="actions">
              <button class="btn" type="button" onclick={close}>Cancel</button>
              <button class="btn primary" type="submit" disabled={busy || expired}>{busy ? 'Connecting…' : 'Finish'}</button>
            </div>
          </form>
        </li>
      </ol>
    {/if}
  </Modal>
{/if}

<style>
  .head {
    margin: 0 0 8px;
  }
  .steps {
    margin: 0;
    padding-left: 20px;
  }
  .steps li {
    margin-bottom: 10px;
  }
  .sub {
    margin: 6px 0;
  }
  .input {
    width: 100%;
    box-sizing: border-box;
  }
  .ok {
    color: var(--ok);
  }
  .err {
    margin: 6px 0 0;
    color: var(--danger);
    font-size: 0.85rem;
  }
  .actions {
    display: flex;
    justify-content: flex-end;
    gap: 8px;
    margin-top: 10px;
  }
</style>
