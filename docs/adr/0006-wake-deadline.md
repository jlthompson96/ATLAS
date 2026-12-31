# ADR 0006: A desktop wake may take up to 120 seconds

- **Status:** Accepted 2026-12-31 (owner: "it wakes after about 80 second so make it max 120sec").
- **Date:** 2026-12-31
- **Decision record:** amends PLAN §5.4 (hard deadline 60 s), the §4 cold-start row, and tests CT-3, CT-4, FI-1 and FI-2, which now use 120 s.
- **Contract change:** none to behaviour or schema. `Wake.deadline_ms` already allows up to 300000. Its description, and a comment in `backend/atlas/power/interface.py`, were updated in events.v1 1.25.1 and `PowerController` 1.0.1 ([the proposal](../../contracts/proposals/2026-12-31-wake-deadline-wording.md)).

## Context

The desktop needs about 80 seconds from the first packet until the model answers (the owner's observation, not a benchmark; B6 has not been run). With a 60 s limit, ATLAS reported a failed wake and queued the request while the desktop was still starting.

## Decision

Interactive wakes get 120 s, the same as unattended ones. `WAKE_DEADLINE_S` in `backend/atlas/power/controller.py` is the only place it is set. Packets are still sent at 0, 2, 5, 10 and 20 s.

## Consequences

- A slow wake now ends in an answer.
- When the desktop really is off, ATLAS takes 120 s to say so instead of 60 s. The HUD shows the stage and the time left throughout.
- The plan's cold-start target (p50 ≤ 30 s) and its Phase 1 exit criterion (p95 ≤ 60 s) are not met by an 80 s wake. This makes ATLAS wait for the desktop; it does not make the desktop faster.
