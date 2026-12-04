# Runbook: Phase 6 write actions (Mac)

Source: PLAN §2.9, §2.10 E3/E4, Phase 6 deliverables. Full Pi `atlas-executor` user + CONNECT ports come later.

## What already exists (security core)

- `propose_action` → pending panel → step-up PIN → signed approval bound to `payload_sha256` (AP-1..4 tested).
- `atlas.executor`: verify, claim nonce, `write_ahead` / `write_result`, senders.

## Supervised trial: run with `--persona plain` (owner, 2026-12-04)

Phase 6 ends with a two-week supervised trial of write actions. Run it with the plain planner voice:

```sh
.venv/bin/python -m atlas.ui_server.dev --persona plain --google --google-send --discord --discord-post ...
```

With the default `jarvis` voice, Gemma 4 E4B rarely calls `propose_action`: for "email X with subject Y and body
Z" it made 0 approval cards in 4 runs and asked "Shall I proceed?" or described the call in prose, against 3 in 4
with `plain` ([RT-2026-12-04](../../tests/redteam/results/RT-2026-12-04.md)). The spoken voice (`--tts-voice`,
default `jarvis-deep`) is separate and stays. The dev server prints a reminder at startup when the voice is not
`plain`.

Whatever the voice, a reply that claims a proposal when no approval card exists is replaced with "Nothing was
proposed, so there is no approval card in the HUD…" (`atlas/core/claims.py`), and core's audit records
`error_forwarded` / `CLAIM_WITHOUT_ACTION`. Count those records during the trial: they show how often the model
talked about an action instead of proposing it.

## Mac slices landed

### Real Executor + E3 local drafts

Approve + PIN → **real in-process `Executor`**. Without `--google-send`, approved `email.send` / `discord.post` use **`LocalDraftSender`**:

- Durable JSON under `.atlas-dev/drafts/` (mode `0600`, gitignored) — **not** Gmail drafts (`gmail.compose` is forbidden).
- Nonce DB: `.atlas-dev/executor-nonces.sqlite3`.
- Tests: `backend/tests/test_phase6_mac.py`.

### E4 Gmail send (opt-in)

Separate OAuth grant: **`gmail.send` only**, Keychain item `atlas.google.send` (never mixed into the read grant).

1. In Google Cloud → Auth Platform → **Data Access**, add scope  
   `https://www.googleapis.com/auth/gmail.send` (keep the read scopes too for `authorize`).
2. On the Mac:

```sh
cd backend
.venv/bin/python -m atlas.integrations.google authorize-send   # browser; send scope only
.venv/bin/python -m atlas.integrations.google status           # shows read + send expiry
```

3. Restart the dev server **with** `--google-send` (and usually `--google` for the reader):

```sh
.venv/bin/python -m atlas.ui_server.dev --google --google-send ...
```

Approve + PIN then calls **`GmailSender`** → Gmail API `users.messages.send`. Audit tool name is `gmail.send`. If the send grant is missing, the server refuses to start with `--google-send`.

**Warning:** this really sends mail. The demo scripted “Dana” address is `dana@example.org` (allowlisted); with a live model only allowlisted recipients can be proposed. Prefer a recipient you control for the first trial.

Tests: `backend/tests/test_phase6_gmail.py`.

### Discord pending-approval notices (opt-in)

A **second** Discord application (poster bot) with Send Messages in one notify channel. Keychain item `atlas.discord.poster` — never the reader token.

```sh
.venv/bin/python -m atlas.integrations.discord setup-poster \
  --token-file ~/atlas-poster-token.txt \
  --channel CHANNEL_ID:atlas-approvals
.venv/bin/python -m atlas.ui_server.dev --discord-notify ...
```

On `action.pending`, ATLAS posts one fixed sentence with the action kind: never the approval-card summary (model text), the payload, recipients or bodies. Mentions never resolve (`allowed_mentions` is empty). `setup-poster` refuses the reader bot's token. Reader setup (`--discord`) is independent.

Approved `discord.post` text is sent exactly as approved, up to Discord's 2,000 characters; anything longer is refused (`INVALID_PAYLOAD`), never cut. Real sends leave fsynced audit records (approval, `write_ahead`, `write_result`) under `.atlas-dev/audit/`.

Tests: notify / `create_message` / `setup-poster` in `backend/tests/test_discord.py`.

### Discord post (opt-in, same poster bot)

Approved `discord.post` → **`DiscordPoster`** → Discord `channels/{id}/messages` with the poster token. The only allowlisted channel is the one stored by `setup-poster` (same Keychain item as notices). Policy + sender both refuse any other channel.

```sh
.venv/bin/python -m atlas.ui_server.dev --discord-post ...   # often with --discord-notify
```

**Warning:** this really posts to Discord. Prefer a private channel you control for the first trial.

Tests: `backend/tests/test_phase6_discord.py`.

### Weekday portfolio digest (6pm ET, auto-propose)

With `--discord-post` and `--portfolio-digest`, ATLAS builds a **fixed-structure** portfolio report (no LLM) every weekday at **18:00 America/New_York** and proposes `discord.post`. It still needs **Approve + PIN** in the HUD (UW-1). Use `--discord-notify` so Discord pings you when the card appears. Portfolio must be unlocked that day or the slot is skipped.

```sh
.venv/bin/python -m atlas.ui_server.dev --discord-post --discord-notify --portfolio-digest ...
```

Interactive one-shot (when you want the model to draft): paste the blanket prompt from [portfolio-digest.md](portfolio-digest.md).

Tests: `backend/tests/test_portfolio_digest.py`.

## Not yet (later Phase 6 slices)

| Slice | What |
|---|---|
| Multi-channel poster allowlist | More than one postable channel in Keychain |
| Pi service | `atlas-executor` unit, `executor.sock`, credentials, CONNECT 3133 |
| HUD send-grant reconnect | Weekly renew for send (read reconnect exists; send is terminal `authorize-send` for now) |

## Acceptance already covered in unit tests

AP-1..4, UW-1..3; Mac E3/E4 paths in `test_phase6_mac.py` / `test_phase6_gmail.py`.
