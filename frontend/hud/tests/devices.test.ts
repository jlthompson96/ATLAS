// @vitest-environment jsdom
import { describe, expect, it } from 'vitest';
import type { DeviceEntry } from '../src/lib/generated/events';
import { HudStore, deviceLabel } from '../src/lib/state/hud.svelte';
import { FakeTransport, NOW, frame, snapshot } from './helpers';

/** Pair a new device and manage devices from the HUD (events.v1 1.10.0). */

const TOKEN = 'tok_abcdefghijklmnop';
const ME: DeviceEntry = { device_id: 'dev-000000000001', role: 'remote', paired_at: NOW - 86_400_000, online: true, this_device: true };
const KIOSK: DeviceEntry = { device_id: 'dev-000000000002', role: 'kiosk', device_name: 'Kitchen display', paired_at: NOW - 2 * 86_400_000, online: false, this_device: false };
const IPAD: DeviceEntry = { device_id: 'dev-000000000003', role: 'remote', device_name: 'iPad', paired_at: NOW, online: true, this_device: false };
const CODE = { code_id: 'pc-0011223344556677', pairing_code: 'K7QM-4XTR', role: 'remote' as const, device_name: 'iPad', expires_at: NOW + 600_000 };

function rig() {
  const store = new HudStore(() => NOW);
  const t = new FakeTransport(store);
  store.attach(t);
  store.apply(frame('sync.snapshot', snapshot({ device: { device_id: ME.device_id, role: 'remote', can_approve: true, can_unlock_portfolio: true } })));
  t.reply = (type, _payload, seq) => {
    const ok = frame('request.result', { ref_seq: seq, ok: true });
    if (type === 'stepup.verify') return [frame('stepup.granted', { token: TOKEN, expires_at: NOW + 60_000 })];
    if (type === 'pairing.create') return [ok, frame('pairing.code', CODE)];
    if (type === 'device.list') return [ok, frame('devices.listed', { devices: [ME, KIOSK] })];
    if (type === 'device.revoke') return [ok, frame('devices.listed', { devices: [ME] })];
    return [ok];
  };
  return { store, t };
}

describe('pairing a new device', () => {
  it('needs the PIN, sends the name trimmed, and spends the token once', async () => {
    const { store, t } = rig();
    expect((await store.createPairing('remote', '  iPad  ')).code).toBe('STEP_UP_REQUIRED');
    expect(t.last('pairing.create')).toBeUndefined();
    await store.verifyPin('0000');
    expect((await store.createPairing('remote', '  iPad  ')).ok).toBe(true);
    expect(t.last('pairing.create')?.payload).toEqual({ role: 'remote', device_name: 'iPad', step_up_token: TOKEN });
    expect(store.stepUp).toBeNull();
    expect(store.pairing).toEqual(CODE);
  });

  it('leaves an empty name out and cuts a long one to 40 characters', async () => {
    const { store, t } = rig();
    await store.verifyPin('0000');
    await store.createPairing('kiosk', '   ');
    expect(t.last('pairing.create')?.payload).toEqual({ role: 'kiosk', step_up_token: TOKEN });
    await store.verifyPin('0000');
    await store.createPairing('remote', 'x'.repeat(60));
    expect((t.last('pairing.create')?.payload.device_name as string).length).toBe(40);
  });

  it('shows Paired when the code is used, and adds the device to a loaded list', async () => {
    const { store } = rig();
    await store.listDevices();
    await store.verifyPin('0000');
    await store.createPairing('remote', 'iPad');
    store.apply(frame('pairing.redeemed', { code_id: CODE.code_id, device: IPAD }));
    expect(store.pairing).toBeNull();
    expect(store.paired).toEqual(IPAD);
    expect(store.devices?.map((d) => d.device_id)).toEqual([ME.device_id, KIOSK.device_id, IPAD.device_id]);
    expect(store.announcement).toBe('Paired iPad');
  });

  it('a resync keeps the code; privacy mode drops it and cancels it on the server', async () => {
    const { store, t } = rig();
    await store.listDevices();
    await store.verifyPin('0000');
    await store.createPairing('remote', 'iPad');
    store.apply(frame('sync.snapshot', snapshot({ device: { device_id: ME.device_id, role: 'remote', can_approve: true, can_unlock_portfolio: true } })));
    expect(store.pairing?.code_id).toBe(CODE.code_id);
    store.apply(frame('privacy.mode', { on: true, reason: 'inactivity' }));
    expect(store.pairing).toBeNull();
    expect(store.devices).toBeNull();
    expect(t.last('pairing.cancel')?.payload).toEqual({ code_id: CODE.code_id });
    store.apply(frame('pairing.code', CODE)); // a late frame while private is not shown
    expect(store.pairing).toBeNull();
  });

  it('Cancel code tells the server once', async () => {
    const { store, t } = rig();
    await store.verifyPin('0000');
    await store.createPairing('remote', '');
    await store.cancelPairing();
    await store.cancelPairing();
    expect(t.sent.filter((s) => s.type === 'pairing.cancel')).toHaveLength(1);
  });
});

describe('the device list', () => {
  it('lists, and revoke needs the PIN and is refused for this device', async () => {
    const { store, t } = rig();
    expect((await store.listDevices()).ok).toBe(true);
    expect(store.devices).toEqual([ME, KIOSK]);
    expect((await store.revokeDevice(ME.device_id)).code).toBe('FORBIDDEN_DEVICE');
    expect((await store.revokeDevice(KIOSK.device_id)).code).toBe('STEP_UP_REQUIRED');
    expect(t.last('device.revoke')).toBeUndefined();
    await store.verifyPin('0000');
    expect((await store.revokeDevice(KIOSK.device_id)).ok).toBe(true);
    expect(t.last('device.revoke')?.payload).toEqual({ device_id: KIOSK.device_id, step_up_token: TOKEN });
    expect(store.devices).toEqual([ME]);
    expect(store.stepUp).toBeNull();
  });

  it('names a device by what it was called, else its role', () => {
    expect(deviceLabel(KIOSK)).toBe('Kitchen display');
    expect(deviceLabel({ role: 'kiosk' })).toBe('Kiosk display');
    expect(deviceLabel({ role: 'remote' })).toBe('Unnamed device');
  });
});

describe('Settings → Devices', () => {
  it('only a device that can approve gets the Devices button', async () => {
    const { mountHud } = await import('./helpers');
    const { default: SettingsMenu } = await import('../src/lib/ui/SettingsMenu.svelte');
    for (const [role, shown] of [['remote', true], ['kiosk', false]] as const) {
      const dev = { device_id: 'd', role, can_approve: role === 'remote', can_unlock_portfolio: false };
      const h = mountHud(SettingsMenu as never, { snapshot: snapshot({ device: dev }), props: { onclose: () => {} } });
      try {
        const button = [...h.target.ownerDocument.querySelectorAll('button')].find((b) => b.textContent === 'Devices…');
        expect(!!button).toBe(shown);
      } finally {
        h.cleanup();
      }
    }
  });

  it('lists devices as plain text, asks for the PIN, then shows the code', async () => {
    const { mountHud, settle } = await import('./helpers');
    const { default: DevicesDialog } = await import('../src/lib/ui/DevicesDialog.svelte');
    const dev = { device_id: ME.device_id, role: 'remote' as const, can_approve: true, can_unlock_portfolio: true };
    const hostile: DeviceEntry = { ...KIOSK, device_name: '<img src=x onerror=alert(1)>' };
    const h = mountHud(DevicesDialog as never, { snapshot: snapshot({ device: dev }), props: { onclose: () => {} } });
    h.transport.reply = (type, _p, seq) => {
      const ok = frame('request.result', { ref_seq: seq, ok: true });
      if (type === 'device.list') return [ok, frame('devices.listed', { devices: [ME, hostile] })];
      if (type === 'pairing.create') return [ok, frame('pairing.code', { ...CODE, expires_at: Date.now() + 600_000 })];
      if (type === 'stepup.verify') return [frame('stepup.granted', { token: TOKEN, expires_at: Date.now() + 60_000 })];
      return [ok];
    };
    try {
      await settle();
      await h.store.listDevices();
      await settle();
      const doc = h.target.ownerDocument;
      expect(doc.body.textContent).toContain('<img src=x onerror=alert(1)>');
      expect(doc.querySelector('.devices img')).toBeNull();
      expect(doc.querySelectorAll('button[aria-label^="Revoke"]')).toHaveLength(1); // not on this device

      [...doc.querySelectorAll('button')].find((b) => b.textContent === 'Pair a new device')?.click();
      await settle();
      doc.querySelector<HTMLFormElement>('#pair-name')?.form?.requestSubmit();
      await settle();
      expect(doc.body.textContent).toContain('PIN to pair a device');
      expect(h.transport.last('pairing.create')).toBeUndefined();

      const pin = doc.querySelector<HTMLInputElement>('#pin-input');
      if (!pin) throw new Error('no PIN field');
      pin.value = '0000';
      pin.dispatchEvent(new Event('input'));
      pin.form?.requestSubmit();
      await settle(6);
      expect(h.transport.last('pairing.create')?.payload).toMatchObject({ role: 'remote', step_up_token: TOKEN });
      expect(doc.querySelector('.code')?.textContent).toBe('K7QM-4XTR');
    } finally {
      h.cleanup();
    }
  });
});
