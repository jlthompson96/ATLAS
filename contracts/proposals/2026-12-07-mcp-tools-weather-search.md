# Proposal: MCP tool bridge for weather and web search

**Date:** 2026-12-07
**Target:** `contracts/services.md` (new service + sockets + egress hosts). Possible MINOR bump once the socket ops are fixed. **Not changed in this draft:** events.v1, audit-record.v1, LLM/power interfaces.
**Affected:** `atlas-core` (planner tools), `atlas-egress` (allowlists), new `atlas-mcp` (security-critical: reviewer required), optionally `atlas-panels` / `atlas-research`.
**Status:** Draft — needs owner approval before any contract edit. Speak-typed-replies (HUD Settings) does **not** need this proposal.

## Why

The owner wants ATLAS to answer weather and search the web **automatically** in chat — not only when the user says "research" (`queue_research`) or glances at the Weather panel. Prefer **MCP connections** to dedicated weather and search servers over inventing new ad-hoc HTTP clients in atlas-core.

Today (confirmed 2026-12-07):

- Weather is **HUD-only**: `atlas-panels` → Open-Meteo via egress → `panel.publish` / `panel.update`. No figures feed into core (unlike `portfolio.figures`). The planner has **no** `get_weather` tool.
- Web access is **only** async `queue_research`. Tool return to the planner is just “queued …”; the cited summary is a tainted `transcript.final` and is **not** appended to planner history (ADR 0001 research exception). There is no sync “quick search” tool, and adding one that returns web text into the planner would fight PLAN §2.9 / T3.
- Auto-routing today is essay/report-only (`writing_route.py`); fact questions are not auto-queued.
- The repo has **no** MCP client.

## What (shape)

### 1. New Pi service `atlas-mcp`

- Unix user / unit `atlas-mcp`, `PrivateNetwork=yes`, talks to MCP servers only through `atlas-egress` (HTTP/SSE) or via allowlisted stdio binaries with no network of their own.
- Config (not secrets in the repo): `/etc/atlas/mcp.json` listing enabled servers, transport (`stdio` | `sse`), command/args or URL, and an **allowlist of tool names** exposed to the planner.
- Socket `/run/atlas/mcp.sock` (atlas-core only): `list_tools`, `call_tool` (name + JSON args). Peer via `SO_PEERCRED`.
- Tool results are treated as **untrusted text** (same class as research page text): never trusted planner context, never raw MCP schemas that grant write/network outside the allowlist. Prefer ATLAS-owned structured fields (temps, condition enums) for weather, not provider prose. A search MCP that returns snippets into the planner is **not** acceptable; search should enqueue research (or an equivalent async tainted transcript), not a sync web dump.

### 2. Planner tools (interactive registry)

Two thin wrappers (names TBD; likely `mcp_weather` / `mcp_search` or a single `mcp_call`):

- Interactive context only (not unattended overnight unless explicitly allowlisted later).
- Tag `read` (or a new tag if policy needs it). Policy engine + audit on every call.
- Args validated against a **local** JSON schema we pin, not whatever the remote MCP advertises at runtime (supply-chain / prompt-injection surface).
- Rate limits and max result bytes on the socket.

### 3. Egress / hosts

Each enabled SSE/HTTP MCP server hostname must appear in `services.md` §3 via this proposal's follow-up once chosen. Stdio MCP servers that need the network themselves are refused (they would bypass nftables skuid policy).

### 4. First servers (owner to pick)

Candidates (illustrative; not committed):

| Need | Example MCP | Notes |
| --- | --- | --- |
| Weather | Open-Meteo–backed MCP, or a thin local stdio wrapper around the same allowlisted Open-Meteo host panels already use | Prefer reusing the existing egress host over a third party |
| Web search | SearXNG MCP wrapping `atlas-search`, or an allowlisted search MCP | Prefer home-IP SearXNG already on the Pi over a cloud search API |

## Alternatives

| Option | Pros | Cons |
| --- | --- | --- |
| **A. MCP bridge (this proposal)** | Matches the owner's ask; reusable for later tools | New service, contracts, review; MCP ecosystem quality varies; search still must not sync web text into the planner |
| **B. Native path (recommended if MCP is not required for v1)** | Fits today's architecture; no MCP risk | Not MCP |
| **C. Prompt-only “call queue_research more”** | No contracts | Model often answers from weights; weather still unsolved |

**Option B detail (safe minimal, mirror portfolio):**

1. **Weather (home only):** `atlas-panels` pushes last-good ATLAS-parsed numbers into core (`weather.figures` on `core.sock`, proposal required — same class as `portfolio.figures`). Interactive READ tool `get_weather` + optional deterministic “what's the weather?” template. No per-chat Open-Meteo hit (keep ≤48/day). Arbitrary places → `queue_research` or a later geocoding proposal, not model-invented lat/lon.
2. **Web:** do **not** add a sync search tool. Tighten persona / optional user-word matcher so current-fact questions auto-call existing `queue_research` (`form=summary`); result stays async tainted transcript. Optional later: tighter lookup budget on the research gateway — still async, same isolation.

## Open questions for the owner

1. Confirm **A (MCP)** vs **B (native get_weather + auto queue_research)** for v1. Owner previously preferred MCP for this feature; B is faster and safer for weather-at-home.
2. If A: which weather MCP and which search MCP (URLs/packages), stdio vs SSE? Prefer Open-Meteo host already allowlisted + on-Pi SearXNG.
3. Should overnight / unattended contexts get any MCP (or `get_weather`) tools?
4. Max calls per turn / per hour?

## Out of scope

- Editing contracts until this proposal is approved.
- Letting the model invent MCP tool names beyond the pinned allowlist.
- Sync web/snippet text into the planner (ADR 0001 / PLAN §2.9).
- Hosted LLM / cloud MCP that sees private email/Discord/calendar content.
