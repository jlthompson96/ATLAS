# Runbook: read-only Discord on your Mac

Source: PLAN §2.11 (R-DISC: official bot application, Message Content intent, channel allowlist, no self-bots), contracts/services.md (`atlas-discord`: the reader bot only). Code: `backend/atlas/integrations/discord/`.

This is the Phase 4 proof of concept on the Mac. ATLAS gets **read-only** access to channels you allowlist. The reader bot must not have Send Messages in any channel; posting is a separate poster bot that only `atlas-executor` will hold, later (Phase 6).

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
2. **Bot:** Add a bot. Copy the token into a local file only (e.g. `~/Downloads/atlas-reader-token.txt`), never into chat. Reset the token in the portal if it was ever pasted elsewhere.
3. **Privileged Gateway Intents:** enable **Message Content Intent**. Without it, message bodies arrive empty except for mentions and DMs. Bots in fewer than 100 servers can turn this on without Discord review.
4. **OAuth2 → URL Generator:** scopes `bot` only. Under Bot Permissions, select **View Channels** and **Read Message History** only. Do **not** grant Send Messages, Manage Messages, or Administrator.
5. Open the generated invite URL, pick the server(s), and authorize. In each server, confirm the bot's role cannot send messages in any channel.
6. Copy each channel's snowflake ID (Discord: User Settings → Advanced → Developer Mode, then right-click the channel → Copy Channel ID).

Self-bots (automating your personal user account) are forbidden by Discord and by PLAN §2.11. Do not put a user token in the Keychain.

## Connect ATLAS (in your own terminal)

```sh
cd ~/Documents/Dev/ATLAS/backend
# token file: one line, the bot token only — never pass the token on the command line
.venv/bin/python -m atlas.integrations.discord setup \
  --token-file ~/Downloads/atlas-reader-token.txt \
  --channel 110000000000000055:builds \
  --channel 110000000000000066:general
rm ~/Downloads/atlas-reader-token.txt   # optional: the Keychain has it now
.venv/bin/python -m atlas.integrations.discord status   # bot name, channel IDs, counts only
```

`setup` verifies the token with Discord (`GET /users/@me`), stores the token and the allowlist in the Keychain, and prints only the bot username and channel count. `status` prints counts, never message text.

## Run it

```sh
.venv/bin/python -m atlas.ui_server.dev --voice --google --discord \
  --backend lmstudio --base-url http://127.0.0.1:1234 --model google/gemma-4-e4b --reasoning-effort none --no-hostd
```

- **Discord panel:** recent messages from allowlisted channels (channel, author, excerpt, time), refreshed every 2 minutes. Privacy mode: the count only.
- **Ask:** "anything new on Discord?", "what's in #builds?", then "summarize it". Message text reaches the model only through the taint-isolated reader. A username or excerpt the model mentions is shown in quotes and flagged untrusted. Nothing is posted.
- **Allowlist change:** run `setup` again with the new `--channel` list (and the same `--token-file`, or re-export the token). The running dev server picks it up at its next poll (within 2 minutes).

## Revoke

```sh
.venv/bin/python -m atlas.integrations.discord revoke   # deletes the Keychain items
```

Also **reset the bot token** in the Developer Portal (Discord tokens do not expire). Part of the theft runbook once this runs on the Pi.

## Not done yet

- atlas-discord on the Pi: unit, systemd-creds, egress through `atlas-egress`, packet capture for the final host list.
- The poster bot and `discord.post` approvals (Phase 6).
- RT-6..7 red-team runs against real-looking channel traffic on hardware.
