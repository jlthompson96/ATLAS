<script lang="ts">
  import { onMount } from 'svelte';
  import { useHud } from '../ctx';
  import type { DeviceEntry, DeviceRole } from '../generated/events';
  import { formatCountdown } from '../format/text';
  import { MAX_DEVICE_NAME, deviceLabel } from '../state/hud.svelte';
  import Modal from './Modal.svelte';
  import PinDialog from './PinDialog.svelte';

  /**
   * Settings → Devices (events.v1 1.10.0): every paired device with Revoke, and "Pair a new device", which shows a
   * one-time code to type into /pair on the new device. Creating a code and revoking both need the PIN. The code
   * is shown once and lives only in memory; closing this dialog cancels it.
   */
  let { onclose }: { onclose: () => void } = $props();
  const { store, ticker } = useHud();

  let view = $state<'list' | 'new' | 'code' | 'pin-create' | 'pin-revoke'>('list');
  let role = $state<DeviceRole>('remote');
  let name = $state('');
  let confirming = $state<DeviceEntry | null>(null);
  let busy = $state(false);
  let error = $state('');

  const code = $derived(store.pairing);
  const remaining = $derived(code ? code.expires_at - store.toServer(ticker.now) : 0);
  const expired = $derived(code !== null && remaining <= 0);
  const devices = $derived(store.devices ?? []);
  const address = typeof window === 'undefined' ? '' : window.location.origin;

  onMount(() => {
    if (!store.privacy.on) void refresh();
  });

  async function refresh(): Promise<void> {
    const r = await store.listDevices();
    if (!r.ok) error = r.message;
  }

  function paired(at: number): string {
    return new Date(at).toLocaleDateString(undefined, { year: 'numeric', month: 'short', day: 'numeric' });
  }

  function startNew(): void {
    error = '';
    role = 'remote';
    name = '';
    view = 'new';
  }

  function submitNew(e: SubmitEvent): void {
    e.preventDefault();
    error = '';
    if (store.stepUpValid) void create();
    else view = 'pin-create';
  }

  async function create(): Promise<void> {
    if (busy) return;
    busy = true;
    const r = await store.createPairing(role, name);
    busy = false;
    if (r.ok) {
      name = '';
      view = 'code';
      return;
    }
    error = r.message;
    view = r.code === 'STEP_UP_REQUIRED' ? 'pin-create' : 'new';
  }

  async function cancelCode(): Promise<void> {
    await store.cancelPairing();
    store.dismissPairing();
    view = 'list';
  }

  function another(): void {
    store.dismissPairing();
    startNew();
  }

  function finishPaired(): void {
    store.dismissPairing();
    view = 'list';
  }

  function askRevoke(d: DeviceEntry): void {
    error = '';
    confirming = d;
  }

  function confirmRevoke(): void {
    if (store.stepUpValid) void revoke();
    else view = 'pin-revoke';
  }

  async function revoke(): Promise<void> {
    const target = confirming;
    if (!target || busy) return;
    busy = true;
    const r = await store.revokeDevice(target.device_id);
    busy = false;
    view = 'list';
    if (r.ok) {
      confirming = null;
      store.notify('info', `Revoked ${deviceLabel(target)}.`);
      return;
    }
    error = r.message;
    if (r.code === 'STEP_UP_REQUIRED') view = 'pin-revoke';
  }

  function close(): void {
    void store.cancelPairing(); // a code nobody is going to type stops working
    store.dismissPairing();
    onclose();
  }
</script>

{#if view === 'pin-create'}
  <PinDialog
    title="PIN to pair a device"
    hint={role === 'remote' ? 'The new device gets the full HUD. Approvals on it still need your PIN.' : 'The new device gets a view-only HUD.'}
    ongranted={() => void create()}
    oncancel={() => (view = 'new')}
  />
{:else if view === 'pin-revoke'}
  <PinDialog
    title="PIN to revoke a device"
    hint={confirming ? `${deviceLabel(confirming)} will be signed out at once.` : undefined}
    ongranted={() => void revoke()}
    oncancel={() => (view = 'list')}
  />
{:else}
  <Modal id="devices" title={view === 'list' ? 'Devices' : 'Pair a new device'} onclose={close} wide>
    {#if store.privacy.on}
      <p class="sub" role="status">Privacy mode is on. Leave it to pair or list devices.</p>
      <div class="actions"><button class="btn primary" type="button" onclick={close}>Close</button></div>
    {:else if view === 'new'}
      <form onsubmit={submitNew}>
        <fieldset>
          <legend class="sub">What kind of device?</legend>
          <label class="choice">
            <input type="radio" name="pair-role" value="remote" bind:group={role} />
            <span><strong>Remote</strong>: phone, tablet or laptop. Full HUD; approvals and unlocking still need your PIN or passphrase.</span>
          </label>
          <label class="choice">
            <input type="radio" name="pair-role" value="kiosk" bind:group={role} />
            <span><strong>Kiosk</strong>: a wall or desk display. View-only: it can't approve, unlock or manage devices.</span>
          </label>
        </fieldset>
        <label class="sub" for="pair-name">Name (optional)</label>
        <input id="pair-name" class="input" type="text" autocomplete="off" maxlength={MAX_DEVICE_NAME} placeholder="iPad" bind:value={name} />
        {#if error}<p class="err" role="alert">{error}</p>{/if}
        <div class="actions">
          <button class="btn" type="button" onclick={() => (view = 'list')}>Back</button>
          <button class="btn primary" type="submit" disabled={busy}>{busy ? 'Making a code…' : 'Get a code'}</button>
        </div>
      </form>
    {:else if view === 'code'}
      {#if store.paired}
        <p class="ok" role="status"><span aria-hidden="true">✓</span> Paired {deviceLabel(store.paired)} ({store.paired.role}).</p>
        <div class="actions"><button class="btn primary" type="button" onclick={finishPaired}>Done</button></div>
      {:else if code && !expired}
        <p class="head">
          <span class="chip" data-tone="muted" title="Time left before this one-time pairing code expires.">
            ◔ {formatCountdown(remaining)}
          </span>
          <span
            class="chip"
            data-tone="muted"
            title={code.role === 'kiosk'
              ? 'Kiosk: view-only wall display — cannot approve, unlock, or manage devices.'
              : 'Remote: phone, tablet, or laptop with full controls (PIN for approvals).'}
          >
            {code.role}
          </span>
        </p>
        <p class="code mono" aria-label="Pairing code">{code.pairing_code}</p>
        <ol class="steps">
          <li>On the new device, open <span class="mono">{address}/</span> (trust the ATLAS certificate first if it asks).</li>
          <li>Type this code. It works once, for 10 minutes.</li>
        </ol>
        <p class="sub" role="status">Waiting for the new device…</p>
        <div class="actions"><button class="btn" type="button" onclick={() => void cancelCode()}>Cancel code</button></div>
      {:else}
        <p class="err" role="alert">That code has expired.</p>
        <div class="actions">
          <button class="btn" type="button" onclick={finishPaired}>Back</button>
          <button class="btn primary" type="button" onclick={another}>Make another</button>
        </div>
      {/if}
    {:else}
      {#if store.devices === null && !error}
        <p class="sub" role="status">Loading devices…</p>
      {:else}
        <ul class="devices" aria-label="Paired devices">
          {#each devices as d (d.device_id)}
            <li>
              <span class="dot" class:on={d.online} title={d.online ? 'Online now' : 'Offline'} aria-hidden="true"></span>
              <span class="who">
                <span class="name">{deviceLabel(d)}</span>
                <span class="meta">
                  {d.role} · paired {paired(d.paired_at)}{d.online ? ' · online' : ''}{d.this_device ? ' · this device' : ''}
                </span>
              </span>
              {#if !d.this_device}
                <button class="btn" type="button" onclick={() => askRevoke(d)} aria-label={`Revoke ${deviceLabel(d)}`}>Revoke</button>
              {/if}
            </li>
          {/each}
        </ul>
      {/if}
      {#if confirming}
        <div class="confirm" role="alertdialog" aria-labelledby="revoke-q">
          <p id="revoke-q" class="sub">Revoke <strong>{deviceLabel(confirming)}</strong>? It's signed out at once and needs a new code to come back.</p>
          <div class="actions">
            <button class="btn" type="button" onclick={() => (confirming = null)}>Keep</button>
            <button class="btn danger" type="button" disabled={busy} onclick={confirmRevoke}>{busy ? 'Revoking…' : 'Revoke…'}</button>
          </div>
        </div>
      {/if}
      {#if error}<p class="err" role="alert">{error}</p>{/if}
      <div class="actions">
        <button class="btn" type="button" onclick={close}>Done</button>
        <button class="btn primary" type="button" onclick={startNew}>Pair a new device</button>
      </div>
    {/if}
  </Modal>
{/if}

<style>
  .sub {
    margin: 6px 0;
  }
  .head {
    margin: 0 0 6px;
  }
  .code {
    margin: 8px 0 12px;
    font-size: 2.2rem;
    letter-spacing: 0.18em;
    text-align: center;
    color: var(--accent);
    user-select: all;
  }
  .steps {
    margin: 0;
    padding-left: 20px;
  }
  .steps li {
    margin-bottom: 6px;
  }
  fieldset {
    border: 0;
    margin: 0;
    padding: 0;
    display: grid;
    gap: 6px;
  }
  .choice {
    display: flex;
    gap: 8px;
    align-items: flex-start;
    font-size: 0.88rem;
  }
  .input {
    width: 100%;
    box-sizing: border-box;
  }
  .devices {
    list-style: none;
    margin: 0;
    padding: 0;
    display: grid;
    gap: 6px;
  }
  .devices li {
    display: flex;
    align-items: center;
    gap: 10px;
    padding: 6px 0;
    border-bottom: 1px solid var(--line, rgba(120, 160, 190, 0.25));
  }
  .who {
    display: grid;
    flex: 1;
    min-width: 0;
  }
  .name {
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
  .meta {
    color: var(--muted);
    font-size: 0.78rem;
  }
  .dot {
    width: 8px;
    height: 8px;
    border-radius: 50%;
    background: var(--muted);
    flex: none;
  }
  .dot.on {
    background: var(--ok);
  }
  .confirm {
    margin-top: 10px;
    padding: 8px 10px;
    border: 1px solid var(--danger);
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
    margin-top: 12px;
    flex-wrap: wrap;
  }
</style>
