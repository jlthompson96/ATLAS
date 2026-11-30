# Runbook: interactive research on your Mac

Source: PLAN §2.13, Phase 5 first slice. Off-hours wake, nftables, and the Pi `atlas-research` sandbox come later.

## What this gives you

- Say **`research solar panels`** (scripted model) or ask the live model to research something.
- ATLAS queues a task, searches (fake corpus by default, or a private SearXNG), fetches pages through the research gateway, and writes a short **cited** summary.
- The **Research** panel shows progress; **Kill** / **Kill switch** stop the task and revoke its gateway token (KS-1).
- Research never sees email, Discord, calendar or memory (existing `RESEARCH_NEEDS_USER` / PlainText question rules). Fetches need **provenance** (search hit or link from an already-fetched page). Private addresses are blocked (RT-9).

## Run

```sh
cd backend
# Fake corpus (no network): good for day-to-day.
.venv/bin/python -m atlas.ui_server.dev --research --voice --lan --google --discord \
  --backend lmstudio --base-url http://127.0.0.1:1234 \
  --model google/gemma-4-e4b --reasoning-effort none --no-hostd

# Optional: point at a private SearXNG (JSON format on, bound to 127.0.0.1).
.venv/bin/python -m atlas.ui_server.dev --research --searx-url http://127.0.0.1:8888 …
```

Without `--research`, `queue_research` still only emits `queued` (planner plumbing), matching earlier tests.

## Fake corpus

Keyword match only (no “closest topic” fallback). Covered today:

| Ask about… | Hits |
|---|---|
| solar / photovoltaic | Wikipedia solar panel + photovoltaics |
| hiking / boots | `example.org/hiking-boots-2026` |
| TTS / Piper / voice | `example.org/tts-voices` |
| Saturn | Wikipedia Saturn + rings |

Anything else returns **no hits** and the chat says so (it will not invent an unrelated page).

## SearXNG (optional)

- Bind to `127.0.0.1` only; enable `json` under `search.formats`; leave the public-instance limiter off (PLAN §2.13).
- On the Pi, engine traffic will go through `atlas-egress` CONNECT (port 3136). On the Mac this slice talks to SearXNG directly for search only; page fetches still go through the in-process gateway rules when using the fake fetch backend. Live page fetch is not the default Mac path yet.

## Tests

```sh
cd backend
.venv/bin/pytest tests/test_research.py tests/test_redteam_core.py -q
```

Covers provenance (RT-8), private addresses (RT-9), oversize bodies (RT-11), citation verification, and kill-switch revocation.

## Not in this slice

- Unix socket `/run/atlas/egress-research.sock` and `PrivateNetwork=yes` sandbox (Pi)
- Overnight window, WoL, morning digest drain (needs desktop link)
- Engine reliability bake-off and nftables allowlists
- `research.run` one-off approval kind (still a contracts proposal)
