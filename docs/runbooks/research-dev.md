# Runbook: interactive research (Mac + Pi)

Source: PLAN §2.13 / §5.5, Phase 5. **Interactive research is live on the Pi** (`atlas-research` + `atlas-search` / SearXNG + `egress-research.sock`, 2026-12-07; KS-1 verified). This runbook is the Mac/dev path (`--research` / `--research-fake` / `--searx-url`). Overnight schedule + window policy work on the Mac with optional hostd wake; Pi overnight + 7-night trial still open.

## What this gives you

- Say **`research solar panels`** (scripted model) or ask the live model to research something.
- ATLAS queues a task, searches (fake corpus by default, or a private SearXNG), fetches pages through the research gateway, extracts **main content** with trafilatura when the `research` extra is installed (else the HTML sanitizer), verifies quotes, then asks the Mac LLM for a short **cited** prose summary in chat (not a raw title/snippet dump). Every `[src-N]` in that summary must name a source it was given (else it shows as `[unverified]`), and a summary with statements not linked to a source gets a note and the `citation_failures` flag. If the model is unavailable, chat gets a short fallback instead.
- Live fetches refuse the Mac's own global IPv6 /64 (the home network), have a 30 s total deadline, and stop at once on Kill. Hidden page text (`display:none`, `font-size:0`) is dropped.
- Overnight runs stop at 06:00. List, disable or delete approved schedules: `.venv/bin/python -m atlas.research.schedule_store --db .atlas-dev/research-schedules.sqlite3 list` (or `disable ID`, `delete ID`; no PIN, it only removes unattended work). At most 10 are enabled.
- The **Research** panel shows progress; **Kill** / **Kill switch** stop the task and revoke its gateway token (KS-1).
- Research never sees email, Discord, calendar or memory (existing `RESEARCH_NEEDS_USER` / PlainText question rules). Fetches need **provenance** (search hit or link from an already-fetched page). Private addresses are blocked (RT-9).

## Run (fake corpus, no network)

```sh
cd backend
# Fake corpus (no network): demos and tests only. It knows four topics; anything else finds nothing.
.venv/bin/python -m atlas.ui_server.dev --research-fake --voice --lan --google --discord \
  --backend lmstudio --base-url http://127.0.0.1:1234 \
  --model google/gemma-4-e4b --reasoning-effort none --no-hostd
```

`--research` alone means real search on SearXNG at `http://127.0.0.1:8888` (next section). If SearXNG isn't answering, the dev server refuses to start and says how to fix it. It no longer falls back to the fake corpus without saying so: that fallback caused the "no usable sources" replies on 2026-12-01.

Without any research flag, `queue_research` fails at once with "Web research is off on this dev server…", and the model hears `NOT_AVAILABLE`, so it can't claim the task was queued.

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
- **Contact URL:** Wikipedia (and Wikidata/OSM) refuse to load without `general.contact_url` / `SEARXNG_CONTACT_URL`. Compose defaults to `mailto:atlas-searxng-dev@localhost`; override with a real `mailto:` if you want.

### Engine bake-off (Mac, 2026-11-30)

PLAN §2.13 asks for a small set (3–5 general engines + Wikipedia) chosen by reliability from the home IP. Measured with `python3 deploy/searxng/bakeoff.py` (`!bang` queries so hits are attributed correctly):

| Engine | Home-IP result | Keep? |
|---|---|---|
| **brave** | 3/3 queries, stable hits | yes |
| **google cse** | 3/3 queries, stable hits | yes |
| **bing** | intermittent; works often enough as a third general | yes |
| **wikipedia** | needs `contact_url` (now set); rate-limits if hammered | yes |
| duckduckgo | frequent CAPTCHA / access denied from this IP | no |
| qwant / google | access denied | no |
| startpage / mojeek | bangs did not isolate under the old full engine set | no |

`settings.yml` uses `use_default_settings.engines.keep_only` for **brave**, **google cse**, **bing**, **wikipedia**. Re-run the bake-off after changing the list or moving networks; update the table if another engine wins.

```sh
python3 deploy/searxng/bakeoff.py
docker compose -f deploy/searxng/docker-compose.yml up -d --force-recreate
```

## Writing from research (essays and reports)

Ask for a piece of writing ("write a 500 word essay about technology and communication", "draft a report on heat pumps"). The model calls `queue_research` with `form` (`essay` or `report`), `words` (150–1000, default 500) and `tone` (`neutral`, `academic` or `casual`). It shouldn't ask about length or tone first; the JARVIS voice tells it so.

- Research gathers up to 6 usable pages instead of 4, then a separate model call writes the piece from the verified evidence only, citing `[src-N]` (`atlas/research/summarize.py`, `WriteStyle`). The call has no tools and no private data, as for summaries.
- The citation check is the same as for summaries: unknown ids become `[unverified]`, and a piece with too few linked statements gets the note and the `citation_failures` flag.
- It appears in the chat when done. A transcript entry holds at most 4,000 characters (events.v1), so longer writing arrives as several messages, split at paragraphs, with Sources in the last one. It is shown, not spoken.
- On the Pi, atlas-core writes the piece when atlas-research asks for the summary (`research.summarize` names the task) and keeps the full text. `research.complete` carries only 4,000 characters. atlas-research there still gathers 4 pages, because `research.enqueue` carries no form.

## The research trail (what a task did, step by step)

Click a task's title in the **Research** panel to open its trail: when it was queued and started, the search (query, number of results), every page fetched (address, `src-N`, size, time) or skipped (address and why: refused with the HTTP status, unreadable, redirected, the gateway's own refusal such as `DENYLIST`, or a budget), the citation check, the summary (statements linked, or the fallback), and how it ended. While the task runs, the dialog updates after each step.

- **Where it's kept:** atlas-core, in `research-trail.jsonl*` (the dev server: `<--dir>/research-trail/`; the Pi: `/var/lib/atlas/core/`). One file per UTC day, deleted after 30 days, at most 200 entries per task. The runner records the entries (`atlas/research/trail.py`); on the Pi atlas-research sends them as `research.trail` and atlas-core checks each one against `TrailEntry`.
- **What's in it:** the query, page addresses without their query string or fragment, counts, codes and timings. Never page text, quotes or model output, and none of it reaches the planner. Addresses are shown as plain text with a Copy button, not as links.
- **Who sees it:** remote devices, not in privacy mode. Not the kiosk. `query` and `url` are sensitive in events.v1, so neither reaches a log; the skipped-page log lines now carry the code only.
- **Contract:** events.v1 1.12.0 (`task.trail.get`, `task.trail`, `TrailEntry`), services.md 1.10.0; rules in `contracts/README.md` ("Research trail").

## Page extraction

Live-fetched HTML uses **trafilatura** (Apache-2.0) from the optional `research` extra to keep article text and drop nav/footer chrome. Install comes with `requirements-dev.lock` (`relock.sh` includes `--extra research`). If trafilatura is missing or returns nothing, ATLAS falls back to the HTML sanitizer’s visible text. Challenge / Cloudflare pages are still rejected before anything is stored.

## Overnight / scheduled research (01:00–06:00 local)

Approve a `research.schedule` (question + `every_minutes` ≥ 60) with HUD + PIN. ATLAS installs it into `--dir/research-schedules.sqlite3` (not via the executor). With `--research-overnight`, the overnight worker:

1. Sleeps until the next **01:00** local open of the research window.
2. Inside the window, for each due schedule: wake the desktop with `SCHEDULED_RESEARCH` when hostd is configured (Mac `--no-hostd` treats the host as already up), run the question as an **unattended** research task (no write tools; UW-1), then mark the next run.
3. Wake failures retry at **+10** and **+20** minutes; after **3** failures → critical local `WAKE_FAILED` alert + morning digest entry (never email/Discord).
4. When the queue drains → `QUEUE_DRAINED` sleep request (hostd may refuse if you are active).
5. Outside the window ATLAS **never wakes** for research (OW-1).

```sh
.venv/bin/python -m atlas.ui_server.dev --research --research-overnight \
  --backend lmstudio --base-url http://127.0.0.1:1234 \
  --model google/gemma-4-e4b --reasoning-effort none --no-hostd
```

Propose in chat: *“Schedule research on solar panels every day”* → Approve + PIN. Or wait until 01:00 with a schedule already installed.

Simulated 7-night / OW checks: `tests/test_research_overnight.py`. A real 7-night desktop trial still needs hostd + WoL.

## Tests

```sh
cd backend
.venv/bin/pytest tests/test_research.py tests/test_research_overnight.py tests/test_research_trail.py tests/test_redteam_core.py -q
```

Covers provenance (RT-8), private addresses (RT-9), oversize bodies (RT-11), citation verification, kill-switch revocation, mocked SearXNG JSON / live-fetch SSRF guards, main-content extraction, and off-hours schedule / wake policy (OW-1..2 style + 7-night sim).

## Not in this slice

- Unix socket `/run/atlas/egress-research.sock` and `PrivateNetwork=yes` sandbox (Pi)
- Live 7-night acceptance against the real Windows desktop (software + sim tests are in; hardware trial open)
- nftables allowlists for engine hostnames (Pi)
- `research.run` one-off approval kind (still a contracts proposal)
