# Proposal: MCP tool bridge + health (Withings / Oura)

**Date:** 2026-12-07
**Target:** `contracts/services.md` (MINOR). Optional follow-up: `events.v1` for health reauth HUD frames (mirror Google).
**Affected:** `atlas-core`, `atlas-egress`, new `atlas-mcp`, new `atlas-health` (security-critical: reviewer required), optionally `atlas-ui` / `atlas-panels`.
**Status:** Approved by the owner 2026-12-07 (implement plan: weather, search, Withings, Oura as MCP or equivalent).

## Why

The owner wants ATLAS to answer weather, search the web, and read Withings / Oura **in chat**, without inventing ad-hoc HTTP clients inside atlas-core for every provider. Prefer an MCP bridge for weather/search, and ATLAS-owned OAuth services (google-style) for Withings/Oura — not third-party MCP packages that stash tokens under `~`.

## Locked decisions

1. **Weather + web search:** new Pi service `atlas-mcp` with **ATLAS-owned** handlers (stdio/local tools behind `mcp.sock`). No third-party MCP packages for v1. Network only through `atlas-egress` (CONNECT, panels-style; not `PrivateNetwork`, which would block the proxy).
2. **Withings + Oura:** one Pi service `atlas-health` (systemd-creds, HUD reauth like Google, structured `health.figures` into core). Not third-party Withings/Oura MCPs.
3. **Search isolation:** no sync web/snippet text into the planner. Search enqueues existing `queue_research` (`form=summary`); results stay async tainted `transcript.final`.
4. **Health v1 data:** daily summaries only (Withings weight/metrics + activity/sleep summary; Oura daily sleep / readiness / activity). No ECG/raw HR streams; no Oura `email` scope.
5. **Interactive tools only** (not overnight/unattended).
6. **Phasing:** apply services.md → ship weather/search MCP → then enable health when OAuth apps exist.

## What (services.md)

### `atlas-mcp`

- Unix user / unit `atlas-mcp`. `HTTPS_PROXY` to CONNECT port **3137**; hosts: `api.open-meteo.com` (reuse Open-Meteo; same rounding / ATLAS-owned strings as panels).
- Socket `/run/atlas/mcp.sock`, group `atlas-core`, client **atlas-core only**. Ops: `ping`, `list_tools`, `call_tool` (name + JSON args). Peer via `SO_PEERCRED`.
- Config `/etc/atlas/mcp.json`: enabled tool allowlist. Args validated against **local** pinned schemas.
- Weather returns ATLAS-owned structured fields (temps, condition enum), never provider prose.
- Search tool only signals enqueue-research (core runs `queue_research`); never returns page bodies.

### `atlas-health`

- Unix user / unit `atlas-health`. `HTTPS_PROXY` to CONNECT port **3138**; hosts: `wbsapi.withings.net`, `api.ouraring.com` (token exchange / API). Browser consent for Withings/Oura stays off-Pi (same rule as Google).
- Socket `/run/atlas/health.sock`, group `atlas-ui`, client **atlas-ui only**. Ops: `ping`, `reauth.start` / `finish` / `cancel` / `status` (per vendor `withings` | `oura`), mirroring `google.sock`.
- Credentials: `withings-oauth-client`, `withings-refresh-token`, `oura-oauth-client`, `oura-refresh-token`.
- May call `health.figures` on `core.sock` (atlas-core peer list gains `atlas-health`). Figures stay in core memory for `get_withings` / `get_oura` READ tools; never logged as free text.
- May call `alert.publish` on `core.sock` for `HEALTH_REAUTH_DUE` only (optional later).

### Planner tools

| Tool | Tag | Behaviour |
|---|---|---|
| `mcp_weather` | read | Calls `mcp.sock` `call_tool` weather; home lat/lon from `weather.json` |
| `mcp_search` | read | Enqueues `queue_research` with `form=summary`; returns queued task id only |
| `get_withings` | read | Structured daily figures from core memory |
| `get_oura` | read | Structured daily figures from core memory |

Rate limits (initial): 6 weather and 6 search calls per hour per process; health tools use last-good figures (refresh on a timer inside atlas-health, not per chat hit).

## Out of scope

- Third-party `npx` Withings/Oura MCP packages.
- Sync search snippets into planner history.
- Overnight MCP / health tools.
- ECG / continuous HR / Oura email scope.
