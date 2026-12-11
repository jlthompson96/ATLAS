# Proposal: episode notes in the Memory tab (slice 3 of the memory design)

- **Date:** 2026-12-10
- **Author:** Claude Code cloud session, at the owner's request ("continue with the episode summaries").
- **Amends:** slice 3 of [2026-12-10-memory.md](2026-12-10-memory.md) (design approved by Joey on 2026-12-10, episodes default off) and the Memory tab in [2026-12-10-memory-tab.md](2026-12-10-memory-tab.md) (events.v1 1.15.0).
- **Contracts:** events.v1 MINOR **1.16.0** (from 1.15.0). services.md unchanged. One `contracts/README.md` rule extended.
- **Bumps:** events.v1 MINOR: two optional settings fields, one row field. No new message, code, service, socket, port, credential, or egress host.
- **Status:** Approved by Joey on 2026-12-10 as proposed, including both differences. Applied in this change.

## Why

The approved design has a third kind of memory, an episode note: a short paragraph about what the owner said over a quiet stretch, for him to read in Settings. It stays off until he turns it on there, so the Memory tab needs the toggle, the retention choice, and a way to tell a note from a fact.

## What atlas-core does (no contract change; for review)

- **Off by default.** `episodes: false` in `memory-settings.json`.
- **Input: his own lines only.** While notes are on, atlas-core keeps the lines he typed or said, in RAM: at most 40, at most 6,000 characters go to the model. Never a reply, tool output, mail, calendar, Discord, research, or the reader. Nothing is kept from a privacy-mode turn. A remember/forget/list command and a line containing `$` are left out. Turning notes off drops what was waiting.
- **When.** A stretch ends after two hours with no turn, or when the America/New_York day changes (the zone the portfolio digest uses). At most one note per stretch. atlas-core checks every 5 minutes.
- **No wake.** The note is written only if the last `host.status` says the model is ready (`llm_ready`). It never calls the power controller. A stretch that waits more than two days is dropped unwritten.
- **The call.** `tools=None`, a fixed system prompt, and his lines as one user message. The prompt is built in `atlas.core.prompt` (`episode_messages`), so `test_core_taint` still allows only that module and the reader to build messages. A tool call or an error writes nothing. The output is cleaned (control characters out, whitespace collapsed) and capped at 500 characters.
- **Storage.** The same `memories` table, with a new column `category` (`fact` or `episode`). An older database gains the column on open, and its rows are all `fact`. A note is trusted (`tainted = 0`), never pinned, and expires after `episode_retention_days` (7, 30 or 90; default 30). Its provenance is `utterance:episode-<YYYY-MM-DD>`, an existing namespace, so audit-record.v1 needs no change.
- **Never on a planner path.** Injection, `search_memory`, voice "forget that …", the automatic-learning cap and the "same fact again" lookups all read facts only. A note cannot be pinned or edited (`INVALID_MESSAGE`); it can be forgotten or wiped. The voice list says only "I also have notes from December 10 and December 9. They're in Settings, under Memory." That reply is what the six-turn window keeps, so the paragraph never becomes history.
- **Export.** The markdown file gains a fourth section, **Notes**, after Untrusted and only when there is at least one note. Notes are blockquotes like trusted rows, and they are the first rows dropped when the file is cut.

Differences from the approved design, for the owner to decide:

1. The input is his lines since the last note (up to 40), not only the six-turn window. A stretch is usually longer than six turns.
2. A stretch the model was never up for is dropped after two days, instead of "dropped, not queued" at once. This gives a stretch that ends at night a chance to be written the next morning.
3. Still no `preference` category. `category` is `fact` or `episode`.

## events.v1 1.16.0

- `MemorySettingsSet` gains optional `episodes` (boolean) and `episode_retention_days` (`7`, `30`, `90`).
- `MemorySettings` gains the same two fields, required. Servers on 1.16.0 always send them.
- `MemoryRow` gains required `category`: `"fact"` or `"episode"`. An episode row is never tainted and never pinned, and it always has `expires_at`.
- `MemoryPin` and `MemoryEdit` descriptions: an episode row is `INVALID_MESSAGE`.
- No new message type and no new code.

```json
"MemorySettingsSet": { "...": "...", "properties": { "...": "...",
  "episodes": { "type": "boolean" },
  "episode_retention_days": { "enum": [7, 30, 90] } } },
"MemorySettings": { "...": "...",
  "required": ["inject", "auto_extract", "extracted_retention_days", "episodes", "episode_retention_days"],
  "properties": { "...": "...", "episodes": { "type": "boolean" }, "episode_retention_days": { "enum": [7, 30, 90] } } },
"MemoryRow": { "...": "...",
  "required": ["id", "text", "pinned", "tainted", "created_at", "category"],
  "properties": { "...": "...", "category": { "enum": ["fact", "episode"] } } }
```

## contracts/README.md

- The "Memory tab" rule adds the following. Episode notes are written by atlas-core from the owner's own lines only, never while the desktop is asleep. They are never shown to the planner. They can be forgotten, not pinned or edited.
- The "Memory export" rule adds a fourth section, Notes, present only when there are notes.

## Who is affected

- atlas-ui passes the new fields through unchanged.
- The HUD shows notes in the Memory tab, labelled "Note", with Forget only. It adds the toggle "Write a note after each quiet stretch" and "Keep notes for 7, 30 or 90 days".
- The mock gains one canned note.
- No other service changes.
