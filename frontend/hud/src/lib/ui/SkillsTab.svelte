<script lang="ts">
  import { onMount } from 'svelte';
  import { useHud } from '../ctx';
  import type { Skill } from '../generated/events';
  import { safeText } from '../format/text';
  import PinDialog from './PinDialog.svelte';

  /**
   * Settings → Skills (events.v1 1.19.0): pending drafts, active skills, disabled skills.
   * Approve, edit and delete need the PIN. Reject and disable do not. Remote devices only.
   * List, approve and edit are refused in privacy mode. Skill text is plain text.
   */
  const { store } = useHud();

  let busy = $state(false);
  let note = $state('');
  let editing = $state<string | null>(null);
  let draftDescription = $state('');
  let pinAction = $state<'approve' | 'edit' | 'delete' | null>(null);
  let pinId = $state<string | null>(null);

  const listed = $derived(store.skills);
  const skills = $derived(listed?.skills ?? []);
  const pending = $derived(skills.filter((s) => s.status === 'draft'));
  const active = $derived(skills.filter((s) => s.status === 'active'));
  const stale = $derived(skills.filter((s) => s.status === 'stale'));
  const disabled = $derived(skills.filter((s) => s.status === 'disabled'));
  const archived = $derived(skills.filter((s) => s.status === 'archived'));
  const duplicates = $derived(listed?.duplicates ?? []);

  onMount(() => {
    if (!store.privacy.on) void refresh();
  });

  async function refresh(): Promise<void> {
    note = '';
    const r = await store.listSkills();
    if (!r.ok) note = r.message;
  }

  async function run(work: () => Promise<{ ok: boolean; message: string }>): Promise<void> {
    busy = true;
    note = '';
    const r = await work();
    busy = false;
    if (!r.ok) note = r.message;
    else if (!store.privacy.on) await store.listSkills();
  }

  function startPin(action: 'approve' | 'edit' | 'delete', id: string): void {
    pinAction = action;
    pinId = id;
    note = '';
  }

  async function finishPin(): Promise<void> {
    const action = pinAction;
    const id = pinId;
    pinAction = null;
    pinId = null;
    if (!action || !id) return;
    if (action === 'approve') await run(() => store.approveSkill(id));
    if (action === 'delete') await run(() => store.deleteSkill(id));
    if (action === 'edit') {
      await run(() => store.editSkill(id, { description: draftDescription }));
      if (!note) editing = null;
    }
  }

  function startEdit(skill: Skill): void {
    editing = skill.id;
    draftDescription = skill.description;
    note = '';
  }
</script>

{#if store.privacy.on}
  <p class="lead">Privacy mode is on. Leave it to see skill text.</p>
  <p class="hint">Reject, disable and delete still work. Approve and edit need privacy mode off.</p>
  {#if store.skillCleanup && store.skillCleanup.length > 0}
    <ul class="rows" aria-label="Skills to clean up">
      {#each store.skillCleanup as skill (skill.id)}
        <li class="row">
          <div class="meta">
            <span class="badge">{skill.status}</span>
            <span>{skill.id}</span>
          </div>
          <div class="row-actions">
            {#if skill.status === 'draft'}
              <button class="btn" type="button" disabled={busy} onclick={() => void run(() => store.rejectSkill(skill.id))}>Reject</button>
            {/if}
            {#if skill.status === 'active' || skill.status === 'stale'}
              <button class="btn" type="button" disabled={busy} onclick={() => void run(() => store.disableSkill(skill.id, true))}>Disable</button>
            {/if}
            {#if skill.status === 'disabled'}
              <button class="btn" type="button" disabled={busy} onclick={() => void run(() => store.disableSkill(skill.id, false))}>Enable</button>
            {/if}
            {#if skill.status === 'archived'}
              <button class="btn" type="button" disabled={busy} onclick={() => void run(() => store.restoreSkill(skill.id))}>Restore</button>
            {/if}
            <button class="btn danger" type="button" disabled={busy} onclick={() => startPin('delete', skill.id)}>Delete…</button>
          </div>
        </li>
      {/each}
    </ul>
  {:else}
    <p class="hint">Open this tab before privacy mode to clean up skills by id.</p>
  {/if}
{:else}
  <p class="lead">
    Procedures ATLAS drafted from your words and the tools that ran. Nothing goes live until you approve it.
    Matching is automatic once a skill is active.
  </p>

  {#if listed && skills.length === 0}
    <p class="hint empty">No skills yet. After a multi-step answer, say “remember how to do this”.</p>
  {/if}

  {#snippet group(title: string, rows: Skill[])}
    <h3 class="group">{title}</h3>
    {#if rows.length === 0}
      <p class="hint">None.</p>
    {:else}
      <ul class="rows" aria-label={title}>
        {#each rows as skill (skill.id)}
          <li class="row" class:draft={skill.status === 'draft'} class:off={skill.status === 'disabled'}>
            <div class="meta">
              <span class="badge">{skill.status}</span>
              <span>{safeText(skill.name, 40)}</span>
              <span>· used {skill.usage_count}</span>
            </div>
            {#if editing === skill.id}
              <textarea class="input" rows="3" maxlength="200" bind:value={draftDescription}></textarea>
              <div class="row-actions">
                <button class="btn primary" type="button" disabled={busy} onclick={() => startPin('edit', skill.id)}>Save…</button>
                <button class="btn" type="button" onclick={() => (editing = null)}>Cancel</button>
              </div>
            {:else}
              <p class="text">{safeText(skill.description, 200)}</p>
              <p class="hint">{skill.triggers.map((t) => safeText(t, 80)).join(' · ')}</p>
              <ol class="steps">
                {#each skill.steps as step, i (i)}
                  <li><span class="mono">{safeText(step.tool, 32)}</span> — {safeText(step.instruction, 160)}</li>
                {/each}
              </ol>
              <div class="row-actions">
                {#if skill.status === 'draft'}
                  <button class="btn primary" type="button" disabled={busy} onclick={() => startPin('approve', skill.id)}>Approve…</button>
                  <button class="btn" type="button" disabled={busy} onclick={() => void run(() => store.rejectSkill(skill.id))}>Reject</button>
                {/if}
                {#if skill.status === 'active' || skill.status === 'stale'}
                  <button class="btn" type="button" disabled={busy} onclick={() => void run(() => store.disableSkill(skill.id, true))}>Disable</button>
                {/if}
                {#if skill.status === 'disabled'}
                  <button class="btn" type="button" disabled={busy} onclick={() => void run(() => store.disableSkill(skill.id, false))}>Enable</button>
                {/if}
                {#if skill.status === 'archived'}
                  <button class="btn" type="button" disabled={busy} onclick={() => void run(() => store.restoreSkill(skill.id))}>Restore</button>
                {/if}
                {#if skill.status !== 'archived'}
                  <button class="btn" type="button" disabled={busy} onclick={() => startEdit(skill)}>Edit…</button>
                {/if}
                <button class="btn danger" type="button" disabled={busy} onclick={() => startPin('delete', skill.id)}>Delete…</button>
              </div>
            {/if}
          </li>
        {/each}
      </ul>
    {/if}
  {/snippet}

  {#if duplicates.length > 0}
    <h3 class="group">Possible duplicates</h3>
    <p class="hint">Suggestions only. Nothing is merged or deleted.</p>
    <ul class="rows" aria-label="Possible duplicate skills">
      {#each duplicates as row (row.id)}
        <li class="row">
          <p class="text">{safeText(row.left_name, 40)} and {safeText(row.right_name, 40)} look alike.</p>
          <div class="row-actions">
            <button class="btn" type="button" disabled={busy} onclick={() => void run(() => store.dismissDuplicate(row.id))}>Dismiss</button>
          </div>
        </li>
      {/each}
    </ul>
  {/if}

  {@render group('Pending drafts', pending)}
  {@render group('Active', active)}
  {@render group('Stale', stale)}
  {@render group('Disabled', disabled)}
  {@render group('Archived', archived)}
  {#if listed?.truncated}<p class="hint">Showing the first {skills.length} skills.</p>{/if}
{/if}

{#if note}<p class="hint" role="status">{note}</p>{/if}

<div class="actions">
  {#if !store.privacy.on}
    <button class="btn" type="button" disabled={busy} onclick={() => void refresh()}>Refresh</button>
  {/if}
</div>

{#if pinAction}
  <PinDialog
    title={pinAction === 'approve' ? 'PIN to approve a skill' : pinAction === 'edit' ? 'PIN to edit a skill' : 'PIN to delete a skill'}
    hint="Your PIN is checked by the Pi. The skill stays on this ATLAS."
    ongranted={() => void finishPin()}
    oncancel={() => {
      pinAction = null;
      pinId = null;
    }}
  />
{/if}

<style>
  .lead {
    margin: 0 0 6px;
    font-size: 0.82rem;
    color: var(--muted);
  }
  .hint {
    margin: 4px 0 0;
    font-size: 0.78rem;
    color: var(--muted);
  }
  .group {
    margin: 12px 0 4px;
    font-size: 0.78rem;
    letter-spacing: 0.08em;
    text-transform: uppercase;
    color: var(--muted);
    font-weight: 600;
  }
  .rows {
    list-style: none;
    margin: 8px 0 0;
    padding: 0;
    display: grid;
    gap: 8px;
    max-height: 28vh;
    overflow-y: auto;
  }
  .row {
    border: 1px solid var(--line, rgba(120, 160, 190, 0.25));
    border-radius: 6px;
    padding: 8px 10px;
  }
  .row.draft {
    border-color: var(--warn, #e0a040);
  }
  .row.off {
    opacity: 0.75;
  }
  .meta {
    display: flex;
    gap: 6px;
    font-size: 0.72rem;
    color: var(--muted);
  }
  .badge {
    text-transform: uppercase;
    letter-spacing: 0.08em;
    color: var(--accent);
  }
  .text {
    margin: 4px 0;
    white-space: pre-wrap;
    overflow-wrap: anywhere;
  }
  .steps {
    margin: 4px 0 0 1.1rem;
    padding: 0;
    font-size: 0.8rem;
  }
  .row-actions,
  .actions {
    display: flex;
    gap: 8px;
    justify-content: flex-end;
    flex-wrap: wrap;
    align-items: center;
    margin-top: 8px;
  }
  textarea {
    width: 100%;
    resize: vertical;
  }
</style>
