# Proposal: the Settings → Memory tab (slice 2 of the memory design)

- **Date:** 2026-12-10
- **Author:** Claude Code cloud session, at the owner's request ("continue the memory implementation").
- **Amends:** slice 2 of [2026-12-10-memory.md](2026-12-10-memory.md) (design approved by Joey on 2026-12-10; slice 2 was "after the contracts are applied"). Export already shipped as markdown in events.v1 1.14.0 ([2026-12-10-memory-export.md](2026-12-10-memory-export.md)), so it is not repeated here.
- **Contracts:** events.v1 MINOR **1.15.0** (from 1.14.1), services.md MINOR **1.15.0** (from 1.14.1), one new `contracts/README.md` rule, one new `request.result` code.
- **Bumps:** events.v1 MINOR (six client messages, one server message, one code, all additive). services.md MINOR (six `core.sock` operations for `atlas-ui`; `memory-settings.json` is now written by atlas-core). No new service, user, socket, port, credential, or egress host.
- **Status:** Proposed. Not applied. The atlas-core side (store, settings file, `core.sock` handlers) is implemented on branch `claude/ecstatic-pascal-iuls72`; atlas-ui does not forward these messages until the contracts are applied, so nothing on that branch is reachable from the HUD yet.

## Why

Slice 1 lets the owner say "remember that…", "forget…" and "what do you remember", and the planner sees trusted rows on every turn. He cannot yet see the whole list, correct a learned row, keep a learned row (pin), or turn injection or learning off without editing a file on the Pi. The approved design puts those controls in a Settings tab.

## Differences from the approved design (to decide on)

1. **No `category` (fact / preference).** The store has no category column, and slice 1 writes none. Adding one is a schema migration with no user-visible use yet. Rows carry `pinned` and `tainted` instead. A later MINOR can add an optional `category`.
2. **No episode fields.** `episodes` and `episode_retention_days` belong to slice 3, which is still off. A toggle for a feature that does not exist would mislead. Slice 3 adds them as optional fields (MINOR).
3. **Untrusted rows are listed, flagged `tainted`.** They can be forgotten, never pinned or edited (`INVALID_MESSAGE`). The design's list said "category, origin"; the markdown export already shows untrusted rows, fenced. The HUD renders all row text as plain text.
4. **`memory.settings` is set-only.** The current settings come with `memory.listed`. A set is allowed in privacy mode because it shows no rows.
5. **Wipe writes no audit record yet.** The design asks for a record with the count only. That needs a new `system.event` value in audit-record.v1 (a MINOR there). Until then atlas-core logs the count only. If the owner wants the record now, add `memory_wiped` to the `system` event enum in the same change.

## What

### events.v1 1.15.0

Client → server, answered by `request.result`. Every one: remote device only (`FORBIDDEN_DEVICE` on the kiosk).

| Type | Payload | Privacy mode | PIN | Other codes |
|---|---|---|---|---|
| `memory.list` | `{}` | `PRIVACY_MODE` | no | ≤ 30 a minute per device (`RATE_LIMITED`) |
| `memory.forget` | `{id}` | allowed | no | `UNKNOWN_MEMORY` |
| `memory.pin` | `{id, pinned}` | `PRIVACY_MODE` | no | `UNKNOWN_MEMORY`; untrusted row `INVALID_MESSAGE` |
| `memory.edit` | `{id, text: 1–500}` | `PRIVACY_MODE` | no | `UNKNOWN_MEMORY`; untrusted row, `$`, or nothing left after cleaning: `INVALID_MESSAGE` |
| `memory.settings` | any of `inject`, `auto_extract`, `extracted_retention_days` (7/30/90/365), at least one | allowed | no | |
| `memory.wipe` | `{step_up_token}` | allowed | yes, spent once (`STEP_UP_REQUIRED`) | |

`id` is `memory:row/<n>`, the resource id the audit log already uses.

Server → client: `memory.listed` `{rows ≤ 200, settings, truncated}`, after an ok `memory.list`, to the asking device only, never in `sync.snapshot`, withheld in privacy mode. A row is `{id, text, pinned, tainted, created_at, expires_at?}`; `expires_at` is absent when the row is kept until deleted. Order: pinned first, then newest.

New code: `UNKNOWN_MEMORY` (a row that does not exist or has expired).

Sensitive (`x-atlas-sensitive`): `MemoryRow.text`, `MemoryEdit.text`, `MemoryWipe.step_up_token`.

Schema definitions to add (`$defs`), with the six client types added to the `ClientMessage` type enum and `if/then` list, and `memory.listed` to the `ServerMessage` ones (`memory.list` uses `Empty`):

```json
"MemoryId": { "type": "string", "pattern": "^memory:row/[0-9]{1,12}$" },
"MemoryForget": { "type": "object", "additionalProperties": false, "required": ["id"],
  "properties": { "id": { "$ref": "#/$defs/MemoryId" } } },
"MemoryPin": { "type": "object", "additionalProperties": false, "required": ["id", "pinned"],
  "properties": { "id": { "$ref": "#/$defs/MemoryId" }, "pinned": { "type": "boolean" } } },
"MemoryEdit": { "type": "object", "additionalProperties": false, "required": ["id", "text"],
  "properties": { "id": { "$ref": "#/$defs/MemoryId" },
    "text": { "type": "string", "minLength": 1, "maxLength": 500, "x-atlas-sensitive": true } } },
"MemorySettingsSet": { "type": "object", "additionalProperties": false, "minProperties": 1,
  "properties": { "inject": { "type": "boolean" }, "auto_extract": { "type": "boolean" },
    "extracted_retention_days": { "enum": [7, 30, 90, 365] } } },
"MemorySettings": { "type": "object", "additionalProperties": false,
  "required": ["inject", "auto_extract", "extracted_retention_days"],
  "properties": { "inject": { "type": "boolean" }, "auto_extract": { "type": "boolean" },
    "extracted_retention_days": { "enum": [7, 30, 90, 365] } } },
"MemoryWipe": { "type": "object", "additionalProperties": false, "required": ["step_up_token"],
  "properties": { "step_up_token": { "type": "string", "pattern": "^[A-Za-z0-9_-]{16,128}$", "x-atlas-sensitive": true } } },
"MemoryRow": { "type": "object", "additionalProperties": false,
  "required": ["id", "text", "pinned", "tainted", "created_at"],
  "properties": { "id": { "$ref": "#/$defs/MemoryId" },
    "text": { "type": "string", "minLength": 1, "maxLength": 2000, "x-atlas-sensitive": true },
    "pinned": { "type": "boolean" }, "tainted": { "type": "boolean" },
    "created_at": { "type": "integer", "minimum": 0 }, "expires_at": { "type": "integer", "minimum": 0 } } },
"MemoryListed": { "type": "object", "additionalProperties": false, "required": ["rows", "settings", "truncated"],
  "properties": { "rows": { "type": "array", "maxItems": 200, "items": { "$ref": "#/$defs/MemoryRow" } },
    "settings": { "$ref": "#/$defs/MemorySettings" }, "truncated": { "type": "boolean" } } }
```

### services.md 1.15.0

On `core.sock`, `atlas-ui` may also call `memory.list`, `memory.forget`, `memory.pin`, `memory.edit`, `memory.settings`, and `memory.wipe`. No other peer. atlas-ui checks the device, privacy mode, the rate limit and (for wipe) the step-up token before it forwards. atlas-core writes `memory-settings.json` in its `StateDirectory` (0600, atomic replace) on a settings change. Row text is never logged; atlas-core logs ids and counts.

### contracts/README.md

A "Memory tab (since events.v1 1.15.0)" rule with the table above, and `UNKNOWN_MEMORY` in the `request.result` code catalogue.

## Who is affected

- atlas-ui forwards six messages and emits one. Old clients ignore `memory.listed` (MINOR).
- atlas-core answers six operations for atlas-ui only.
- The HUD gains Settings → Memory. Mock scenarios gain canned rows.
- No other service's socket, allowlist, or credential changes.

## Tests (on the branch, or added when applied)

- Store: list order and the 200 cap; pin sets `expires_at` NULL and survives a purge past the old deadline; unpin sets it from the retention setting and a purge removes the bytes from the file; edit of a pinned row keeps it pinned; a tainted row cannot be pinned or edited; wipe leaves no row text in the database file.
- Settings: load, save (0600), bad fields fall back to defaults; `inject` off keeps rows out of the planner messages; `extracted_retention_days` changes the lifetime of newly learned rows.
- After the contracts are applied: atlas-ui refusals (kiosk, privacy, PIN, rate limit), `memory.listed` withheld in privacy mode, mock scenarios validated.
