<script lang="ts">
  import { useHud } from '../ctx';
  import { formatClock, formatDay, safeText } from '../format/text';
  import { typed, type CalendarPanel, type EmailPanel } from '../panels/data';
  import Modal from './Modal.svelte';

  const { store } = useHud();
  const pin = $derived(store.reader);
  const email = $derived(typed(store.panels.email) as EmailPanel | undefined);
  const calendar = $derived(typed(store.panels.calendar) as CalendarPanel | undefined);

  const mail = $derived(
    pin?.kind === 'email' && email && !email.redacted ? email.data.items.find((m) => m.id === pin.id) : undefined
  );
  const event = $derived(
    pin?.kind === 'calendar' && calendar && !calendar.redacted
      ? calendar.data.events.find((e) => e.id === pin.id)
      : undefined
  );

  let busy = $state(false);

  async function ask(text: string): Promise<void> {
    if (busy || store.privacy.on) return;
    busy = true;
    store.closeReader();
    await store.sendText(text);
    busy = false;
  }
</script>

{#if pin && !store.privacy.on}
  <Modal title="Reader" id="reader-sheet" onclose={() => store.closeReader()} wide>
    {#if mail}
      <p class="subject untrusted">{safeText(mail.subject, 200)}</p>
      <p class="sub untrusted">
        {safeText(mail.from_display, 80)} · {safeText(mail.from_domain, 100)} · {formatClock(mail.received_at)}
        {mail.unread ? ' · unread' : ''}
      </p>
      {#each mail.flags ?? [] as f (f)}
        <span class="flag" class:bad={f === 'suspicious'}>{f === 'suspicious' ? 'SUSPICIOUS' : 'NEW SENDER'}</span>
      {/each}
    {:else if event}
      <p class="subject untrusted">{safeText(event.title, 120)}</p>
      <p class="sub">
        {formatDay(event.start)}
        {#if !event.all_day} · {formatClock(event.start)}–{formatClock(event.end)}{/if}
        {#if event.location} · <span class="untrusted">{safeText(event.location, 80)}</span>{/if}
      </p>
    {:else}
      <p class="empty">That item is no longer on this panel.</p>
    {/if}
    <p class="note">The body stays with the reader. This sheet does not render the message.</p>
    <div class="row">
      <button class="btn primary" type="button" disabled={busy} onclick={() => ask('Summarize this')}>Summarize</button>
      <button class="btn" type="button" disabled={busy} onclick={() => ask('What are the action items in this?')}>Action items</button>
      <button class="btn" type="button" disabled={busy} onclick={() => ask('Draft a reply to this')}>Draft reply</button>
    </div>
    <p class="sub">Draft stays local. Sending still opens the approval card and asks for the PIN.</p>
  </Modal>
{/if}

<style>
  .subject {
    margin: 0 0 4px;
    font-weight: 600;
  }
  .note {
    margin: 10px 0;
    font-size: 0.85rem;
  }
  .row {
    display: flex;
    flex-wrap: wrap;
    gap: 8px;
  }
</style>
