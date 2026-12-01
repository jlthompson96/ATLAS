# Runbook: Phase 6 write actions (Mac)

Source: PLAN §2.9, §2.10 E3/E4, Phase 6 deliverables. Full Pi `atlas-executor` user + CONNECT ports come later.

## What already exists (security core)

- `propose_action` → pending panel → step-up PIN → signed approval bound to `payload_sha256` (AP-1..4 tested).
- `atlas.executor`: verify, claim nonce, `write_ahead` / `write_result`, senders.

## Mac slices landed

### FakeSender path → real Executor

`atlas.ui_server.dev` hands Approve + PIN to the **real in-process `Executor`** (same verify / nonce / write-ahead path as Pi).

### E3 local drafts

Approved `email.send` / `discord.post` run through **`LocalDraftSender`**:

- Durable JSON under `.atlas-dev/drafts/` (mode `0600`, gitignored) — **not** Gmail drafts (`gmail.compose` is forbidden; it can also send).
- Still: verify → claim nonce → `write_ahead` → write file → `write_result` (IDs and hashes only in the audit sink).
- **Nothing leaves the machine** — no `gmail.send` grant, no Discord poster bot yet.
- Nonce DB: `.atlas-dev/executor-nonces.sqlite3`.
- Tests: `backend/tests/test_phase6_mac.py`.

Try: `send an email to Dana` → Approve → PIN → log shows `local draft saved for email.send as …`; open the JSON under `.atlas-dev/drafts/`. Journal Activity shows `action.pending` / `action.resolved`.

## Not yet (later Phase 6 slices)

| Slice | What |
|---|---|
| E4 Gmail send | Separate OAuth `gmail.send` for `atlas-executor` only; `GmailSender` (replaces local draft for real mail) |
| Discord poster | Second bot with Send Messages; channel allowlist; `DiscordPoster` |
| Pi service | `atlas-executor` unit, `executor.sock`, credentials, CONNECT 3133 |

## Acceptance already covered in unit tests

AP-1..4, UW-1..3 against FakeSender / LocalDraftSender / `ApprovalVerifier` (`tests/test_executor.py`, `test_core_approvals.py`, `test_ui_e2e.py`, `test_phase6_mac.py`).
