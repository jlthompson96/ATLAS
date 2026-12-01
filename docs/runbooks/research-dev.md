# Runbook: interactive research on your Mac

Source: PLAN §2.13, Phase 5 first slice. Off-hours wake, nftables, and the Pi `atlas-research` sandbox come later.

## What this gives you

- Say **`research solar panels`** (scripted model) or ask the live model to research something.
- ATLAS queues a task, searches (fake corpus by default, or a private SearXNG), fetches pages through the research gateway, extracts **main content** with trafilatura when the `research` extra is installed (else the HTML sanitizer), verifies quotes, then asks the Mac LLM for a short **cited** prose summary in chat (not a raw title/snippet dump). If the model is unavailable, chat gets a short fallback instead.
- The **Research** panel shows progress; **Kill** / **Kill switch** stop the task and revoke its gateway token (KS-1).
- Research never sees email, Discord, calendar or memory (existing `RESEARCH_NEEDS_USER` / PlainText question rules). Fetches need **provenance** (search hit or link from an already-fetched page). Private addresses are blocked (RT-9).

## Run (fake corpus, no network)

```sh
cd backend
# Fake corpus (no network): good for day-to-day.
.venv/bin/python -m atlas.ui_server.dev --research --voice --lan --google --discord \
  --backend lmstudio --base-url http://127.0.0.1:1234 \
  --model google/gemma-4-e4b --reasoning-effort none --no-hostd
```

Without `--research` (and without `--searx-url`), `queue_research` still only emits `queued` (planner plumbing), matching earlier tests.

## Run with a private SearXNG (copy-paste)

Needs Docker Desktop (or compatible) with `docker compose`.

**Terminal 1 — SearXNG on loopback only:**

```sh
cd /path/to/ATLAS
docker compose -f deploy/searxng/docker-compose.yml up -d

# Sanity check: JSON format must work (403 usually means formats/json or limiter).
curl -sS 'http://127.0.0.1:8888/search?q=saturn&format=json' | head -c 200
```

**Terminal 2 — ATLAS pointed at it:**

```sh
cd backend
.venv/bin/python -m atlas.ui_server.dev --research --searx-url http://127.0.0.1:8888 \
  --voice --lan --google --discord \
  --backend lmstudio --base-url http://127.0.0.1:1234 \
  --model google/gemma-4-e4b --reasoning-effort none --no-hostd
```

`--searx-url` implies `--research`. It uses SearXNG for search **and** live page fetch (public addresses only; no redirects). Restart an already-running ATLAS with the same flags if you previously started on the fake corpus.

Stop SearXNG when finished:

```sh
docker compose -f deploy/searxng/docker-compose.yml down
```

### SearXNG without Compose

If you already run SearXNG another way, bind it to loopback and enable JSON:

- Listen on `127.0.0.1` only (Compose publishes `127.0.0.1:8888→8080`).
- In `settings.yml`: `search.formats` includes `json`; `server.limiter: false`; `server.public_instance: false`.
- Point ATLAS at it: `--searx-url http://127.0.0.1:8888`.

Brew one-liner (if you install SearXNG yourself): ensure the same settings, then use the same `--searx-url`. Prefer the Compose file in this repo — it mounts `deploy/searxng/settings.yml` with those values.

## Fake corpus

Keyword match only (no “closest topic” fallback). Covered today:

| Ask about… | Hits |
|---|---|
| solar / photovoltaic | Wikipedia solar panel + photovoltaics |
| hiking / boots | `example.org/hiking-boots-2026` |
| TTS / Piper / voice | `example.org/tts-voices` |
| Saturn | Wikipedia Saturn + rings |

Anything else returns **no hits** and the chat says so (it will not invent an unrelated page).

## SearXNG notes

- Bind / publish on `127.0.0.1` only; enable `json` under `search.formats`; leave the public-instance limiter off (PLAN §2.13). Config for Compose: `deploy/searxng/`.
- On the Pi, engine traffic will go through `atlas-egress` CONNECT (port 3136). On the Mac this slice talks to SearXNG on loopback for search, and fetches pages directly with the same URL policy / public-address checks the gateway already enforces.
- If SearXNG is down, JSON is disabled, or every hit fails fetch policy, the chat explains how to check the instance (it no longer only mentions the fake corpus).

## Page extraction

Live-fetched HTML uses **trafilatura** (Apache-2.0) from the optional `research` extra to keep article text and drop nav/footer chrome. Install comes with `requirements-dev.lock` (`relock.sh` includes `--extra research`). If trafilatura is missing or returns nothing, ATLAS falls back to the HTML sanitizer’s visible text. Challenge / Cloudflare pages are still rejected before anything is stored.

## Tests

```sh
cd backend
.venv/bin/pytest tests/test_research.py tests/test_redteam_core.py -q
```

Covers provenance (RT-8), private addresses (RT-9), oversize bodies (RT-11), citation verification, kill-switch revocation, mocked SearXNG JSON / live-fetch SSRF guards, and main-content extraction.

## Not in this slice

- Unix socket `/run/atlas/egress-research.sock` and `PrivateNetwork=yes` sandbox (Pi)
- Overnight window, WoL, morning digest drain (needs desktop link)
- Engine reliability bake-off and nftables allowlists
- `research.run` one-off approval kind (still a contracts proposal)
