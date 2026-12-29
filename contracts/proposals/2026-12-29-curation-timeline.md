# Proposal: skill curation and a learning timeline

- **Date:** 2026-12-29
- **Author:** Cursor cloud agent, at the owner's request (Phase 5.1 and 5.2 of making ATLAS more like Hermes Agent: skill curation and a learning timeline, under ATLAS privacy rules).
- **Contracts:** events.v1 MINOR **1.22.0** (from 1.21.0), services.md MINOR **1.21.0** (from 1.20.0), one new `contracts/README.md` rule.
- **Bumps:** events.v1 MINOR (three client messages, one server message, two settings fields, skill statuses `stale` and `archived`, duplicate suggestions on `skill.listed`, all additive). services.md MINOR (three `core.sock` operations for `atlas-ui`; `learning.sqlite3` in atlas-core's state directory). No new service, user, socket, port, credential, or egress host.
- **Status:** Applied in this change. The owner asked for the curator, the timeline, the HUD, and the contract bump together. Review is the pull request.

## Why

Phase 2 stores approved skills and records `usage_count` and `last_used_at`. Hermes later archives unused skills. ATLAS cannot copy a model-run curator. The planner is Gemma 4 E4B, matching is code, and nothing learned is deleted without Joey. Phase 1–3 already keep memories, history, skills and a review queue. A timeline of those events is the HUD view of that work, similar to Hermes's `/journey`, without putting mail, Discord, calendar or research text on it.

## 5.1 Curator (code, not the model)

Deterministic rules in `atlas.memory.curator`. No model call. No desktop wake.

| Rule | Default | Effect |
|---|---|---|
| Stale | 30 days without use | An `active` skill becomes `stale`. It still matches. |
| Archive | 60 days without use | A `stale` or unused `active` skill becomes `archived`. It drops out of matching and the FTS index. |
| Never delete | — | Archive keeps the row. Joey restores (no PIN) or deletes (PIN). |

Idle time is `last_used_at`, or `created_at` if the skill was never used. Approving or restoring a skill sets `last_used_at` so the idle clock restarts. Thresholds are `skill_stale_days` (7/14/30/60/90, default 30) and `skill_archive_days` (30/60/90/180, default 60) in `memory-settings.json`. Archive days must be at least stale days; a bad pair is ignored.

atlas-core runs the curator once a UTC day on a light loop. It does not wake the desktop.

Duplicate suggestions are also code: two `active` or `stale` skills whose step tools are the same sequence, and whose names or triggers overlap. The pair is stored as a suggestion only. Nothing is merged or deleted. Joey dismisses a suggestion (no PIN). Suggestions appear on `skill.listed`.

Statuses: `draft`, `active`, `stale`, `disabled`, `archived`.

## 5.2 Learning timeline

Settings → Learning, remote devices only (`FORBIDDEN_DEVICE` on the kiosk). Chronological events for memories and skills: learned, approved, edited, expired, archived, rejected, forgotten, stale, restored.

atlas-core appends to `learning.sqlite3` beside `memory.sqlite3`. The Mac dev server and the CLI keep that file in SQLite `:memory:`. `atlas-hostd` opens none.

Each event: id `learning:event/<n>`, kind (`memory` or `skill`), action, resource id, time, optional text. Text is sensitive and never logged. The list is newest first, at most 100 events. Filter by kind.

Privacy mode: `learning.timeline` is allowed. The reply keeps ids, kinds, actions and times, and omits text. The HUD shows the structure.

## HUD

| Type | Payload | Privacy mode | PIN |
|---|---|---|---|
| `skill.restore` | `{ "id" }` | allowed | no |
| `skill.duplicate.dismiss` | `{ "id" }` | allowed | no |
| `learning.timeline` | `{ "kind"? }` | allowed (text omitted) | no |

`skill.listed` gains statuses `stale` and `archived`, and a `duplicates` array (at most 20). `learning.timeline.listed` goes to the asking device only, never in `sync.snapshot`. In privacy mode it is sent with text omitted.

`skill.disable` of a stale skill takes it offline. Enabling a disabled skill makes it `active`. Restore of a skill that is not archived: `INVALID_MESSAGE`. Unknown skill: `UNKNOWN_SKILL`. Unknown duplicate: `UNKNOWN_PENDING`.

## Caps

- stale days: 7, 14, 30, 60, 90 (default 30)
- archive days: 30, 60, 90, 180 (default 60)
- timeline list: 100
- duplicate suggestions: 20
- timeline requests: 30 a minute per device

## services.md 1.21.0

On `core.sock`, `atlas-ui` may also call `skill.restore`, `skill.duplicate.dismiss`, and `learning.timeline`. No other peer. atlas-core keeps `learning.sqlite3` in its `StateDirectory` (0600). Event text is never logged; atlas-core logs ids and counts.

## Who is affected

- atlas-ui forwards three messages and emits one. Old clients ignore `learning.timeline.listed` and the new skill fields.
- atlas-core runs the daily curator, records learning events, and answers the new operations for atlas-ui only.
- The HUD Skills tab gains Stale and Archived sections, Restore, and duplicate suggestions. Settings gains a Learning tab.
- The mock gains canned stale/archived skills and a short timeline.
- `atlas-hostd` is unchanged.

## Tests

Stale then archive by idle days; never auto-delete; restore without PIN; delete with PIN; archived skills unmatched and absent from FTS; duplicate suggestion only; daily curator without a model; timeline filters, privacy structure, kiosk refusal, RAM-only on the default CLI/dev path; HUD restore, archive section, timeline filters.
