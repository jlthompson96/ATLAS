# Runbook: interaction journal (Settings → Activity)

A local append-only log of what you already saw in the HUD (chat, research progress, approvals, alerts). Separate from the security **audit** log, which stores IDs and hashes only and never message text.

## Where

| Host | Path |
| --- | --- |
| Mac (dev server) | `backend/.atlas-dev/journal/interactions.jsonl` (gitignored with `.atlas-dev/`) |
| Pi (`atlas-ui`) | `/var/lib/atlas/ui/journal/interactions.jsonl` (unit `StateDirectory`, mode 0700 / file 0600) |

Retention: **7 days** by default; expired lines are dropped when the server starts and via `purge`.

## Automatic

`atlas-ui` appends every `transcript.final`, `task.progress`, `action.*`, `alert`, `privacy.mode`, and `google.reauth.state` as events arrive from atlas-core (`UiServer._apply`). Same path on Mac and Pi.

## Read it later

### In the HUD

Open **Settings → Activity**. Filter by chat / research / approvals, refresh, and expand a row for the full payload. Requires a paired **remote** device and privacy mode off. HTTP `GET /api/journal` (not part of `events.v1`).

### CLI (Mac)

```sh
cd backend
.venv/bin/python -m atlas.journal show
.venv/bin/python -m atlas.journal show --last 20 --type transcript.final
.venv/bin/python -m atlas.journal show --type task.progress
.venv/bin/python -m atlas.journal path
.venv/bin/python -m atlas.journal purge --days 7
```

On the Pi, read the JSONL as `atlas-ui` (or root), e.g. `sudo -u atlas-ui wc -l /var/lib/atlas/ui/journal/interactions.jsonl`.

## Privacy

The journal holds conversation text and research summaries on disk, unencrypted, owner-only. Delete the file or run `purge` if you want it gone. Do not commit Mac `.atlas-dev/` paths. The Activity tab refuses to load while privacy mode is on.
