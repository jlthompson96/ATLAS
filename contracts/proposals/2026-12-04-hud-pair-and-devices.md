# Proposal: pair a new device and manage devices from the HUD

- **Date:** 2026-12-04
- **Author:** Claude Code session with the owner (branch `feat/hud-pair-device`)
- **Contracts:** `contracts/events.v1.schema.json` (now 1.9.0); the code catalogue and a new "Devices from the HUD" rule in `contracts/README.md`
- **Bumps:** events.v1 MINOR to **1.10.0** (four new client messages, three new server messages, two new codes; all additive). services.md: no change (atlas-ui already owns the pairing and device files; no new socket, user or port).
- **Status:** Approved by the owner 2026-12-04, as written. Applied in events.v1 1.10.0. Field names `pairing_code` and `device_name` were fixed while applying (see the note in §1); the meaning is unchanged. Added at implementation: revoking a device (HUD or CLI) also cancels the codes it made, so a lost phone's code can't outlive it; and `redact_for_log` now follows `$ref` to a sensitive definition (it only read the flag on the property itself, so `device_name` reached a debug log in the first test run). After the security review (2026-12-04): a revoked device's frames are refused until its connection closes, a code from a device revoked since never redeems, a revoke closes all of the device's connections together, device names lose control characters, and waiting codes count toward the 32-device limit.

## What

Today a pairing code comes only from the Pi's console or the owner's SSH session (`ui-devices.sh pair`), and devices are listed and revoked the same way. This adds both to the HUD, on a device that is already paired as `remote`:

- **Settings → Devices → Pair a new device:** pick a role (and optionally a name), enter the PIN, and the HUD shows a one-time code with a countdown. Type it into `/pair` on the new device, exactly as today. The dialog then says "Paired ✓".
- **Settings → Devices:** every paired device (name, role, when it was paired, online now, "this device"), each with **Revoke** behind the PIN.

The CLI keeps working unchanged. It's still how the first device is paired, and the way back in if every remote device is lost.

### 1. events.v1 1.10.0

**Client → server.** Each is answered by `request.result`.

| Type | Payload | Needs | On success |
|---|---|---|---|
| `pairing.create` | `role`: `"kiosk" \| "remote"`; optional `device_name` (string, 1–40 chars, `x-atlas-sensitive`, free text); `step_up_token` (as in `portfolio.import.decide`, sensitive) | `can_approve`; not in privacy mode; step-up | `pairing.code` to this device |
| `pairing.cancel` | `code_id: Id` | `can_approve` | The code stops working at once |
| `device.list` | `Empty` | `can_approve`; not in privacy mode | `devices.listed` to this device |
| `device.revoke` | `device_id: Id`; `step_up_token` | `can_approve`; step-up | The device's connections close; `devices.listed` to this device |

**Server → client.** These go only to the device that asked, never in `sync.snapshot`, and are withheld while that device is in privacy mode (added to the server's privacy filter, like `portfolio.preview`).

- **`pairing.code`** `{code_id: Id, pairing_code, role, device_name?, expires_at}`. `pairing_code` matches `^[A-HJ-NP-Z2-9]{4}-[A-HJ-NP-Z2-9]{4}$` (the existing alphabet: no 0/O/1/I) and is `x-atlas-sensitive`. `expires_at` is the end of the code's 10 minutes.
- **`pairing.redeemed`** `{code_id: Id, device: DeviceEntry}`: the code this device created was just used, and this is the new device. Sent to every connection of the creating device.
- **`devices.listed`** `{devices: DeviceEntry[]}` (≤ 32, the registry's limit), revoked devices left out.

`DeviceEntry` is `{device_id: Id, role, device_name?: string ≤ 40, paired_at: EpochMs, online: boolean, this_device: boolean}`. `online` means it has an open `/ws/events` connection now. The HUD renders `device_name` as plain text only.

Field names: log redaction works by field name (`redact_for_log`), so the code is `pairing_code` and the name is `device_name`, both `x-atlas-sensitive`. Naming them `code` or `label` would redact every error code, quote label and source label in the logs too.

**Codes.** New:

- `UNKNOWN_DEVICE`: `device.revoke` names a device that isn't paired (never was, or already revoked).
- `DEVICE_LIMIT`: `pairing.create` while 32 devices are paired (the registry's limit). Revoke one first.

Reused:

- `FORBIDDEN_DEVICE`: not `can_approve`; or `device.revoke` naming the device that sent it.
- `STEP_UP_REQUIRED`, `PRIVACY_MODE`.
- `RATE_LIMITED`: more than 3 `pairing.create` in 10 minutes from one device, or 8 unused codes already waiting (the store's existing limit).
- `EXPIRED`: `pairing.cancel` for a code that was used, expired, cancelled, or made by another device. One answer for all four, so it doesn't reveal another device's codes.

### 2. Rules in `contracts/README.md` ("Devices from the HUD", since events.v1 1.10.0)

- Only a device with `can_approve` (a remote device; the kiosk is view-only, AP-4). `pairing.create` and `device.revoke` need a step-up token, spent once (`stepup.consume`), as for an import.
- `pairing.create` and `device.list` are refused in privacy mode (`PRIVACY_MODE`): privacy mode means someone else may be looking at the screen. `pairing.cancel` and `device.revoke` are allowed (they only take access away). When privacy mode turns on while a code is shown, the HUD hides it and sends `pairing.cancel`.
- A device can't revoke itself (`FORBIDDEN_DEVICE`): that would be the easy way to lock yourself out. Use another device or the CLI.
- The code is shown once: it isn't stored by the HUD, it isn't in `sync.snapshot`, and it is never logged (`x-atlas-sensitive`). atlas-ui stores only its hash, as today, plus its id, role, device name and the creating device's id.
- A code made in the HUD works exactly like one from the CLI: single use, 10 minutes, redeemed at `/pair` with the existing per-address and global lockouts.
- Revoking takes effect at once: the device's open connections close (they already close within seconds when the CLI revokes).

### 3. What doesn't change

- `/pair`, `/api/pair`, the cookie, the token format and the CLI (`pair`, `devices`, `revoke`).
- services.md: atlas-ui already writes `pairing.json` and `devices.json` in its state directory. No new socket, credential or port.

## Why

- Pairing a phone or laptop today needs an SSH session to the Pi. Doing it from a device that's already paired is as easy as an email link, sends nothing to the cloud, and keeps T7 where it is: a new device still needs a code that only an already-trusted device (or the Pi) can produce.
- Revoking from the HUD makes a lost phone a 10-second fix from any other device, instead of an SSH session.

## Security notes

- **Who can mint a device.** Someone holding a paired remote device *and* knowing the PIN could pair another device. They could already approve actions with that pair, so this is not a new level of access. The devices list makes an unexpected device easy to spot and revoke, and the CLI still works if every remote device is lost.
- **Revoking needs the PIN** so a borrowed, unlocked phone can't lock the owner out of their other devices.
- **No new way in from outside.** `/pair` is unchanged and still the only unauthenticated endpoint. The new messages travel over an already-authenticated WebSocket.
- **Rate limits** stop a script on a paired device from filling the code store (3 creates per 10 minutes; 8 waiting codes at most, as today).
- **Logging**: code ids, device ids, roles and outcomes. Never the code or the device name.

## Not in this change

- **Audit records.** audit-record 1.2.0 already pins `auth` events `device_paired` and `device_revoked` to atlas-ui, but atlas-ui writes no audit records yet, for the CLI path either. Wiring atlas-ui to `audit.sock` is a separate change that would cover both paths.
- **Renaming a device or changing its voice permission** from the HUD. The CLI keeps `voice`.

## Alternatives considered

- **Email the code (option B).** Needs a new path into atlas-executor that skips approval, makes the Gmail account a key to ATLAS, and sends the code through Google. The owner chose this proposal instead.
- **No PIN on `pairing.create`.** Simpler, but then anyone holding an unlocked paired phone could add a device.

## Who is affected

| Component | Change |
|---|---|
| atlas-ui | Handles the four messages (`session.py`); `PairingStore` keeps an id, device name and creator per code, can cancel one, and tells atlas-ui who made a redeemed code; `UiServer` sends `pairing.redeemed`, lists devices with `online`, and closes a revoked device's connections at once; privacy filter withholds the three new server messages. |
| Mock server | Handles the four messages against an in-memory device list (PIN `0000`); a scenario-free flow so the HUD can be built against it. |
| HUD | **Settings → Devices**: device list with Revoke, Pair a new device dialog (role, name, PIN, code with countdown, Cancel, Paired ✓). Types regenerated. |
| Docs | `docs/runbooks/ui-on-pi.md` step 8 and the README mention the HUD path. |
| Tests | Contract tests (messages, codes, sensitive fields, catalogue); session tests (kiosk refused, step-up, privacy, rate limit, self-revoke, unknown device, cancel by another device); server test (redeem notifies the creator; revoke closes the connection); HUD tests for the dialog and list. |

## Migration

None: all additive. A 1.9.0 HUD never sends the new messages. Codes already in `pairing.json` (no id, name or creator) still redeem; they just notify no one.
