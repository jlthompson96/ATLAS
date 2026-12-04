# Runbook: read-only Discord on your Mac

Source: PLAN §2.11 (R-DISC: official bot application, Message Content intent, channel allowlist, no self-bots), contracts/services.md (`atlas-discord`: the reader bot only). Code: `backend/atlas/integrations/discord/`.

This is the Phase 4 proof of concept on the Mac for **read**, plus Phase 6 for **pending-approval notices** and approved **`discord.post`**. ATLAS gets **read-only** access to channels you allowlist. The reader bot must not have Send Messages in any channel. A **separate** poster bot (different Discord application) posts notices and, with `--discord-post`, approved messages. Details: [phase6-dev.md](phase6-dev.md).

**Decision (Mac PoC, same pattern as Google):** PLAN §7.0 keeps real tokens off the Mac. For this PoC the owner authorizes on the Mac, with the bot token in the macOS Keychain (encrypted at rest, never a plain file), read-only bot permissions, and a mandatory channel allowlist. It moves to the Pi (systemd-creds `discord-reader-bot-token`) when atlas-discord is deployed there.

**What the Keychain does and doesn't protect** (same as google-dev.md): it keeps the token off disk in plain form. It does **not** keep it from other programs running as you. A Discord bot token **does not expire**; if it leaks, reset it in the Developer Portal at once (theft runbook).

**Mac vs Pi egress:** on the Mac the reader talks to `discord.com` directly (same exception as Google on the Mac). On the Pi it must go through `atlas-egress` (allowlist in contracts/services.md §3: `discord.com`, `gateway.discord.gg`).

## Privacy rules (read once)

- Your bot token and any Discord message content **never go into a chat, an issue or the repository**. If something fails, share the error code or the command's last line, not data.
- ATLAS keeps Discord content **in memory only**: no bodies or usernames are written to disk (§2.7). The panel shows metadata; the model sees items only through the taint-isolated reader.
- Usernames, channel names and message bodies are **untrusted text**: shown as plain text, never followed as instructions (RT-6, RT-7, threat T2).
- **Channel allowlist is mandatory.** The reader never polls a channel that is not on the list you stored at setup.

## One-time setup in Discord (about 10 minutes)

1. Go to <https://discord.com/developers/applications>, signed in as the account that owns (or can invite bots to) the server(s) ATLAS should read. Create an application, e.g. **ATLAS reader**.
2. **Installation:** set **Install Link** to **None** and save. Under Installation Contexts keep **Guild Install** only (untick User Install). Discord won't let you make the bot private while a default install link exists.
3. **Bot:** turn off **Public Bot** (only you can add it to servers). Click **Reset Token** and save it straight to a file, never into a chat: `pbpaste > ~/atlas-reader-token.txt && chmod 600 ~/atlas-reader-token.txt`. Reset the token in the portal if it was ever pasted elsewhere.
4. **Privileged Gateway Intents** (same tab): enable **Message Content Intent**. Without it, message bodies arrive empty except for mentions and DMs. Bots in fewer than 100 servers can turn this on without Discord review.
5. **OAuth2 → URL Generator:** scopes `bot` only. Under Bot Permissions, select **View Channels** and **Read Message History** only. Do **not** grant Send Messages, Manage Messages, or Administrator. Open the generated URL, pick the server, and authorize (it still works for you with the bot private).
6. **Take away posting (this step matters).** Discord adds up the permissions of `@everyone` and every role the bot has, and `@everyone` can usually send messages, react and create threads. Leaving Send Messages off the invite does **not** stop a stolen reader token from posting (PLAN §2.9 rule 4). In each server: Server Settings → Roles → the bot's role (named after the app), and in **every channel or category it can see** add a permission override for that role that **denies**: Send Messages, Send Messages in Threads, Create Public Threads, Create Private Threads, Add Reactions, Use Application Commands. Check with Server Settings → Roles → `@everyone`/the bot role → **View Server As Role**: the message box must be greyed out in every channel.
7. Copy each channel's snowflake ID (Discord: User Settings → Advanced → Developer Mode, then right-click the channel → Copy Channel ID).

Self-bots (automating your personal user account) are forbidden by Discord and by PLAN §2.11. Do not put a user token in the Keychain.

## Connect ATLAS (in your own terminal)

```sh
cd ~/Documents/Dev/ATLAS/backend
# token file: one line, the bot token only — never pass the token on the command line
.venv/bin/python -m atlas.integrations.discord setup \
  --token-file ~/atlas-reader-token.txt \
  --channel 110000000000000055:builds \
  --channel 110000000000000066:general
rm ~/atlas-reader-token.txt   # optional: the Keychain has it now
.venv/bin/python -m atlas.integrations.discord status   # bot name, channel IDs, counts only
```

At most 20 channels, each listed once. `setup` verifies the token with Discord (`GET /users/@me`), stores the token and the allowlist in the Keychain, and prints only the bot username and channel count. `status` prints counts, never message text.

## Run it

```sh
.venv/bin/python -m atlas.ui_server.dev --voice --google --discord \
  --backend lmstudio --base-url http://127.0.0.1:1234 --model google/gemma-4-e4b --reasoning-effort none --no-hostd
```

- **Discord panel:** recent messages from allowlisted channels (channel, author, excerpt, time), refreshed every 30 seconds. Privacy mode: the count only.
- **What counts as a message:** what people write (messages and replies) and other bots' answers to slash and right-click commands. Discord's system notices (joins, pins, boosts, new threads) are skipped. Cards that webhooks and bots post (GitHub, CI, RSS) are read as text: author, title, description, fields and footer, never links or images. Card text is untrusted, exactly like message text, and needs the Message Content intent too.
- **Ask:** "anything new on Discord?", "what's in #builds?", then "summarize it". Message text reaches the model only through the taint-isolated reader. A username or excerpt the model mentions is shown in quotes and flagged untrusted. Nothing is posted.
- **Allowlist change:** run `setup` again with the new `--channel` list (and the same `--token-file`, or re-export the token). The running dev server picks it up at its next poll (within 30 seconds).

## Revoke

```sh
.venv/bin/python -m atlas.integrations.discord revoke   # deletes the Keychain items
```

Also **reset the bot token** in the Developer Portal (Discord tokens do not expire). Part of the theft runbook once this runs on the Pi.

## Pending-approval notices (poster bot, Phase 6)

Create a **second** Discord application (e.g. **ATLAS poster**). Invite it with **View Channel + Send Messages** only in the one channel where you want notices. Do **not** reuse the reader bot or its token.

```sh
pbpaste > ~/atlas-poster-token.txt && chmod 600 ~/atlas-poster-token.txt
.venv/bin/python -m atlas.integrations.discord setup-poster \
  --token-file ~/atlas-poster-token.txt \
  --channel 110000000000000055:atlas-approvals
rm ~/atlas-poster-token.txt
.venv/bin/python -m atlas.integrations.discord status
```

`setup-poster` verifies the token, posts one test message, then stores `atlas.discord.poster` in the Keychain (token + notify channel). Start the server with `--discord-notify` (independent of `--discord`):

```sh
.venv/bin/python -m atlas.ui_server.dev --discord-notify ...
```

When an action becomes pending, ATLAS posts one fixed sentence with the action kind (never the approval-card summary, recipients, bodies, or `payload_canonical`; `atlas/integrations/discord/notify.py`). Approve or deny still happens in the HUD with the step-up PIN.

To **send** approved `discord.post` messages into that same channel, also pass `--discord-post` (phase6-dev.md). The reader bot still must not have Send Messages.

## Not done yet

- Items stay in atlas-core's memory after a channel leaves the allowlist, a message is deleted in Discord, or `revoke`, until they are evicted or ATLAS restarts (known-issues DR-N6). Restart the dev server after narrowing the allowlist.

- atlas-discord on the Pi: unit, systemd-creds, egress through `atlas-egress`, packet capture for the final host list.
- Multi-channel poster allowlist (Mac PoC: one channel from `setup-poster`).
- RT-6..7 red-team runs against real-looking channel traffic on hardware.
