// @vitest-environment jsdom
import { afterEach, describe, expect, it } from 'vitest';
import Transcript from '../src/lib/panels/Transcript.svelte';
import { frame, mountHud, q, settle, snapshot, type Harness } from './helpers';

const row = () => q(document.body, '[data-testid="working"]');

describe('the thinking row in the conversation', () => {
  let h: Harness | undefined;
  afterEach(() => h?.cleanup());

  it('shows from thinking until the first text of the reply', async () => {
    h = mountHud(Transcript, { snapshot: snapshot() });
    await settle();
    expect(row()).toBeNull();
    h.store.apply(frame('transcript.final', { utterance_id: 'u1', role: 'user', text: 'hello', source: 'text' }));
    h.store.apply(frame('state.changed', { state: 'thinking' }));
    await settle();
    expect(row()?.textContent).toContain('Thinking');
    expect(row()?.closest('[role="log"]')).not.toBeNull();
    expect(row()?.getAttribute('aria-hidden')).toBe('true'); // LiveRegions announces the state
    h.store.apply(frame('assistant.delta', { utterance_id: 'a1', text: 'Good' }));
    await settle();
    expect(row()).toBeNull();
  });

  it('goes away when the turn ends without a streamed reply', async () => {
    h = mountHud(Transcript, { snapshot: snapshot({ state: { state: 'thinking' } }) });
    await settle();
    expect(row()).not.toBeNull();
    expect(document.body.textContent).not.toContain('No conversation yet');
    h.store.apply(frame('state.changed', { state: 'idle' }));
    await settle();
    expect(row()).toBeNull();
  });

  it('says so while the desktop is being woken', async () => {
    h = mountHud(Transcript, {
      snapshot: snapshot({ state: { state: 'waking_host', wake: { stage: 'link', elapsed_ms: 1000, deadline_ms: 120_000 } } })
    });
    await settle();
    expect(row()?.textContent).toContain('Waking the desktop');
  });

  it('still shows in privacy mode, without the transcript', async () => {
    h = mountHud(Transcript, { snapshot: snapshot({ state: { state: 'thinking' }, privacy: { on: true, reason: 'user' } }) });
    await settle();
    expect(row()).not.toBeNull();
    expect(q(document.body, '[role="log"]')).toBeNull();
  });
});
