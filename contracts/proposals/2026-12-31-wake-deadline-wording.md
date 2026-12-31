# Proposal: wake deadline wording

- **Date:** 2026-12-31
- **Contracts:** events.v1 PATCH **1.25.1** and the `PowerController` interface PATCH **1.0.1** (text only; no field, type or limit changes).
- **Status:** Approved by the owner 2026-12-31, as proposed. The behaviour it describes is decided in [ADR 0006](../../docs/adr/0006-wake-deadline.md).

Interactive wakes now have 120 s, like unattended ones. Two contract texts still said 60 s:

- `contracts/events.v1.schema.json`, `deadline_ms`: "60000 for interactive wakes, 120000 for unattended (§5.4, §5.5)." becomes "120000 (ADR 0006)."
- `backend/atlas/power/interface.py`, `deadline_monotonic`: the comment "60 s interactive, 120 s unattended" becomes "120 s (ADR 0006)".
