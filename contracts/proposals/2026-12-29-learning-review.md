# Proposal: background learning with a review queue

- **Date:** 2026-12-29
- **Author:** Cursor cloud agent, at the owner's request (Phase 3 of making ATLAS more like Hermes Agent: background learning with review, under ATLAS privacy rules).
- **Contracts:** events.v1 MINOR **1.20.0** (from 1.19.0), services.md MINOR **1.19.0** (from 1.18.0), one new `contracts/README.md` rule, one new `request.result` code.
- **Bumps:** events.v1 MINOR (three client messages, one server message, four settings fields, one code, all additive). services.md MINOR (three `core.sock` operations for `atlas-ui`; pending rows live in `memory.sqlite3`). No new service, user, socket, port, credential, or egress host.
- **Status:** Applied in this change. The owner asked for the queue, the review job, the HUD controls, the `auto_extract_mode` default, and the contract bump together. Review is the pull request.

## Why

Phase 1 stores conversations. Phase 2 drafts skills and waits for approval. Memory still writes grammar-extracted facts as soon as Joey says them (`auto_extract`, on by default). Hermes reviews recent sessions in the background and proposes memory updates. ATLAS cannot copy that. Untrusted text never becomes trusted planner input (ADR 0001), the desktop is woken only for a turn, nothing learned may reach a prompt without Joey, and one planner stays locked (`docs/ROADMAP.md`).

Joey, 2026-12-29: every learned change needs his approval. Explicit "remember that…" and "forget…" stay immediate: they are instructions, not learned changes.

## What is queued

A pending row is a proposed memory change, not a stored fact:

- `add`: a new fact;
- `edit`: replace one existing trusted fact;
- `merge`: fold two trusted facts into one;
- `expire`: drop one existing trusted fact.

Skill drafts already wait in Settings → Skills (Phase 2). This queue does not duplicate that flow. A review may still insert a skill **draft** through the existing `SkillStore.insert_draft` path.

Pending text is never injected, never returned by `search_memory`, and never spoken. Approving is the only path that writes a memory row.

Ids: `memory:pending/<n>`. Pending text is sensitive and never logged.

## Where it lives

The same `memory.sqlite3` as facts, in a `pending` table. One file, one process, one transaction when a proposal is approved. The Mac dev server and the CLI keep that database in SQLite `:memory:`. `atlas-hostd` opens none.

Pending rows expire after `pending_retention_days` (7, 30 or 90; default 30). The hourly retention job deletes them. The queue holds at most 50 pending rows.

## Two writers, both pending by default

**Grammar extraction.** After a turn, the existing grammar still reads only Joey's words. With `auto_extract` on and `auto_extract_mode` `review` (the default), each span becomes a pending `add` or `edit`, not a memory row. `auto_extract_mode` `save` restores the previous direct write. `auto_extract` false still learns nothing. Privacy-mode turns still learn nothing. `--no-memory-extract` still turns learning off for that CLI process.

**Review job** (`backend/atlas/memory/review.py`, modeled on `episodes.py`). After a quiet stretch, and only if the last `host.status` says the model is ready, atlas-core makes one `tools=None` call. It never wakes the desktop.

Input:

- Joey's own lines from recent history (`history.sqlite3`), never ATLAS's replies;
- current trusted fact ids and text, so the model can propose a correction.

Not input: privacy-mode turns (they are not stored), tainted turns, lines with `$`, mail, Discord, calendar, research, tool output, or `ask_reader` output.

The model returns closed JSON. Code keeps a proposal only when the schema matches, the text fits the caps, target ids exist and are trusted facts, and an injection scan finds nothing. A skill object, if present, goes through the Phase 2 draft validator and is stored as a draft. Nothing is applied.

Rate limits: at most one review per quiet stretch, at most 4 reviews per UTC day, at most 8 memory proposals per review.

## Settings (`memory-settings.json`)

| Setting | Default | Meaning |
|---|---|---|
| `auto_extract_mode` | `review` | `review`: extracted facts wait. `save`: write them at once, as before. |
| `review_enabled` | on | Run the quiet-stretch review. |
| `review_quiet_hours` | 2 | Hours with no turn before a review may run. 1, 2, 4 or 8. |
| `pending_retention_days` | 30 | How long a pending row lives. 7, 30 or 90. |

A settings file written before this change has no `auto_extract_mode`. Load treats that as `review`. Other missing fields take their defaults. A bad field is ignored.

## HUD

Settings → Memory, remote devices only (`FORBIDDEN_DEVICE` on the kiosk). Pending proposals show a badge on the tab. The tab lists each proposal as plain text, with Approve, Edit-then-approve, and Reject.

| Type | Payload | Privacy mode | PIN |
|---|---|---|---|
| `memory.review.list` | `{}` | `PRIVACY_MODE` | no |
| `memory.review.approve` | `{ "id", "step_up_token", "text"? }` | `PRIVACY_MODE` | yes, spent once |
| `memory.review.reject` | `{ "id" }` | allowed (deletes a pending row) | no |

`memory.review.listed` goes to the asking device only, never in `sync.snapshot`, withheld in privacy mode. At most 50 items.

In privacy mode the HUD follows the Phase 2 Skills pattern: it keeps ids and kinds from the last successful list so Joey can reject, and it hides the text. Approve and edit need privacy mode off.

Unknown or expired id: `UNKNOWN_PENDING`. Approve of a proposal whose target row is gone: `INVALID_MESSAGE`.

## Caps

- pending text: 1–200 characters
- proposals per review: 8
- queue: 50
- reviews per UTC day: 4
- review input: at most 40 user lines, 6,000 characters

## services.md 1.19.0

On `core.sock`, `atlas-ui` may also call `memory.review.list`, `memory.review.approve`, and `memory.review.reject`. No other peer. Pending rows live in `memory.sqlite3` in atlas-core's `StateDirectory`. Pending text is never logged; atlas-core logs ids and counts.

## Who is affected

- atlas-ui forwards three messages and emits one. Old clients ignore `memory.review.listed`.
- atlas-core answers those operations for atlas-ui only, queues extracted facts by default, and runs the review job.
- The HUD Memory tab gains the pending list, badge, and settings.
- The mock gains canned pending rows.
- `atlas-hostd` is unchanged.

## Tests

Review gating on `llm_ready`; privacy and taint exclusion; schema rejection; injection scanning; rate limiting; pending approve, reject, edit, expiry; RAM-only on the default CLI/dev path; `auto_extract_mode` default and migration; PIN, kiosk and privacy refusals; HUD list, badge, PIN spend.
