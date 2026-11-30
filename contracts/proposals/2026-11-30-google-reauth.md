# Proposal: reconnect Google from the HUD (weekly re-authorization)

- **Date:** 2026-11-30
- **Author:** Claude Code session with the owner (Phase 4, Gmail and Calendar on the Mac)
- **Contracts:** `contracts/events.v1.schema.json` (now 1.7.0), `contracts/services.md` (now 1.7.2), the code catalogue and a new "Google sign-in" note in `contracts/README.md`
- **Bumps:** events.v1 MINOR to **1.8.0** (one new client message, one new server message, new codes; all additive); services.md MINOR to **1.8.0** (new listener `google.sock`)
- **Status:** Approved by the owner 2026-11-30, applied in events.v1 1.8.0 and services.md 1.8.0. Owner decision taken 2026-11-30: paste the redirect address (works from any device), finishing on its own when the browser is on the same machine as atlas-google. Amended at implementation, approved by the owner 2026-11-30: `google.sock` also answers `reauth.status` (read-only), which atlas-ui polls every 2 s for a flow that can finish on its own; none of the listed operations could report a same-machine finish.

## What

PLAN §2.10 (R-MAIL): the Google project stays in Testing, so the read grant (`gmail.readonly` + `calendar.readonly`) dies 7 days after consent. "The HUD posts a 'Re-authorize Google' pending item 24 h before expiry … one flow from a LAN browser through the HUD … the exact OAuth redirect setup is fixed in a Phase 4 spike." This is that setup.

**The constraint.** Google's OAuth client for an installed app (the one ATLAS uses, with PKCE) only redirects to a loopback address, `http://127.0.0.1:<port>/`. A web-app client would need an HTTPS redirect on a public domain; `.local` names and LAN IPs are refused. So a browser that isn't on the machine running atlas-google can't be sent back to ATLAS. Instead, the browser lands on a page that doesn't load, and you paste its address into the HUD. The address carries a one-time code that is useless without the PKCE verifier held only in atlas-google's memory.

### 1. The flow

1. 24 h before expiry, atlas-google raises the `GOOGLE_REAUTH_DUE` alert (code already in the catalogue), and the Email and Calendar panels show `auth.status: "expiring"` (already in 1.0.0). On a device that may reconnect, the HUD offers **Reconnect Google** next to the chip and on the alert.
2. **Start.** The HUD sends `google.reauth {step: "start"}`. atlas-google makes a PKCE verifier, `state` and a random redirect port, and answers with a consent URL. atlas-ui sends `google.reauth.state {flow_id, state: "consent", consent_url, expires_at}` to that device only.
3. The HUD opens `consent_url` in a new tab. You approve in Google. The tab lands on `http://127.0.0.1:<port>/?state=…&code=…&scope=…` and shows "can't connect".
4. **Finish.** You copy that address and paste it into the HUD with your PIN. The HUD sends `google.reauth {step: "finish", flow_id, redirect_url, step_up_token}`. atlas-google checks `state`, exchanges the code (PKCE), checks the scopes exactly (as today) and checks the account (below). It stores the grant and republishes both panels with `auth.status: "ok"`. The device gets `request.result ok` and `google.reauth.state {state: "done", expires_at: <new grant expiry>}`.
5. **Same machine (the Mac today).** atlas-google also listens on that loopback port while the flow is open, so when the browser is on the same machine the redirect lands there and the flow finishes on its own. The device gets `google.reauth.state {state: "done"}` with no paste or PIN: the PIN guards the pasted code, and a browser on the machine itself already has the owner's access. **Only in the dev server on the Mac.** On the Pi no browser that may reconnect runs on the Pi (the kiosk can't), so atlas-google opens no listener there and the flow is paste only.
6. **Cancel.** `google.reauth {step: "cancel", flow_id}` drops the flow. So does a new `start`, and 10 minutes passing.

### 2. events.v1 1.8.0

**Client → server: `google.reauth`**, answered by `request.result`:

| `step` | Other fields | Effect |
|---|---|---|
| `start` | none | Opens a flow (replacing any open one). `google.reauth.state {state: "consent"}` follows, to this device only. |
| `finish` | `flow_id: Id`, `redirect_url` (string, ≤ 2048, `x-atlas-sensitive`), `step_up_token` (as in `portfolio.import.decide`, sensitive) | Completes the flow as in step 4. |
| `cancel` | `flow_id: Id` | Drops the flow. |

**Server → client: `google.reauth.state`**, to the device that started the flow only, never in `sync.snapshot`:

- `flow_id: Id`; `state`: `"consent" | "done" | "failed"`.
- `consent` carries `consent_url`, a string matching `^https://accounts\.google\.com/o/oauth2/v2/auth\?` (≤ 2048), and `expires_at` (the flow's end, 10 minutes). The HUD opens it only if it matches that pattern (it is built by atlas-google, never from third-party text).
- `done` carries `expires_at`: the new grant's expiry.
- `failed` carries `code` (below), for the same-machine finish that has no `request.result` to answer.

**Who may reconnect:** a device with `can_approve` (`FORBIDDEN_DEVICE` otherwise, so not the kiosk by default, AP-4). The `finish` step needs a step-up token (`STEP_UP_REQUIRED`); `start` and `cancel` don't. Privacy mode doesn't block it (nothing private is shown). At most 5 `start` in 10 minutes per device (`RATE_LIMITED`).

**Codes** (catalogue, `request.result` and `google.reauth.state`): new ones are listed first.

- `REAUTH_INVALID` (new): the pasted address isn't a `127.0.0.1` redirect carrying this flow's `state` and a code, or Google returned `error=…`. `message` says which, never the value.
- `UNKNOWN_FLOW` (new): no open flow with that id. It ended, was replaced, or was cancelled.
- `GOOGLE_REFUSED` (new): the code exchange failed, or the grant's scopes aren't exactly the two (the grant is revoked at once, as today).
- `ACCOUNT_CHANGED` (new): the new grant is for a different Google account than the current one. It's revoked and nothing changes: switching accounts stays a terminal action (`revoke`, then `authorize`).
- Reused: `EXPIRED` (the flow's 10 minutes passed), `FORBIDDEN_DEVICE`, `STEP_UP_REQUIRED`, `RATE_LIMITED`, `NOT_AVAILABLE` (atlas-google unreachable, or not set up: no OAuth client yet).

### 3. services.md 1.8.0

- **Listener** `/run/atlas/google.sock`, served by `atlas-google`, clients `atlas-ui` only; socket group `atlas-ui`. Newline JSON, one request per connection; peer identity from `SO_PEERCRED`.
  - Operations: `reauth.start`, `reauth.finish` (the redirect address), `reauth.cancel`, `reauth.status` (read-only; added at implementation), `ping`.
  - Answers: `{"ok": true, ...}` or `{"ok": false, "code", "message"?}` with the codes above and `INVALID_MESSAGE`.
  - The pasted address, the code, the PKCE verifier and the tokens stay in atlas-google's memory and are never logged.
  - atlas-ui consumes the step-up token through `core.sock` (`stepup.consume`, as for the import) before forwarding `finish`. The token never reaches atlas-google.
- **No new port on the Pi.** The loopback redirect listener of step 5 exists only in the Mac dev server.
- **atlas-google → atlas-core:** `alert.publish` on `core.sock`, limited to the code `GOOGLE_REAUTH_DUE` for this peer. core.sock's operations aren't listed per peer in services.md; this records the addition.

### 4. Account pinning

On every grant (terminal `authorize` and HUD reconnect), atlas-google reads the mailbox address with `GET gmail/v1/users/me/profile`. That's allowed by `gmail.readonly`, so no new scope is needed. It keeps the address's SHA-256 with the grant, never the address itself. A reconnect whose address hash differs is refused with `ACCOUNT_CHANGED`. A grant stored before this change has no hash: the first renewal records it (trust on first use).

## Why

- On the Mac today a lapsed grant needs a terminal. On the Pi there's no terminal you'd use weekly. PLAN §2.10 asks for the HUD flow, and D6 accepted weekly re-authorization on condition that it's one short flow.
- Pasting works from any device (phone, desktop, Mac) with one client type and no public domain. Finishing on its own on the Mac keeps the common case to two clicks.

## Security notes

- **The code alone is useless.** It's bound to the PKCE verifier in atlas-google's memory, single-use, and the flow lives 10 minutes. `state` is checked before anything is sent to Google.
- **PIN on the pasted finish.** A stolen paired phone could otherwise link the thief's own mailbox, filling ATLAS with mail written by an attacker (still untrusted and quarantined, but still new injection material). Account pinning blocks that too.
- **Exactly the two scopes**, as today. Anything more or less is revoked and refused (`GOOGLE_REFUSED`).
- **Consent URL**: built by atlas-google from fixed parts. The HUD checks its prefix before opening it, so a compromised atlas-ui can't turn the button into a link to anywhere.
- **Logging**: flow ids, steps, codes and timings only. Never the URL, code, state, verifier, token or mailbox address (or its hash).
- **Audit** (on the Pi): `auth` event `oauth_renewed` by atlas-google, already pinned to it (audit-record 1.2.0).

## Open for the Pi (not decided here)

**Where the renewed token lives.** services.md §4 lists `google-read-refresh-token` as a systemd credential. Those are written at provisioning, and atlas-google can't rewrite them each week. Before atlas-google moves to the Pi it needs a writable store: for example a file in its `StateDirectory`, encrypted with a key from systemd-creds. That will be a separate services.md proposal. On the Mac the token stays in the Keychain, as today.

## Alternatives considered

- **Terminal only plus a reminder:** smallest, but no use on the Pi; declined by the owner.
- **Mac-only button (loopback only):** has to be redone for the Pi and phones; declined.
- **Web-app OAuth client with a public HTTPS redirect:** would need a public domain and something on the internet receiving codes; against the design.
- **Device authorization flow (TV-style code):** Google doesn't allow Gmail scopes in it.

## Who is affected

| Component | Change |
|---|---|
| atlas-google | Re-auth flows (start, finish from a pasted address, loopback finish in dev, cancel, 10-min expiry, one at a time); `google.sock`; account hash; `GOOGLE_REAUTH_DUE` alert once when expiring and once when expired. |
| atlas-core | `alert.publish` for atlas-google, limited to `GOOGLE_REAUTH_DUE`. |
| atlas-ui | Handles `google.reauth` (device, rate and step-up checks), forwards it to `google.sock`, sends `google.reauth.state` to the asking device. |
| HUD | Reconnect button on the Email and Calendar auth chips and on the alert (devices with `can_approve`); a small dialog: open Google, paste address plus PIN, done. Types regenerated. |
| Mock server | Handles `google.reauth` with a canned flow (any `127.0.0.1` address with the right `state` succeeds). |
| CLI | `authorize` records the account hash; otherwise unchanged. |
| Tests | Contract tests (messages, codes, catalogue); flow tests (state, PKCE, expiry, replacement, scopes, account change, step-up, kiosk, rate); HUD dialog. |

## Migration

None: all additive. A 1.7.0 HUD never sends `google.reauth`; reconnecting in the terminal keeps working.
