# Runbook: read-only Gmail and Calendar on your Mac

Source: PLAN §2.10 (R-MAIL: Gmail API, split grants, Testing status, weekly re-authorization), §2.15 (R-CAL: `calendar.readonly` in the same read grant), contracts/services.md (`atlas-google`: the read grant only). Code: `backend/atlas/integrations/google/`.

This is the Phase 4 proof of concept on the Mac for **read**, plus Phase 6 E4 for **send**. Read access is `gmail.readonly` and `calendar.readonly`. Sending uses a **separate** OAuth grant (`gmail.send` only) in a different Keychain item; never `gmail.compose`. Details: [phase6-dev.md](phase6-dev.md).

**Decision recorded 2026-11-30 (owner):** PLAN §7.0 keeps real OAuth tokens off the Mac. For this PoC the owner chose to authorize on the Mac, with the token in the macOS Keychain (encrypted at rest, never a plain file), read scopes only, and Google's 7-day expiry. It moves to the Pi (systemd-creds, `google-read-refresh-token`) when atlas-google is deployed there.

**What the Keychain does and doesn't protect** (review S1): it keeps the token off disk in plain form (a copied home folder or backup doesn't contain it readable). It does **not** keep it from other programs running as you: items written with `/usr/bin/security` can be read back by any process of your user without a prompt. The real limits on a stolen token are its scopes (read only) and Google's 7-day expiry; and `revoke` ends it at once.

## Privacy rules (read once)

- Your client file, tokens, and any email or calendar content **never go into a chat, an issue or the repository**. If something fails, share the error code or the command's last line, not data.
- ATLAS keeps mail and calendar **in memory only**: no bodies, subjects or events are written to disk (§2.7). The panels show metadata; the model sees items only through the taint-isolated reader.
- Subjects, senders, event titles and bodies are **untrusted text**: shown as plain text, never followed as instructions (RT-1..7).

## One-time setup in Google Cloud (about 10 minutes)

Google renames these screens now and then; the steps stay the same.

1. Go to <https://console.cloud.google.com/>, signed in as the Google account whose mail and calendar ATLAS should read. Create a project, e.g. **atlas-home**.
2. **APIs & Services → Library**: enable **Gmail API** and **Google Calendar API**.
3. **Google Auth Platform** (older name: *OAuth consent screen*):
   - **Branding:** app name *ATLAS*, your address as support and developer contact. No logo, no domains.
   - **Audience:** user type **External**, publishing status **Testing**. Under **Test users**, add your own Google address, and nobody else.
   - **Data Access:** add `https://www.googleapis.com/auth/gmail.readonly` and `https://www.googleapis.com/auth/calendar.readonly` for read. For E4 send, also add `https://www.googleapis.com/auth/gmail.send`. Do **not** add `gmail.modify` or `gmail.compose` (`compose` can create mailbox drafts and send).
4. **Clients → Create client:** application type **Desktop app**, name *ATLAS Mac*. Download the JSON (`client_secret_….json`). Keep it out of the repository, e.g. in `~/Downloads`; the next step copies it into the Keychain and you can delete the file.

Why **Testing**: Google expires the refresh token 7 days after you consent, so a copied token is useless within a week (§2.7). The price is re-authorizing once a week (below). Publishing the app would need Google's security assessment for `gmail.readonly` (a restricted scope) and would make tokens long-lived: don't.

## Connect ATLAS (in your own terminal)

```sh
cd ~/Documents/Dev/ATLAS/backend
.venv/bin/python -m atlas.integrations.google setup ~/Downloads/client_secret_*.json   # stores the client in the Keychain
rm ~/Downloads/client_secret_*.json                                                    # optional: the Keychain has it now
.venv/bin/python -m atlas.integrations.google authorize                                # opens your browser (read)
.venv/bin/python -m atlas.integrations.google authorize-send                           # optional E4: send grant only
.venv/bin/python -m atlas.integrations.google status                                   # counts and expiry only
```

`authorize` opens Google's consent page in your browser. Expect **"Google hasn't verified this app"**: that's your own Testing app; choose *Continue*. Check that it asks only to **read** your email and **see** your calendars, then allow. The browser returns to `http://127.0.0.1:<port>/` on this Mac, ATLAS exchanges the code (PKCE, state checked) and stores the refresh token in the Keychain. Nothing is printed except "Authorized (read) until about <date> (Google's 7-day Testing limit)." and a line about the running dev server.

`authorize-send` is a **second** consent for `gmail.send` only (stored as `atlas.google.send`). Same Google account as the read grant. Start the server with `--google-send` to use it ([phase6-dev.md](phase6-dev.md)).


## Run it

```sh
.venv/bin/python -m atlas.ui_server.dev --voice --lan --google \
  --backend lmstudio --base-url http://127.0.0.1:1234 --model google/gemma-4-e4b --reasoning-effort none --no-hostd
```

- **Email panel:** unread count and the latest messages (sender, subject, time), refreshed every 2 minutes. Privacy mode: the count only.
- **Calendar panel:** the next 7 days, refreshed every 5 minutes. Privacy mode: the next event's time only.
- **Ask:** "any unread email?", "what's on my calendar tomorrow?", then "summarize it". With `--google` the sample "Dana" message is left out. A subject or sender the model mentions is shown in quotes and flagged untrusted; a whole message is read only by the isolated reader. The next turn sees that conversation (the references, not the quoted text). Nothing is sent.
- **Weekly: Reconnect in the HUD** (events.v1 1.8.0). From 24 h before the token expires the Email and Calendar panels say *expiring* (after, *expired*), ATLAS raises a `GOOGLE_REAUTH_DUE` alert ("Google sign-in ends within 24 h", then "has ended"), and the panels show **Reconnect** on any device that may approve actions (not the kiosk).
  1. Press **Reconnect**, then **Open Google sign-in**. Check it asks only to **read** email and **see** calendars; allow.
  2. **On this Mac:** the tab says "Google is reconnected" and the HUD shows *Google is reconnected … until …*. Done.
  3. **On a phone or another computer:** the tab ends on a page that won't load (`http://127.0.0.1:…`). Copy that tab's whole address, paste it into the HUD, press **Finish** and enter your PIN.
  - It must be the **same Google account**: a different one is refused and revoked (to switch accounts: `revoke`, then `authorize` in the terminal). The flow lasts 10 minutes; the pasted address is single-use and useless without the secret ATLAS holds for that flow.
  - The terminal still works too: `authorize` (two clicks); a running dev server picks it up at its next mail check (within 2 minutes).

## Revoke

```sh
.venv/bin/python -m atlas.integrations.google revoke    # revokes at Google and deletes the Keychain items
```

Or at <https://myaccount.google.com/permissions> → ATLAS → Remove access. Part of the theft runbook once this runs on the Pi.

## Not done yet

- HUD reconnect for the **send** grant (read reconnect exists; send renew is still `authorize-send` in the terminal).
- On the Pi: where the weekly-renewed tokens live (systemd-creds / writable encrypted store); `google-send-refresh-token` for `atlas-executor`.
- atlas-google on the Pi: unit, systemd-creds, egress through `atlas-egress` (allowlist in services.md §3), packet capture for the final host list.
- Mail that leaves the 7-day window and cancelled events stay in atlas-core's in-memory index until a restart (there's no `items.remove` yet), so ATLAS could still mention a cancelled meeting that day.
