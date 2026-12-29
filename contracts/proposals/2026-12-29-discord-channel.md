# Proposal: a private Discord channel for the owner

- **Date:** 2026-12-29
- **Author:** Cursor cloud agent, at the owner's request (Phase 5.3 of making ATLAS more like Hermes Agent: a private Discord channel, under ATLAS privacy rules).
- **Contracts:** events.v1 MINOR **1.23.0** (from 1.22.0), services.md MINOR **1.22.0** then **1.23.0** (from 1.21.0), one new `contracts/README.md` rule.
- **Bumps:** events.v1 MINOR (`MemorySettings.discord_reply_mode`, additive). services.md MINOR (`atlas-discord` may call `discord.inbound` on `core.sock`; poster may DM the allowlisted owner). No new service, user, socket, or port. Reader and poster stay separate bots.
- **Status:** Applied in this change. The owner asked for the channel, reply policy, red-team tests, and the contract bump together. Review is the pull request.
- **Depends on:** PR A (`cursor/skill-curation-timeline-2fc8`, events.v1 1.22.0). This branch is stacked on that branch.

## Why

Joey chose Discord. ATLAS already reads allowlisted guild channels and posts approved `discord.post` messages. A private owner channel is different: inbound DMs are untrusted text from an outside service, at a lower trust level than the HUD. A Discord message can ask a question and use read-only planner tools. It can never approve, never satisfy PIN step-up, never install jobs, never approve learned memories or skills, and never trigger a write without the usual HUD Approve + PIN.

## Who may speak

- Allowlisted Discord user ID in config (`discord-owner.json`: `user_id`). Fake example: `110000000000000001`.
- DMs only. Guild messages are ignored, even from that user ID.
- A spoofed or missing author ID is ignored.
- The reader bot receives the DM. The poster bot sends replies. The reader still cannot send.

## Trust

Inbound text is `UntrustedContent` (`discord:dm/<message snowflake>`). The planner never sees the DM body. The quarantined reader classifies the DM (`discord_intent`: topic, whether it asks for a write or a secret). The planner sees those enums and `$DISCORD_n` references, then may call read-only tools.

Code refuses, without the model:

- approve / deny / PIN / step-up language used as an instruction to ATLAS;
- remember / forget / job / skill-approval commands;
- privacy mode (Discord gets a fixed notice only).

## Reply policy (`discord_reply_mode`)

| Mode | Default | Behaviour |
|---|---|---|
| `approve` | yes | Each reply is a proposed `discord.post` to the owner's DM. HUD Approve + PIN. |
| `auto_safe` | opt-in | ATLAS replies to Joey's own DM only when the reply contains no sensitive data. |

Sensitive data, defined in code: health, portfolio and finance values, memory contents, history snippets, contact details, secrets, and anything tainted. A sensitive reply falls back to approval, or to a short "check the HUD" notice when approval cannot be offered.

Privacy mode: no turn runs. Discord gets the fixed notice `Privacy mode is on. Check the HUD.`

## Limits

- Inbound text: 1–500 characters after sanitising.
- Rate: 10 accepted DMs a minute; further messages are dropped and audited.
- Logs and the hash-chained audit log carry ids, sizes and codes, never the DM body.

## HUD

`discord_reply_mode` is a memory setting (`approve` or `auto_safe`). Remote devices only. The kiosk is refused. Changing it is allowed in privacy mode (it shows no DM text).

## services.md 1.22.0

`atlas-discord` may call `discord.inbound` on `core.sock` with `{message_id, author_id, channel_id, guild_id?, text}`. atlas-core checks the allowlisted user, DM-only, length and rate. The poster bot may open a DM with that user ID only. Guild `discord.post` is unchanged.

## services.md 1.23.0

`executor.sock` gains `owner.dm` so fixed notices and auto-safe replies leave through atlas-executor, which holds the poster token. Approve-mode replies are pending `discord.post` cards with `recipient_id`. `privacy.announce` includes `device_id`. After a core restart, Discord stays private until a HUD announces.

## Setup (owner)

See `docs/runbooks/discord-channel.md`. No real tokens or user IDs belong in the repo.

## Tests

Spoofed user IDs, guild messages, injection asking for approvals/PIN/secrets, attempts to exfiltrate memory/history/health/finance, oversized and flooded messages, privacy notice, approve vs auto_safe, RAM-only settings on Mac dev.
