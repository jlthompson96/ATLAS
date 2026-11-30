# Runbook: interaction journal on the Mac

A local append-only log of what you already saw in the HUD (chat, research progress, approvals, alerts). Separate from the security **audit** log, which stores IDs and hashes only and never message text.

## Where

`backend/.atlas-dev/journal/interactions.jsonl` (gitignored with the rest of `.atlas-dev/`).

Retention: **7 days** by default; expired lines are dropped when the server starts and via `purge`.

## Automatic

Started with the Mac server: every `transcript.final`, `task.progress`, `action.*`, `alert`, `privacy.mode`, and `google.reauth.state` is appended.

## Read it later

### In the HUD

Open **Settings → Activity**. Filter by chat / research / approvals, refresh, and expand a row for the full payload. Requires a paired **remote** device and privacy mode off. Mac-only HTTP (`GET /api/journal`); not part of `events.v1`.

### CLI

```sh
cd backend
.venv/bin/python -m atlas.journal show
.venv/bin/python -m atlas.journal show --last 20 --type transcript.final
.venv/bin/python -m atlas.journal show --type task.progress
.venv/bin/python -m atlas.journal path
.venv/bin/python -m atlas.journal purge --days 7
```

## Privacy

This file holds conversation text and research summaries on disk, unencrypted, on your Mac. Delete the file or run `purge` if you want it gone. Do not commit it; `.atlas-dev/` is ignored. The Activity tab refuses to load while privacy mode is on.
