# Runbook: private Discord channel (owner DMs)

Source: proposal `contracts/proposals/2026-12-29-discord-channel.md`. Reader and poster stay separate bots. Never paste tokens or your real Discord user ID into a chat, an issue, or the repository.

## What this is

ATLAS accepts DMs only from your own Discord account. Guild channels are ignored. A DM can ask a question. It cannot approve anything, enter a PIN, install a job, or approve a memory or skill. Writes still need HUD Approve + PIN.

Default reply mode is `approve`: the reply waits in the HUD. `auto_safe` is opt-in and only sends when the reply has no sensitive data.

## Setup (you do this)

1. In Discord: User Settings → Advanced → Developer Mode. Right-click your own name → Copy User ID. That snowflake is the allowlisted owner ID. Use a fake ID only in examples (`110000000000000001`).
2. Reader bot (existing): keep Message Content intent. Enable DMs. Do **not** grant the reader Send Messages.
3. Poster bot (existing): it must be able to DM you. You must share a server with the poster, or DM the poster once so Discord allows the DM.
4. On the Pi, store the owner ID in atlas-core's state directory as `discord-owner.json` (mode 0600):

```json
{"user_id": "110000000000000001", "discord_reply_mode": "approve"}
```

5. Reader token stays `discord-reader-bot-token` on `atlas-discord`. Poster token stays `discord-poster-bot-token` on `atlas-executor`. Do not reuse one token for both.
6. Copy the same `user_id` into `/etc/atlas/discord-owner.json` (mode 0644 is fine: it is not a secret). atlas-executor reads that file before any owner DM send.
7. On the Mac, the same file can live beside the memory DB when you pass `--memory`. The default Mac dev server is RAM-only: set the owner on the running process in tests, or pass an explicit memory path.

## HUD

Settings → Memory → Discord replies: **Ask me in the HUD first** (`approve`) or the opt-in auto-safe mode.

Privacy mode: Discord gets `Privacy mode is on. Check the HUD.` and no turn runs.

Core accepts a DM before the turn finishes, and ignores a repeated `message_id`. A DM that is accepted but not finished stays in `/var/lib/atlas/core/discord-pending.json` until the turn ends, then only the id remains in `discord-seen.json` (24 hours, at most 500). Mac dev keeps both in RAM. If a HUD disconnects while core is unreachable, atlas-ui clears that device when core returns. A device that is still connected and private keeps Discord closed.

## Revoke

Delete `/var/lib/atlas/core/discord-owner.json` and `/etc/atlas/discord-owner.json`, reset both bot tokens if they leaked, and turn the channel off. Core re-reads its file on each DM; the executor re-reads its file on each send.
