# Runbook: Phase 6 write actions (Mac)

Source: PLAN §2.9, §2.10 E3/E4, Phase 6 deliverables. Full Pi `atlas-executor` user + CONNECT ports come later.

## What already exists (security core)

- `propose_action` → pending panel → step-up PIN → signed approval bound to `payload_sha256` (AP-1..4 tested).
- `atlas.executor`: verify, claim nonce, `write_ahead` / `write_result`, senders.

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

On `action.pending`, ATLAS posts kind + approval-card summary only (no payload / recipients / bodies). Reader setup (`--discord`) is independent. Full approved `discord.post` via `DiscordPoster` is still later.

Tests: notify / `create_message` / `setup-poster` in `backend/tests/test_discord.py`.

## Not yet (later Phase 6 slices)

| Slice | What |
|---|---|
| DiscordPoster | Approved `discord.post` execution (poster bot already used for notices) |
| Pi service | `atlas-executor` unit, `executor.sock`, credentials, CONNECT 3133 |
| HUD send-grant reconnect | Weekly renew for send (read reconnect exists; send is terminal `authorize-send` for now) |

## Acceptance already covered in unit tests

AP-1..4, UW-1..3; Mac E3/E4 paths in `test_phase6_mac.py` / `test_phase6_gmail.py`.
