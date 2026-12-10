// @vitest-environment jsdom
import { describe, expect, it } from 'vitest';
import { HudStore } from '../src/lib/state/hud.svelte';
import { downloadMarkdown } from '../src/lib/ui/download';
import { FakeTransport, NOW, frame, snapshot } from './helpers';

/** Settings → Export memories (.md): PIN, then a download. events.v1 1.14.0. */

const TOKEN = 'tok_abcdefghijklmnop';
const SECRET = 'the gate code is 2468';
const MARKDOWN = `# ATLAS memories\n\n## Untrusted\n\n\`\`\`untrusted\n${SECRET}\n\`\`\`\n`;

function rig(role: 'remote' | 'kiosk' = 'remote') {
  const store = new HudStore(() => NOW);
  const transport = new FakeTransport(store);
  store.attach(transport);
  store.apply(
    frame(
      'sync.snapshot',
      snapshot({
        device: {
          device_id: 'dev-remote',
          role,
          can_approve: role === 'remote',
          can_unlock_portfolio: role === 'remote'
        }
      })
    )
  );
  transport.reply = (type, _payload, seq) => {
    const ok = frame('request.result', { ref_seq: seq, ok: true });
    if (type === 'stepup.verify') return [frame('stepup.granted', { token: TOKEN, expires_at: NOW + 60_000 })];
    if (type === 'memory.export') {
      return [
        ok,
        frame('memory.exported', {
          format: 'markdown',
          markdown: MARKDOWN,
          filename: 'atlas-memories.md',
          count: 1,
          truncated: false
        })
      ];
    }
    return [ok];
  };
  return { store, transport };
}

describe('memory export from the store', () => {
  it('needs the PIN, sends format markdown, spends the token, and returns the file', async () => {
    const { store, transport } = rig();
    expect((await store.exportMemories()).code).toBe('STEP_UP_REQUIRED');
    expect(transport.last('memory.export')).toBeUndefined();
    await store.verifyPin('0000');
    const result = await store.exportMemories();
    expect(result.ok).toBe(true);
    expect(result.file).toEqual({ filename: 'atlas-memories.md', markdown: MARKDOWN, count: 1 });
    expect(transport.last('memory.export')?.payload).toEqual({ format: 'markdown', step_up_token: TOKEN });
    expect(store.stepUp).toBeNull();
    expect((await store.exportMemories()).code).toBe('STEP_UP_REQUIRED');
  });

  it('refuses a kiosk and privacy mode without asking core', async () => {
    const kiosk = rig('kiosk');
    await kiosk.store.verifyPin('0000');
    expect((await kiosk.store.exportMemories()).code).toBe('FORBIDDEN_DEVICE');
    expect(kiosk.transport.last('memory.export')).toBeUndefined();

    const { store, transport } = rig();
    await store.verifyPin('0000');
    store.apply(frame('privacy.mode', { on: true, reason: 'user' }));
    expect((await store.exportMemories()).code).toBe('PRIVACY_MODE');
    expect(transport.last('memory.export')).toBeUndefined();
  });
});

describe('Settings → Export memories (.md)', () => {
  it('a remote device asks for the PIN and downloads the file; a kiosk has no button', async () => {
    const { mountHud, settle } = await import('./helpers');
    const { default: SettingsMenu } = await import('../src/lib/ui/SettingsMenu.svelte');
    const downloads: { name: string; text: string }[] = [];
    const create = URL.createObjectURL;
    URL.createObjectURL = () => 'blob:memories';
    const click = HTMLAnchorElement.prototype.click;
    HTMLAnchorElement.prototype.click = function (this: HTMLAnchorElement) {
      downloads.push({ name: this.download, text: '' });
    };
    try {
      const kiosk = mountHud(SettingsMenu as never, {
        snapshot: snapshot({ device: { device_id: 'k', role: 'kiosk', can_approve: false, can_unlock_portfolio: false } }),
        props: { onclose: () => {} }
      });
      expect([...kiosk.target.ownerDocument.querySelectorAll('button')].some((b) => b.textContent?.includes('Export memories'))).toBe(
        false
      );
      kiosk.cleanup();

      const h = mountHud(SettingsMenu as never, {
        snapshot: snapshot({
          device: { device_id: 'dev-remote', role: 'remote', can_approve: true, can_unlock_portfolio: true }
        }),
        props: { onclose: () => {} }
      });
      h.transport.reply = (type, _payload, seq) => {
        const ok = frame('request.result', { ref_seq: seq, ok: true });
        if (type === 'stepup.verify') return [frame('stepup.granted', { token: TOKEN, expires_at: Date.now() + 60_000 })];
        if (type === 'memory.export') {
          return [
            ok,
            frame('memory.exported', {
              format: 'markdown',
              markdown: MARKDOWN,
              filename: 'atlas-memories.md',
              count: 1,
              truncated: false
            })
          ];
        }
        return [ok];
      };
      const doc = h.target.ownerDocument;
      const button = [...doc.querySelectorAll('button')].find((b) => b.textContent === 'Export memories (.md)');
      expect(button).toBeTruthy();
      button?.click();
      await settle();
      expect(doc.body.textContent).toContain('PIN to export memories');
      expect(h.transport.last('memory.export')).toBeUndefined();
      const pin = doc.querySelector<HTMLInputElement>('#pin-input');
      if (!pin) throw new Error('no PIN field');
      pin.value = '0000';
      pin.dispatchEvent(new Event('input', { bubbles: true }));
      pin.form?.requestSubmit();
      await settle(8);
      expect(h.transport.last('memory.export')?.payload).toMatchObject({ format: 'markdown', step_up_token: TOKEN });
      expect(downloads.map((d) => d.name)).toEqual(['atlas-memories.md']);
      expect(doc.body.textContent).not.toContain(SECRET);
      expect(doc.body.textContent).toContain('Downloaded atlas-memories.md (1 memory).');
      h.cleanup();
    } finally {
      URL.createObjectURL = create;
      HTMLAnchorElement.prototype.click = click;
    }
  });

  it('does not ask for the PIN while privacy mode is on', async () => {
    const { mountHud, settle } = await import('./helpers');
    const { default: SettingsMenu } = await import('../src/lib/ui/SettingsMenu.svelte');
    const h = mountHud(SettingsMenu as never, {
      snapshot: snapshot({
        device: { device_id: 'dev-remote', role: 'remote', can_approve: true, can_unlock_portfolio: true },
        privacy: { on: true, reason: 'user' }
      }),
      props: { onclose: () => {} }
    });
    try {
      [...h.target.ownerDocument.querySelectorAll('button')].find((b) => b.textContent === 'Export memories (.md)')?.click();
      await settle();
      expect(h.target.ownerDocument.body.textContent).toContain('Privacy mode is on');
      expect(h.target.ownerDocument.querySelector('#pin-input')).toBeNull();
      expect(h.transport.last('memory.export')).toBeUndefined();
    } finally {
      h.cleanup();
    }
  });
});

describe('downloadMarkdown', () => {
  it('uses the filename and does not leave the link in the page', () => {
    const names: string[] = [];
    const click = HTMLAnchorElement.prototype.click;
    HTMLAnchorElement.prototype.click = function (this: HTMLAnchorElement) {
      names.push(this.download);
    };
    try {
      downloadMarkdown('atlas-memories.md', 'hello');
      expect(names).toEqual(['atlas-memories.md']);
      expect(document.body.querySelector('a')).toBeNull();
    } finally {
      HTMLAnchorElement.prototype.click = click;
    }
  });
});
