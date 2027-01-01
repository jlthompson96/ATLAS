<script lang="ts">
  import { onMount } from 'svelte';
  import { useHud } from '../ctx';
  import {
    applySpeakTextReplies,
    applyTtsVoice,
    localeTemperatureUnit,
    resolveProfile,
    type MotionSetting,
    type ProfileSetting,
    type QualitySetting,
    type TemperatureSetting,
    type TtsVoiceSetting
  } from '../state/settings.svelte';
  import { RELEASE_LABEL } from '../release';
  import ActivityJournal from './ActivityJournal.svelte';
  import DevicesDialog from './DevicesDialog.svelte';
  import LayoutEditor from './LayoutEditor.svelte';
  import MemoryTab from './MemoryTab.svelte';
  import JobsTab from './JobsTab.svelte';
  import HealthTab from './HealthTab.svelte';
  import LearningTab from './LearningTab.svelte';
  import SkillsTab from './SkillsTab.svelte';
  import { downloadMarkdown } from './download';
  import Modal from './Modal.svelte';
  import PinDialog from './PinDialog.svelte';

  let { onclose }: { onclose: () => void } = $props();
  const { store, settings } = useHud();

  let editing = $state(false);
  let devicesOpen = $state(false);
  let tab = $state<'display' | 'activity' | 'memory' | 'skills' | 'jobs' | 'learning' | 'health'>('display');
  const pendingSkills = $derived(store.skills?.pending_count ?? 0);
  const pendingJobs = $derived(store.jobs?.pending_count ?? 0);
  const pendingMemories = $derived(store.pendingMemories?.pending_count ?? 0);

  onMount(() => {
    if (store.canManageSkills && !store.privacy.on) void store.listSkills();
    if (store.canManageJobs && !store.privacy.on) void store.listJobs();
    if (store.canManageMemories && !store.privacy.on) void store.listPendingMemories();
  });
  let voiceNote = $state<string | null>(null);
  let exportPin = $state(false);
  let exporting = $state(false);
  let exportNote = $state<string | null>(null);
  const active = $derived(resolveProfile(settings.profile, store.device?.role, settings.viewportWidth));
  const xwide = $derived(tab === 'activity');

  async function onTtsVoice(e: Event): Promise<void> {
    const value = (e.currentTarget as HTMLSelectElement).value as TtsVoiceSetting;
    settings.set({ ttsVoice: value });
    voiceNote = null;
    const ok = await applyTtsVoice(value);
    voiceNote = ok
      ? `Voice set to ${value}. Next spoken reply uses it.`
      : 'Could not reach the voice service (is --voice on?). Preference saved locally.';
  }

  function startExport(): void {
    exportNote = null;
    if (store.privacy.on) {
      exportNote = 'Privacy mode is on. Leave it before exporting memories.';
      return;
    }
    exportPin = true;
  }

  async function finishExport(): Promise<void> {
    exportPin = false;
    exporting = true;
    exportNote = null;
    const result = await store.exportMemories();
    exporting = false;
    if (result.ok && result.file) {
      downloadMarkdown(result.file.filename, result.file.markdown);
      const n = result.file.count;
      exportNote = `Downloaded ${result.file.filename} (${n} ${n === 1 ? 'memory' : 'memories'}).`;
    } else {
      exportNote = result.message || 'Could not export memories.';
    }
  }

  async function onSpeakText(e: Event): Promise<void> {
    const on = (e.currentTarget as HTMLInputElement).checked;
    settings.set({ speakTextReplies: on });
    voiceNote = null;
    const ok = await applySpeakTextReplies(on);
    voiceNote = ok
      ? on
        ? 'Typed replies will be spoken aloud. First Kokoro reply can take ~10 s.'
        : 'Only mic turns will be spoken aloud.'
      : 'Could not reach the voice service — turn the toggle off/on after voice is up, or hard-refresh.';
  }
</script>

{#if editing}
  <LayoutEditor profile={active} onclose={() => (editing = false)} />
{:else if devicesOpen}
  <DevicesDialog onclose={() => (devicesOpen = false)} />
{:else}
  <Modal id="settings" title="Settings" {onclose} wide={tab !== 'activity'} {xwide}>
    <div class="tabs" role="tablist" aria-label="Settings sections">
      <button
        type="button"
        class="tab"
        class:on={tab === 'display'}
        role="tab"
        aria-selected={tab === 'display'}
        onclick={() => (tab = 'display')}
      >
        Display
      </button>
      <button
        type="button"
        class="tab"
        class:on={tab === 'activity'}
        role="tab"
        aria-selected={tab === 'activity'}
        onclick={() => (tab = 'activity')}
      >
        Activity
      </button>
      {#if store.canManageMemories}
        <button
          type="button"
          class="tab"
          class:on={tab === 'memory'}
          role="tab"
          aria-selected={tab === 'memory'}
          onclick={() => (tab = 'memory')}
        >
          Memory{#if pendingMemories}<span class="badge">{pendingMemories}</span>{/if}
        </button>
      {/if}
      {#if store.canManageSkills}
        <button
          type="button"
          class="tab"
          class:on={tab === 'skills'}
          role="tab"
          aria-selected={tab === 'skills'}
          onclick={() => (tab = 'skills')}
        >
          Skills{#if pendingSkills}<span class="badge">{pendingSkills}</span>{/if}
        </button>
      {/if}
      {#if store.canSeeTimeline}
        <button
          type="button"
          class="tab"
          class:on={tab === 'learning'}
          role="tab"
          aria-selected={tab === 'learning'}
          onclick={() => (tab = 'learning')}
        >
          Learning
        </button>
      {/if}
      {#if store.canSeeHealth}
        <button
          type="button"
          class="tab"
          class:on={tab === 'health'}
          role="tab"
          aria-selected={tab === 'health'}
          onclick={() => (tab = 'health')}
        >
          Health
        </button>
      {/if}
      {#if store.canManageJobs}
        <button
          type="button"
          class="tab"
          class:on={tab === 'jobs'}
          role="tab"
          aria-selected={tab === 'jobs'}
          onclick={() => (tab = 'jobs')}
        >
          Jobs{#if pendingJobs}<span class="badge">{pendingJobs}</span>{/if}
        </button>
      {/if}
    </div>

    {#if tab === 'display'}
      <div class="form">
        <label for="set-quality">Orb rendering</label>
        <select id="set-quality" class="input" value={settings.quality} onchange={(e) => settings.set({ quality: e.currentTarget.value as QualitySetting })}>
          <option value="auto">Automatic (full, steps down if slow or hot)</option>
          <option value="full">Full (WebGL2)</option>
          <option value="lite">Lite (Canvas2D)</option>
          <option value="static">Static (no animation)</option>
        </select>

        <label for="set-motion">Motion</label>
        <select id="set-motion" class="input" value={settings.motion} onchange={(e) => settings.set({ motion: e.currentTarget.value as MotionSetting })}>
          <option value="system">Follow system setting{settings.systemReducedMotion ? ' (reduce)' : ''}</option>
          <option value="reduce">Reduce motion</option>
          <option value="full">Allow motion</option>
        </select>

        <label for="set-profile">Layout profile</label>
        <select id="set-profile" class="input" value={settings.profile} onchange={(e) => settings.set({ profile: e.currentTarget.value as ProfileSetting })}>
          <option value="auto">Automatic ({active})</option>
          <option value="kiosk">Kiosk</option>
          <option value="remote">Remote</option>
          <option value="compact">Compact</option>
        </select>

        <label for="set-temperature">Temperature</label>
        <select id="set-temperature" class="input" value={settings.temperature} onchange={(e) => settings.set({ temperature: e.currentTarget.value as TemperatureSetting })}>
          <option value="auto">Automatic ({localeTemperatureUnit(settings.locale) === 'f' ? '°F' : '°C'})</option>
          <option value="f">Fahrenheit (°F, wind in mph)</option>
          <option value="c">Celsius (°C, wind in km/h)</option>
        </select>

        <label for="set-tts-voice">Spoken voice (TTS)</label>
        <select id="set-tts-voice" class="input" value={settings.ttsVoice} onchange={(e) => void onTtsVoice(e)}>
          <option value="lessac">Lessac (en_US)</option>
          <option value="alan">Alan (en_GB British male)</option>
          <option value="jarvis-deep">Jarvis Deep (heaviest — preferred)</option>
          <option value="jarvis-prime">Jarvis Prime (Kokoro blend)</option>
          <option value="jarvis-classic">Jarvis Classic (brighter Kokoro blend)</option>
          <option value="bm_lewis">Kokoro Lewis (deepest stock British)</option>
          <option value="bm_george">Kokoro George (classic butler)</option>
          <option value="bm_fable">Kokoro Fable (dramatic British)</option>
        </select>

        <label class="check" for="set-speak-text">
          <input
            id="set-speak-text"
            type="checkbox"
            checked={settings.speakTextReplies}
            onchange={(e) => void onSpeakText(e)}
          />
          Speak typed replies
        </label>
        <p class="hint">When on, ATLAS reads answers aloud even if you typed instead of using Talk.</p>
        {#if voiceNote}<p class="hint">{voiceNote}</p>{/if}

        <label class="check" for="set-sounds">
          <input id="set-sounds" type="checkbox" checked={settings.sounds} onchange={(e) => settings.set({ sounds: e.currentTarget.checked })} />
          Sounds
        </label>
        <p class="hint">Short tones when ATLAS starts listening, wakes the desktop, finishes a slow reply or fails. Portfolio alerts chime either way.</p>
      </div>

      <div class="actions">
        <button class="btn" type="button" onclick={() => (editing = true)}>Edit layout ({active})…</button>
        {#if store.canManageDevices}
          <button class="btn" type="button" onclick={() => (devicesOpen = true)}>Devices…</button>
        {/if}
        {#if store.canApprove}
          <button class="btn" type="button" onclick={startExport} disabled={exporting}>
            {exporting ? 'Exporting…' : 'Export memories (.md)'}
          </button>
          <button class="btn" type="button" onclick={() => void store.startHealthReauth('withings')}>Reconnect Withings…</button>
          <button class="btn" type="button" onclick={() => void store.startHealthReauth('oura')}>Reconnect Oura…</button>
        {/if}
        <button class="btn" type="button" onclick={() => store.requestSync()}>Resync</button>
      </div>
      {#if exportNote}<p class="hint">{exportNote}</p>{/if}

      <dl class="kv about">
        <dt>Release</dt>
        <dd>{RELEASE_LABEL}</dd>
        <dt>Device</dt>
        <dd>{store.device ? `${store.device.device_id} (${store.device.role})` : '—'}</dd>
        <dt>Approvals</dt>
        <dd>{store.canApprove ? 'allowed' : 'not on this device'}</dd>
        <dt>Server</dt>
        <dd>{store.server ? `${store.server.version} · schema ${store.server.schema_revision}` : '—'}</dd>
      </dl>
    {:else if tab === 'memory'}
      <MemoryTab />
    {:else if tab === 'skills'}
      <SkillsTab />
    {:else if tab === 'jobs'}
      <JobsTab />
    {:else if tab === 'health'}
      <HealthTab />
    {:else if tab === 'learning'}
      <LearningTab />
    {:else}
      <p class="lead">Parsed interaction journal — chat, research, approvals, and alerts from this ATLAS.</p>
      <ActivityJournal />
    {/if}

    <div class="actions">
      <button class="btn primary" type="button" onclick={onclose}>Done</button>
    </div>
  </Modal>
  {#if exportPin}
    <PinDialog
      title="PIN to export memories"
      hint="Your PIN is checked by the Pi. The file downloads to this device and is not kept on the server."
      ongranted={() => void finishExport()}
      oncancel={() => (exportPin = false)}
    />
  {/if}
{/if}

<style>
  .tabs {
    display: flex;
    flex-wrap: wrap;
    gap: 4px;
    margin-bottom: 10px;
    border-bottom: 1px solid var(--line, rgba(120, 160, 190, 0.25));
  }
  .tab {
    border: 0;
    border-bottom: 2px solid transparent;
    background: transparent;
    color: var(--muted);
    font: inherit;
    font-size: 0.78rem;
    letter-spacing: 0.08em;
    text-transform: uppercase;
    padding: 6px 10px 8px;
    cursor: pointer;
    margin-bottom: -1px;
  }
  .tab.on {
    color: var(--accent);
    border-bottom-color: var(--accent);
  }
  .badge {
    margin-left: 6px;
    color: var(--warn, #e0a040);
    font-variant-numeric: tabular-nums;
  }
  .lead {
    margin: 0 0 4px;
    font-size: 0.82rem;
    color: var(--muted);
  }
  .hint {
    margin: 2px 0 0;
    font-size: 0.78rem;
    color: var(--muted);
  }
  .form {
    display: grid;
    gap: 4px;
  }
  label {
    color: var(--muted);
    font-size: 0.78rem;
    letter-spacing: 0.06em;
    text-transform: uppercase;
    margin-top: 6px;
  }
  label.check {
    display: flex;
    align-items: center;
    gap: 8px;
    text-transform: none;
    letter-spacing: 0;
    font-size: 0.85rem;
    color: var(--text, inherit);
    cursor: pointer;
  }
  label.check input {
    width: 1rem;
    height: 1rem;
    accent-color: var(--accent);
  }
  .actions {
    display: flex;
    gap: 8px;
    justify-content: flex-end;
    margin-top: 14px;
    flex-wrap: wrap;
  }
  .about {
    margin-top: 14px;
    font-size: 0.8rem;
  }
</style>
