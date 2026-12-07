# Proposal: the research trail (what a research task did, step by step)

- **Date:** 2026-12-07
- **Author:** Claude Code session with the owner (branch `feat/research-trail`)
- **Contracts:** `contracts/events.v1.schema.json` (now 1.11.0), `contracts/services.md` (now 1.9.1), and a new "Research trail" rule in `contracts/README.md`
- **Bumps:** events.v1 MINOR to **1.12.0** (one client message, one server message, one definition; all additive; no new code). services.md MINOR to **1.10.0** (one new `core.sock` operation for `atlas-research`, one for `atlas-ui`; a new file in `atlas-core`'s state directory).
- **Status:** Approved by the owner 2026-12-07, as written. Applied in events.v1 1.12.0 and services.md 1.10.0.

## What

Clicking a task in the HUD's **Research** panel opens its **trail**: every step the task took, in order, with times. For example:

```text
+0.0 s   queued        "heat pumps"
+0.1 s   started       interactive · budget 60 s, 12 pages
+1.4 s   search        9 results
+2.2 s   fetched       en.wikipedia.org/wiki/Heat_pump → src-1 · 41 KB · 0.8 s
+2.9 s   skipped       www.example.com/heat-pumps · refused (HTTP 403)
+3.5 s   skipped       www.example.org/guide · redirected elsewhere (not followed)
  …
+9.8 s   checked       6 quotes from 4 sources, all verified
+31.0 s  summarized    8 of 8 statements linked to a source
+31.0 s  done          4 sources · 31 s · 212 KB
```

A running task's trail grows while the dialog is open. A failed task's trail shows where it stopped and why. For example, the 2026-12-07 "technology" request that ended with no usable sources would have shown each page skipped and the reason.

### 1. Where it is recorded and kept

- **`atlas-research` writes the entries** as the task runs (`atlas.research.runner.run_task`, the same points that emit `task.progress` today). On the Mac dev server the runner runs inside the dev server and hands the entries straight to the store; on the Pi it sends them over `core.sock` (below).
- **`atlas-core` keeps them** (`research-trail.jsonl` in its state directory, `/var/lib/atlas/core` on the Pi). `atlas-core` already sees every research task, from the Pi service and from the dev server alike, and it already validates `task.progress` from `atlas-research`. It validates each entry against `TrailEntry` too, and refuses anything else.
- **Retention:** one file per UTC day (`research-trail.jsonl.YYYY-MM-DD`), each deleted after **30 days**, and at most 4 MiB per file. This follows the research query log (PT-14), which holds the same kind of data. At most **200 entries per task**; after that only the final entry is kept.

### 2. services.md 1.10.0

| Socket | New operation | From | Meaning |
|---|---|---|---|
| `core.sock` | `research.trail` | `atlas-research` only | `{task_id: Id, entry: TrailEntry}`. Appends one entry. `atlas-core` refuses an entry for a task it hasn't seen in `research.progress` (`UNKNOWN_TASK`). |
| `core.sock` | `task.trail.get` | `atlas-ui` only | Forwards the HUD's request (below), with the asking device's id and role. |

`atlas-core`'s state directory gains `research-trail.jsonl*`. No new socket, user, port, credential or allowlist entry.

### 3. events.v1 1.12.0

**Client → server.** `task.trail.get` `{task_id: Id}`, answered by `request.result`.

- Needs a **remote** device. On the kiosk the answer is `FORBIDDEN_DEVICE`, because the trail names the pages a question led to, which is more than the panel shows.
- Refused while that device is in **privacy mode** (`PRIVACY_MODE`), like `device.list`.
- An unknown or expired task (older than 30 days, or never seen): `UNKNOWN_TASK`.
- At most 60 per minute per device (`RATE_LIMITED`); the HUD asks again after each `task.progress` for that task while the dialog is open.

**Server → client.** `task.trail` `{task_id: Id, entries: TrailEntry[] (≤ 200), truncated: boolean}`. It goes to the asking device only, never in `sync.snapshot`, and is withheld from a device in privacy mode (added to the privacy filter's withheld types).

**`TrailEntry`** (closed object, `additionalProperties: false`):

| Field | Type | When |
|---|---|---|
| `at` | `EpochMs` | always |
| `step` | integer ≥ 0 | always; the same count as `task.progress.step` |
| `kind` | `queued` · `started` · `search` · `fetch` · `skip` · `checked` · `summarized` · `finished` | always |
| `query` | string ≤ 200, **`x-atlas-sensitive`** | `search`: the query that was sent to SearXNG |
| `hits` | integer ≥ 0 | `search` |
| `url` | string ≤ 300, **`x-atlas-sensitive`** | `fetch`, `skip`: scheme, host and path. The query string and fragment are **dropped**, as in today's log lines. |
| `source_id` | `src-N` | `fetch`: the source this page became |
| `bytes` | integer ≥ 0 | `fetch` |
| `ms` | integer ≥ 0 | `search`, `fetch`, `skip`, `summarized`: how long that step took |
| `code` | `UPPER_SNAKE`, ≤ 48 (the schema's `Code`) | `skip`: why: `REFUSED`, `UNREADABLE`, `EMPTY_TEXT`, or the research gateway's refusal code (`REDIRECT`, `FETCH_FAILED`, `BUDGET_PAGES`, `BUDGET_BYTES`, `BUDGET_TIME`, `DENYLIST`, `DNS_FAILED`, …; amended at implementation, so the trail keeps the gateway's own reason). `search` that failed: the gateway's code (`SEARCH_FAILED`, …). `finished`: `DONE`, `FAILED`, `KILLED`, `KILL_SWITCH`, `NO_SOURCES` |
| `http_status` | integer 100–599 | `skip` when the page answered with an error |
| `counts` | object of small non-negative integers: `claims`, `verified`, `sources`, `statements`, `linked` | `checked`, `summarized`, `finished` |
| `unattended` | boolean | `started` |
| `fallback` | boolean | `summarized`: true when the model gave no usable summary and the short fallback was used |

**Codes.** None new. Reused: `UNKNOWN_TASK` (already `task.kill`'s), `FORBIDDEN_DEVICE`, `PRIVACY_MODE`, `RATE_LIMITED`.

### 4. The HUD

- Each task in the Research panel becomes a button that opens a **Trail** dialog, the same kind of dialog as Holdings.
- The dialog shows one line per entry, with the time since `queued`. URLs are **plain text, not links**: they are untrusted, and a click from the HUD should never be a way to visit a page. A **Copy** button copies a URL.
- While the task is active the dialog sends `task.trail.get` again after each `task.progress` for that task. It stops once the task is `done`, `failed` or `killed`.
- If privacy mode turns on, the dialog closes and drops what it showed. On the kiosk there is nothing to click.

## Why

- Today a research task shows only a status, a step count and a time bar. When a write-up is short or a task finds nothing, there's no way to see why without reading the Pi's journal over SSH. The two open research follow-ups from 2026-12-07 (short write-ups; broad topics ending with no usable sources) are both of this kind.
- The information already exists, scattered across `log.info` lines in `atlas.research` (which drop URLs after 60 characters and keep no structure). The trail records it once, with fixed fields, where the HUD can read it.

## Security and privacy

- **No page text, no model text.** An entry holds the user's own query, public URLs the gateway already fetched, counts, codes and timings. It never holds fetched page text, quotes, the summary, or model output. `TrailEntry` is closed and every string field has a length limit, so there's no field that page or model text could be put into.
- **Nothing reaches the planner.** The trail is written by the runner and read only by the HUD, through `atlas-core`'s store. It is never added to planner context, the `VariableStore` or chat history (ADR 0001 and its research exception are unchanged).
- **Stored unencrypted on the card, for 30 days.** The same data class and lifetime as the research query log (PT-14), and the same T10 note: someone holding the Pi's card can read 30 days of research topics and the pages they led to. `docs/runbooks/theft.md` gets one line beside the query log's.
- **Who can read it:** a paired remote device, not in privacy mode. The kiosk can't. Privacy mode withholds `task.trail`, as it does `devices.listed`.
- **Logging:** `query` and `url` are `x-atlas-sensitive`, so `redact_for_log` drops them. The existing `log.info("research fetch skipped …")` lines stop printing URL prefixes: the trail replaces them, and the journal then holds codes only.
- **Validation at the boundary:** `atlas-core` checks each `research.trail` entry against `TrailEntry` and against a task it knows, just as it does `research.progress`. A compromised `atlas-research` could write misleading entries about its own tasks. It can already do that with `task.progress`, and it still has no field for free text.

## What doesn't change

- `task.progress`, `research.progress`, `research.complete` and the kill paths.
- The research budget, the gateway, the allowlist, the egress query log.
- Audit records: the trail is a diagnostic, not an audit trail. The egress gateway's audit records stay the authority on what was fetched.

## Not in this change

- **A history of old trails.** The panel lists only the tasks `atlas-ui` knows about now, so a trail can be opened only from those. Listing older trails (from the 30-day store) is a later change if it turns out to be wanted.
- **Clickable links** to the fetched pages. Possible later, behind a confirmation, if the owner wants it.
