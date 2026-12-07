<script lang="ts">
  import { useHud } from '../ctx';
  import { resultMessage } from '../format/codes';
  import { formatCountdown } from '../format/text';
  import { CONSENT_URL_RE } from '../state/hud.svelte';
  import Modal from '../ui/Modal.svelte';
  import PinDialog from '../ui/PinDialog.svelte';

  /**
   * Reconnect Google (events.v1 1.8.0, PLAN §2.10): open Google's consent page, then paste the address of the tab
   * that wouldn't load, with your PIN. On the machine ATLAS runs on, the tab finishes it by itself.
   */
  const { store, ticker } = useHud();

  let step = $state<'steps' | 'pin'>('steps');
  let address = $state('');
  let busy = $state(false);
  let error = $state('');

  const flow = $derived(store.reauth);
  const consentUrl = $derived(flow?.state === 'consent' && CONSENT_URL_RE.test(flow.consent_url) ? flow.consent_url : null);
  const remaining = $derived(flow?.state === 'consent' ? flow.expires_at - store.toServer(ticker.now) : 0);
  const expired = $derived(flow?.state === 'consent' && remaining <= 0);
  const until = $derived(
    flow?.state === 'done' ? new Date(flow.expires_at).toLocaleString(undefined, { weekday: 'short', month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit' }) : ''
  );

  async function finish(): Promise<void> {
    if (busy) return;
    busy = true;
    error = '';
    const r = await store.finishReauth(address);
    busy = false;
    if (r.ok) {
      address = ''; // the pasted address carries a one-time code: not kept once it has been used
      return;
    }
    error = r.message;
    if (r.code === 'STEP_UP_REQUIRED') step = 'pin';
  }

  function begin(e: SubmitEvent): void {
    e.preventDefault();
    error = '';
    if (!address.trim()) {
      error = 'Paste the address of the tab Google sent you to.';
      return;
    }
    if (store.stepUpValid) void finish();
    else step = 'pin';
  }

  /** No dynamic href anywhere in the HUD (tests/untrusted.test.ts): open the pattern-checked URL from the click. */
  function openConsent(): void {
    if (consentUrl && CONSENT_URL_RE.test(consentUrl)) window.open(consentUrl, '_blank', 'noopener,noreferrer');
  }

  function close(): void {
    address = '';
    void store.cancelReauth();
  }
</script>

{#if step === 'pin'}
  <PinDialog
    title="PIN to reconnect Google"
    ongranted={() => {
      step = 'steps';
      void finish();
    }}
    oncancel={() => (step = 'steps')}
  />
{:else if flow}
  <Modal id="reauth" title="Reconnect Google" onclose={close}>
    {#if flow.state === 'done'}
      <p class="ok" role="status"><span aria-hidden="true">✓</span> Google is reconnected, read-only, until {until}.</p>
      <div class="actions"><button class="btn primary" type="button" onclick={() => (store.reauth = null)}>Done</button></div>
    {:else if flow.state === 'failed'}
      <p class="err" role="alert">{resultMessage(flow.code, undefined)}</p>
      <div class="actions">
        <button class="btn" type="button" onclick={close}>Close</button>
        <button class="btn primary" type="button" onclick={() => void store.startReauth()}>Start again</button>
      </div>
    {:else}
      <p class="head">
        <span
          class="chip"
          data-tone={expired ? 'danger' : 'muted'}
          title={expired
            ? 'This Google reconnect flow expired. Start again from the chip on Email or Calendar.'
            : 'Time left to finish Google sign-in for this reconnect flow.'}
        >
          {expired ? '✗ EXPIRED' : `◔ ${formatCountdown(remaining)}`}
        </span>
      </p>
      <ol class="steps">
        <li>
          {#if consentUrl}
            <button class="btn primary" type="button" onclick={openConsent}>Open Google sign-in</button>
          {/if}
          <p class="sub">Google asks to let ATLAS <strong>read</strong> email and <strong>see</strong> calendars. Nothing else. "Google hasn't verified this app" is expected for your own app: Continue.</p>
        </li>
        <li>
          <p class="sub">The tab then ends on a page that won't load (it starts with <span class="mono">http://127.0.0.1</span>). On the computer ATLAS runs on, it says "reconnected" instead and this window updates by itself.</p>
        </li>
        <li>
          <form onsubmit={begin}>
            <label class="sub" for="reauth-address">Otherwise copy that tab's address and paste it here:</label>
            <input
              id="reauth-address"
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
