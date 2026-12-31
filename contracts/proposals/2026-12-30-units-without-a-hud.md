# Proposal: reply units for Discord and briefings, and weather in briefings

**Date:** 2026-12-30  
**Target:** the "Reply units" rule in `contracts/README.md` (amends proposal 2026-12-11-reply-units). No message shape changes in events.v1 or services.md. Recorded as services.md PATCH 1.24.1.  
**Affected:** `atlas-core` only (`atlas/core/control.py`, `atlas/core/registry.py`, `atlas/jobs/runner.py`). No change to atlas-ui, the HUD, atlas-discord or atlas-mcp.  
**Status:** Approved by the owner as proposed, both parts (2026-12-30). Applied as services.md 1.24.1.

## Why

The HUD sends its unit with each question, and atlas-core uses it for that request only. Two kinds of turn have no HUD behind them:

- **Discord DMs** run with the default, so the weather comes back in Celsius and km/h for an owner whose HUD is set to Fahrenheit.
- **Briefings** (scheduled jobs) also run with the default. They have a second problem: the `unattended` registry has no `mcp_weather`, so a briefing asked to include the weather cannot look it up. The model can only decline or make it up.

## Change

**1. atlas-core remembers the last unit a HUD sent.**

- When `text.input` or `voice.input` carries a valid `units`, atlas-core keeps that value as the default for turns without a HUD: Discord DMs and scheduled jobs.
- It is stored as one enum value in `reply-units.json` in atlas-core's state directory (0600, atomic), and written only when it changes. The Mac dev server and the CLI keep it in RAM.
- A HUD question still uses its own unit. A HUD request without `units` still means metric, and does not change the remembered value.
- With nothing remembered, or an unreadable file, the default stays metric.
- The value is an enum, not content, so it is also remembered in privacy mode.

This replaces "never stored" in the 2026-12-11 proposal, and adds one sentence to the README rule: "atlas-core remembers the last value and uses it for turns that have no HUD (Discord DMs, scheduled jobs)."

**2. `mcp_weather` joins the `unattended` registry.**

- It is tagged `read`. It takes no arguments, so the model cannot send anything out through it.
- Its output is ATLAS's own text and numbers for the home location, never provider text, so it is not tainted.
- It needs no new egress, credential or socket: atlas-core already calls `mcp.sock` for interactive turns.
- UW-1 still holds: the registry has no write tool, and no queue tool. `mcp_search`, the health tools and the portfolio stay out.

## Tests

- A Discord turn and a job run use the last HUD unit, metric when there is none, and the value survives a restart.
- A HUD question's own unit wins over the remembered one.
- A bad or missing file means metric. The file is 0600 and is not rewritten when nothing changed.
- The exact unattended tool list in `test_core_registry.py` gains `mcp_weather` and nothing else.

## Limits

- With two HUDs on different units, the last one used wins.
- After the update the default stays metric until the first HUD question.
- The model still decides whether to call the weather tool in a Discord turn or a briefing. Only plain weather questions in the HUD are answered in code (release 30).

## Alternatives considered

- **A units setting on the Pi.** Rejected on 2026-12-11 because it can disagree with the HUD. Remembering the HUD's own choice avoids a second setting.
- **Units only, without the weather tool in briefings.** Smaller, but changes nothing the owner would see in a briefing.
- **Always Fahrenheit.** Simplest, but ignores the setting.
