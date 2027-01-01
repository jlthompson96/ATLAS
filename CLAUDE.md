# ATLAS: conventions for every agent

ATLAS is a single-user, privacy-first voice assistant with a HUD. A Raspberry Pi 5 is always on and holds all secrets; a Windows desktop runs the LLM and is woken on demand. **The plan is [docs/PLAN.md](docs/PLAN.md).** Read §0.5 (decisions), §7.0 (how work is split) and the sections your task cites before you change anything. Don't re-open decisions recorded in §0.5 or §10. ADRs in `docs/adr/` amend those rows; the ones that change day-to-day work are under [Decisions already taken](#decisions-already-taken).

## Ground rules

- **Stay inside this repository.** Don't read, reference or copy from other projects on this machine.
- **Contracts are fixed.** `contracts/` and the two interface files (`backend/atlas/llm/interface.py`, `backend/atlas/power/interface.py`) are versioned contracts. Never edit them in a feature branch. To change one, write a proposal in `contracts/proposals/` (process in [contracts/README.md](contracts/README.md)). Current revisions, from each file's own header: events.v1 **1.25.1**, services.md **1.25.0**, hostd.v1 **1.1.0**, audit-record.v1 **1.4.0**, `LLMBackend` **1.0.0**, `PowerController` **1.0.1**. History is [contracts/CHANGELOG.md](contracts/CHANGELOG.md).
- **One agent per git worktree and branch.** Merges need the owner's approval, and the reviewer agent's too for security-critical code (policy engine, executor, egress gateway, portfolio encryption).
- **Check [docs/known-issues.md](docs/known-issues.md)** before working on `backend/atlas/audit/`, `backend/atlas/egress/` or `deploy/`. The issues that blocked Pi provisioning are closed. Open rows remain; the file is the list. Don't treat it as a provisioning blocker.
- **Run the checks for your area before pushing.** [`.github/workflows/checks.yml`](.github/workflows/checks.yml) runs the backend and HUD commands below on every pull request and on pushes to `main`. §8 of the plan lists the acceptance tests per phase; those are not all in CI.
- **Commit only when asked.** Commit messages are imperative and scoped: `hud: add orb lite renderer`, `voice: add a Kokoro voice`.

## Decisions already taken

- **Voice is tap-to-talk** ([ADR 0003](docs/adr/0003-voice-from-client-device.md)). The HUD in a browser is the microphone and the speaker: hold Space, or press Talk. There is no wake word and no USB speakerphone on this path. A room microphone with "Hey Atlas" is a later, optional second source, not the one to build. Speech-to-text is Moonshine. Text-to-speech is Piper or Kokoro. The voice ids are `TTS_VOICES` in `backend/atlas/voice/models.py`: Piper `lessac` and `alan`; Kokoro `jarvis-deep`, `jarvis-prime`, `jarvis-classic`, `bm_lewis`, `bm_george` and `bm_fable`. `jarvis-deep` is `DEFAULT_TTS_VOICE` and the `--tts-voice` default (owner, 2026-12-02), and the HUD's saved preference starts there (`frontend/hud/src/lib/state/settings.svelte.ts`). The HUD list is **Settings → Spoken voice (TTS)**. Setup: [docs/runbooks/voice-dev.md](docs/runbooks/voice-dev.md). **Live on the Pi since 2026-12-07** (`atlas-voice yes`, SHA-verified models under `/var/lib/atlas/voice/models`, Release 10). Unit: `serve --models /var/lib/atlas/voice/models` + `atlas-voice.socket`. Lock: `backend/requirements-voice.lock`; `MemoryDenyWriteExecute=yes` (ARM64 VM, 2026-12-07). `ping` and `set_voice` go to atlas-voice on `voice.sock` (client `atlas-ui` only). An unknown id is `INVALID_MESSAGE`. The id list stays in `models.py`. atlas-ui pings `voice.sock` for the HUD badge (core cannot open that socket). `atlas.voice` sets `ORT_DISABLE_TELEMETRY=1` (onnxruntime otherwise queues telemetry); keep it.
- **The planner's default persona is JARVIS** (`backend/atlas/core/persona.py`). `--persona plain` is the previous functional prompt; the Phase 6 supervised trial uses it (owner, 2026-12-04). The operating rules are the same either way. Fixed lines (time, wake, portfolio alerts, the unlinked desktop) address the user as "sir".
- **Conversation mode** (owner, 2026-12-31; `backend/atlas/core/conversation.py`). Plain talk from the HUD or by voice gets its own short prompt, up to 20 earlier exchanges and no tools. Code decides from the user's words (`is_conversation`): data, live facts, times and actions go to the planner, and so does a follow-up to a turn that used data. A reply that asks for tools, says it cannot see something, or claims an action is dropped and the planner answers. Discord DMs, jobs and the CLI do not use it. When you add a tool or a data source, add its words to `_PLANNER_WORDS`.
- **The model is Gemma 4 E4B**, reasoning off, with a stall guard ([ADR 0004](docs/adr/0004-llm-gemma-4-e4b.md)). The §2.8 "decide after B5" row is closed.
- **Memory** (Joey, 2026-12-10; [proposal](contracts/proposals/2026-12-10-memory.md)). "Remember that…", "forget…", and "what do you remember" are matched in code from the user's words and do not call the model. Explicit rows are pinned until deleted. Automatic learning is **on** by default: a grammar finds spans of that utterance only (never tool output, mail, Discord, calendar, research, or the reader). Since 2026-12-29 those spans wait in a pending queue (`auto_extract_mode`: `review`, the default) until Joey approves them; `save` writes them at once as before. Unpinned, 30-day TTL once approved, and learning does not run while that device is in privacy mode. On the Pi, turn learning off with `{"auto_extract": false}` in `memory-settings.json` next to the database. On the CLI, `--no-memory-extract` turns it off for that process. Trusted, non-expired rows are injected into every planner turn (pinned first, then trusted hits for the current question, then newest remaining facts, 1,200 characters). There is no embedding model. Retrieval uses the user's words only: it drops common stopwords, keeps `will` as a query term, and searches the whole question in eight-term windows. Mail, Discord, calendar, and web text are not searched and are not stored here. Tainted rows stay behind `search_memory`. An empty HUD conversation teaches those commands and shows chips: **Remember that…** and **Forget that…** fill the composer; **What do you remember** sends the list. Privacy mode hides the transcript and those chips. Compact `DEFAULT_LAYOUTS` and HUD `FALLBACK_LAYOUTS` include email and calendar. The Pi database is `/var/lib/atlas/core/memory.sqlite3` and survives a restart. The Mac dev server and the CLI keep memory in SQLite `:memory:` for that process (Joey, 2026-12-10, Mac dev RAM-only). A run leaves no `backend/.atlas-dev/state/memory.sqlite3` and no `memory-settings.json`. The conversation window stays in RAM: the last 20 exchanges, of which the planner is shown 6. Export reads whatever store it is given: `python -m atlas.core.cli --export-memory PATH` (or `-` for stdout) writes non-expired rows as markdown and exits without the model. A default Mac CLI run exports that in-process RAM store, so pass `--memory <path>` to export a file. Settings → Export memories (.md) asks for the PIN and downloads `atlas-memories.md` (events.v1 1.14.0, [proposal](contracts/proposals/2026-12-10-memory-export.md)). Refused in privacy mode (`PRIVACY_MODE`) and on the kiosk (`FORBIDDEN_DEVICE`). Settings → Memory (events.v1 1.15.0, [proposal](contracts/proposals/2026-12-10-memory-tab.md)) lists rows (kept, learned, untrusted) and can forget, keep or let expire, and edit them; it sets `inject`, `auto_extract` and `extracted_retention_days` (7/30/90/365) in `memory-settings.json` (RAM only on the Mac dev server), and wipes with the PIN. Remote devices only; list, pin and edit are refused in privacy mode; forget, settings and wipe are not. Untrusted rows can only be forgotten. Wipe logs the count; it is not audited yet. Conversation history (events.v1 1.18.0, [proposal](contracts/proposals/2026-12-29-history.md)): atlas-core stores the owner's lines and ATLAS's HUD replies in `history.sqlite3` beside the memory DB, 90 days by default (`history_retention_days` in `memory-settings.json`). Privacy-mode turns are not stored. The planner tool `search_history` is read-only and interactive-only; a tainted reply comes back as `$HIST`. Settings → Memory can search, forget one turn, and wipe history with the PIN. The kiosk is refused. Mac dev and the CLI keep history in `:memory:`. `atlas-hostd` opens no history DB. History is not part of `memory.export`. Skills (events.v1 1.19.0, [proposal](contracts/proposals/2026-12-29-skills.md)): a skill is a named procedure of allowlisted planner tools. The model drafts after a successful multi-step turn, or when Joey says "remember how to do this". Drafts use only his words and the tool names that ran; privacy mode, tainted replies and `ask_reader` turns write nothing. Nothing is matched until he approves it in Settings → Skills. Matching is deterministic; the planner gets only the matched active skill's steps (800 characters). Approve, edit and delete need the PIN. The kiosk is refused. The Pi file is `/var/lib/atlas/core/skills.sqlite3`. Mac dev and the CLI keep skills in `:memory:`. `atlas-hostd` stores no skills. Usage counts are recorded. Auto-curation is Phase 5.1. Learning review (events.v1 1.20.0, [proposal](contracts/proposals/2026-12-29-learning-review.md)): after a quiet stretch, and only if the model is already up, atlas-core proposes memory facts, edits, merges and expiries from Joey's own history lines. Output is schema-checked, size-capped, scanned for injection-like text, and stored as pending. Nothing pending is used in a prompt. Settings → Memory shows the queue with Approve (PIN), Edit-then-approve (PIN) and Reject. The kiosk is refused. Privacy mode keeps ids and kinds so he can reject, and hides the text. Pending items expire after `pending_retention_days` (default 30). Mac dev and the CLI keep pending items in RAM. Skill drafts from a review go into the existing Phase 2 Skills queue. Skill curation and the learning timeline (events.v1 1.22.0, [proposal](contracts/proposals/2026-12-29-curation-timeline.md)): the curator is code. An unused active skill is marked stale after `skill_stale_days` (default 30) and archived after `skill_archive_days` (default 60). Archive never deletes. Archived skills drop out of matching and the index. Settings → Skills shows an Archived section; restore needs no PIN; delete needs the PIN. Duplicate pairs are suggestions only. atlas-core runs the curator once a UTC day and does not wake the desktop. Settings → Learning is a chronological view of memory and skill events. The kiosk is refused. Privacy mode keeps timeline structure and hides text. Mac dev and the CLI keep the learning log in `:memory:`. `atlas-hostd` stores nothing. Discord owner channel (events.v1 1.23.0, [proposal](contracts/proposals/2026-12-29-discord-channel.md)): DMs only from Joey's allowlisted user ID. Guild messages are ignored. Inbound text is untrusted. A DM can ask questions and use read-only planner tools. It cannot approve, satisfy PIN step-up, install jobs, or approve memories or skills. Default `discord_reply_mode` is `approve`. `auto_safe` is opt-in and never sends sensitive replies. Privacy mode sends a fixed notice only. Setup: [docs/runbooks/discord-channel.md](docs/runbooks/discord-channel.md). Jobs (events.v1 1.21.0, [proposal](contracts/proposals/2026-12-29-jobs.md)): Joey defines reminders and briefings in his own words. Code parses time and recurrence in local time; the model is a fallback. The job stays pending until he approves it in Settings → Jobs with the PIN. No planner tool installs a job. Reminders post a HUD notice and do not wake the desktop. Briefings follow overnight wake retries (+10 / +20 min, three failures) and then run the unattended registry. A `news` job (events.v1 1.25.0, [proposal](contracts/proposals/2026-12-31-stock-news-jobs.md)) names 1 to 5 tickers; each run reads headlines through atlas-mcp and proposes one Discord post from a fixed template, with no model, wake or portfolio read. That card waits 4 hours and still needs Approve + PIN. Headlines never reach the planner. Pause needs no PIN. The kiosk is refused. Privacy mode refuses new jobs and hides job text. The Pi file is `/var/lib/atlas/core/jobs.sqlite3`. Mac dev and the CLI keep jobs in `:memory:`. `atlas-hostd` stores no jobs. Research schedules and the weekday portfolio digest are unchanged. Episode notes (events.v1 1.16.0, [proposal](contracts/proposals/2026-12-10-memory-episodes.md)) are off by default (`episodes` in `memory-settings.json`, or Settings → Memory). When on, atlas-core writes at most one note (≤ 500 characters; `episode_retention_days` 7/30/90) per quiet stretch (two hours with no turn, or a new New York day) from the user's own lines only, held in RAM, never from a privacy-mode turn, and only if the model is already up (`llm_ready`; never a wake). Notes never reach the planner: injection, `search_memory`, voice forget and the voice list (dates only) skip them, and they cannot be pinned or edited. The prompt is `episode_messages` in `atlas.core.prompt`.
- **`markets.refresh` is events.v1 1.9.0.** Empty payload, from atlas-ui to atlas-market (`market.sock`) only, never through atlas-core. The market capability is a remote device (`FORBIDDEN_DEVICE` on the kiosk); privacy mode refuses it (`PRIVACY_MODE`); no step-up token (owner, 2026-12-02). One quote round if the day's credit budget and the provider's per-minute gap allow; otherwise `RATE_LIMITED`, `BUSY` or `NOT_AVAILABLE`. A socket read that ends while the round is still running is not `NOT_AVAILABLE`. The HUD waits 130 seconds for that answer (`frontend/hud/src/lib/state/hud.svelte.ts`), longer than the 120 s socket read. The Markets and Portfolio panels then update through the usual `panel.update`. The command was added in services.md 1.8.1; the current services.md revision is the header above. Rules: [contracts/README.md](contracts/README.md).
- **Weekday portfolio digest.** With `--discord-post` and `--portfolio-digest`, weekdays at 18:00 America/New_York the dev server fills a fixed template from the portfolio figures (no model) and proposes `discord.post`. Nothing is sent until Approve + PIN. A locked portfolio skips that day. Code: `backend/atlas/integrations/market/portfolio/digest_schedule.py`. Runbook: [docs/runbooks/portfolio-digest.md](docs/runbooks/portfolio-digest.md).

## Untrusted text

Security rules live in code, never only in prompts (PLAN.md §2.9, [ADR 0001](docs/adr/0001-privilege-model.md)). Email, Discord, calendar and web-page text reach the planner only as `$VAR`s from the quarantined reader (`atlas.core.reader`). Only that reader calls `sanitize`. Only `atlas.core.prompt` and that reader construct `Message`s. The exception is below.

**Research exception (ADR 0001, 2026-12-02).** `atlas/research/page_text.py` may call `sanitize`, and `atlas/research/summarize.py` may construct `Message`s. Fetched page text still does not enter the planner.

- Citation checks need the verbatim visible text. The reader returns a schema-constrained paraphrase, so `page_text.py` keeps sanitized text as a plain `str`. Do not wrap it in `TrustedText`, `PlannerContext` or `VariableStore`.
- The summary is a separate model call: `tools=None`, no private data (the user's own question plus the evidence pack). The prose is a user-facing `transcript.final` with `provenance.tainted`. It is not appended to planner history.
- Do not widen the allowlist. `backend/tests/test_core_taint.py` refuses any other caller of `sanitize` or `Message`, and refuses `PlannerContext`, `TrustedText` and `VariableStore` in those two modules (`test_only_the_reader_sanitizes_untrusted_items_into_text`, `test_only_the_prompt_builder_and_the_reader_build_llm_messages`, `test_research_exception_cannot_reach_the_planner`, `test_research_package_cannot_promote_text_into_trusted_context`).

## No secrets in the repo

- Never commit tokens, keys, passphrases, OAuth client secrets, WireGuard keys, `.env` files, real email/Discord/calendar content, or real portfolio data. `.gitignore` blocks the common file types; that is a backstop, not permission.
- Use obviously fake values in examples and tests (`example.com`, `example.org`; the mock PIN `0000` and passphrase `atlas-mock`).
- Fidelity CSV fixtures (Phase 4) are **redacted** copies only: no account numbers, no real quantities.
- Never log secrets or private content. Log IDs, sizes, hashes and timings. Fields marked `x-atlas-sensitive` in `events.v1` go through `redact_for_log()` (`backend/atlas/ui_server/protocol.py`).
- Real secrets live only in systemd-creds on the Pi (contracts/services.md §4).
- **Claude Code sessions go to a cloud service.** Never paste real emails, Discord messages, calendar data, tokens or portfolio data into a session. Fidelity fixtures are redacted *before* they enter the repo or a session.

## Where things run (PLAN.md §7.0, Development environment)

| What | Where it's tested |
|---|---|
| Python backend, contracts, policy engine, portfolio ledger | Natively on this Mac. The same ruff, mypy and pytest commands also run in GitHub Actions on Ubuntu, Python 3.13. |
| Pi-specific behaviour (systemd units and sandboxing, nftables, `systemd-creds`, `chattr +a`, PipeWire) | ARM64 Debian VM or container on the Mac; final check on the Pi |
| HUD | On the Mac against the mock server. The same test, lint, svelte-check and build also run in GitHub Actions on Node 22. Kiosk performance only on the Pi (B8). |
| `atlas-hostd` | Written against a mocked platform layer (power, NVML, idle time); real tests only on the Windows desktop. Not in `checks.yml`. |
| Benchmarks B1–B12 | Real hardware only. Numbers measured on the Mac don't count. Harnesses checked in today are B5 and B10. |

**What runs where today (2026-12-31, Pi release 40, overlay on).** On the Pi, `atlas-audit`, `atlas-egress`, `atlas-core` (WireGuard LLM link, approvals, optional `/etc/atlas/allowlists.json`), `atlas-ui`, `atlas-voice`, `atlas-panels`, `atlas-google` (`systemd-creds` + `google.sock`), `atlas-discord` (`systemd-creds` + `/etc/atlas/discord-channels.json`), `atlas-market` (`systemd-creds` + `market.sock`), `atlas-executor` (`systemd-creds` + `executor.sock`), `atlas-search` (SearXNG), `atlas-research` (interactive; overnight schedule still open), `atlas-mcp` (weather and search tools) and `atlas-health` (Hevy; Withings and Oura reconnect waits for a callback endpoint) are all live, alongside `atlas-backup` (off until USB drives are attached). `atlas-egress` also includes `ResearchEgressServer` (`/run/atlas/egress-research.sock`). Mac still runs the same paths via `python -m atlas.ui_server.dev` (`--voice`, `--research`, `--searx-url`) for local iteration. On the Windows Desktop, LM Studio (`google/gemma-4-e4b`) and `atlas-hostd` + `atlas-hostd-helper` run over WireGuard.

Voice audio on the current path is the browser, not a Pi microphone (ADR 0003). PipeWire stays in the row above because `deploy/systemd/atlas-voice.service` still sets `PrivateDevices=no` for PipeWire/ALSA devices.

Pi deploys are versioned releases under `/var/lib/atlas/releases/` with a `current` symlink (contracts/services.md §6). Each deploy costs microSD writes (§3.5).

## Naming

| Thing | Convention |
|---|---|
| Services, Unix users, systemd units | `atlas-<name>` (user and service share the name); unit file `deploy/systemd/atlas-<name>.service` |
| Python package / modules | `atlas` (`backend/atlas/<area>/`), `atlas_hostd` (`hostd/atlas_hostd/`); snake_case |
| Frontend package | `@atlas/hud` in `frontend/hud/` |
| Event types | `noun.verb` (`state.changed`, `action.pending`) |
| Codes (alerts, errors, results) | `UPPER_SNAKE` (catalogue in contracts/README.md) |
| Audit resource IDs | `<namespace>:<path>` (`gmail:msg/…`, `web:src/42`) |
| Benchmarks | `bench/B<n>-<slug>/`; results in `bench/results/B<n>-<YYYY-MM-DD>.md` |
| ADRs | `docs/adr/NNNN-<slug>.md`, one per decision |

Service names, users, ports, sockets and allowlists come **only** from [contracts/services.md](contracts/services.md).

## Backend (Python 3.13 in CI and on the Pi)

mypy's `python_version` is 3.13. `requires-python` is `>=3.13`. CI installs the dev lock on Python 3.13. The lock header says it was compiled with Python 3.15, which is the Mac dev venv ([docs/runbooks/voice-dev.md](docs/runbooks/voice-dev.md)). Before pushing, run the four commands below the way CI does.

```sh
cd backend
python3 -m venv .venv
.venv/bin/pip install --require-hashes -r requirements-dev.lock   # first time, or after the lock changes

.venv/bin/ruff check .            # lint
.venv/bin/ruff format --check .   # formatting (use `ruff format .` to fix)
.venv/bin/mypy                    # strict type check of the atlas package
.venv/bin/pytest -q               # tests (includes contract tests)
```

Run all four before pushing. CI runs the same four (`pytest -q`) on Python 3.13. The package is used in place (`pytest` sets `pythonpath`; run modules from `backend/` with `python -m`), so there's no editable install.

Tests that need macOS skip themselves when `sys.platform != "darwin"` (Keychain, and the live Mac counters in `test_core_macmetrics.py`). Tests that need GNU tar skip without it. A green Ubuntu run is not a Mac run.

Style: type hints everywhere (mypy strict), `from __future__ import annotations`, frozen dataclasses for value types, asyncio for I/O. On Linux, mypy treats an inline `sys.platform == "darwin"` as a constant and then marks the Mac-only body unreachable. Keep that comparison inside a helper that returns `bool`, as `backend/atlas/core/macmetrics.py` does (`_running_on_macos`).

The `voice` extra is not in `requirements-dev.lock`. On the Mac, atlas-voice runs from `backend/.venv-voice` (Python 3.13) because onnxruntime has no wheel for the dev venv's Python 3.15. 3.13 also matches the Pi. See Dependencies and [docs/runbooks/voice-dev.md](docs/runbooks/voice-dev.md).

### atlas-hostd

No runtime dependencies, and no lockfile of its own. Dev tools come from the backend lock. These checks are not in `checks.yml`. `mypy` here is `platform = "win32"` (`hostd/pyproject.toml`). [hostd/README.md](hostd/README.md) also builds a `.venv` inside `hostd/` from that same lock; either venv works. From `hostd/`, with the backend venv:

```sh
../backend/.venv/bin/ruff check .
../backend/.venv/bin/ruff format --check .
../backend/.venv/bin/mypy
../backend/.venv/bin/pytest
```

Details and the Windows checklist: [hostd/README.md](hostd/README.md).

## Mock event server (HUD development)

```sh
cd backend
.venv/bin/python -m atlas.ui_server.mock --list                         # scenarios
.venv/bin/python -m atlas.ui_server.mock                                # interactive (default) on ws://127.0.0.1:8765/ws/events
.venv/bin/python -m atlas.ui_server.mock --scenario all --loop          # replay every scenario
.venv/bin/python -m atlas.ui_server.mock --scenario wake_timeout --speed 4
.venv/bin/python -m atlas.ui_server.mock --device kiosk                 # kiosk permissions (no approve/unlock)
.venv/bin/python -m atlas.ui_server.mock --validate                     # check all scenarios against events.v1
```

`wake_timeout` is the 120-second desktop-wake deadline ([ADR 0006](docs/adr/0006-wake-deadline.md)), not a wake word. Mock credentials: step-up PIN `0000`, portfolio passphrase `atlas-mock`. Every frame the mock sends is validated against `events.v1` and the state machine, so if the HUD and the mock disagree, the HUD is wrong or the contract needs a proposal. Scenarios live in `backend/atlas/ui_server/mock/scenarios/` (format in `scenario.py`). Adding scenarios is fine; they don't change the contract.

## Frontend (`frontend/hud`, `@atlas/hud`, Svelte + TypeScript + Vite)

The HUD is built. Node is `>=22` (`frontend/hud/package.json`); CI uses Node 22. There is no Node on the Pi: the Mac builds static files and the release ships them as `hud/` (contracts/services.md §6).

```sh
cd frontend/hud
npm ci --ignore-scripts
npm test                  # vitest
npm run lint              # eslint, plus gen-types --check
npm run check             # svelte-check
npm run build
```

CI runs those four, in that order. `npm run dev` proxies `/ws/events` to the mock at `127.0.0.1:8765` (`frontend/hud/vite.config.ts`). `npm run acceptance` needs Chrome (or `CHROME_BIN`) and is not in CI.

- Event types are generated, not hand-copied. `npm run gen:types` writes `src/lib/generated/events.ts` from `contracts/events.v1.schema.json`. `npm run lint` fails if the committed file is stale.
- All assets local, no CDN. The production build sets CSP `default-src 'self'` (`frontend/hud/vite.config.ts`). Fonts are OFL-1.1 and self-hosted (`@fontsource-variable` Space Grotesk and JetBrains Mono, `frontend/hud/src/styles/app.css`).

## Dependencies and lockfiles (threat T6)

- **Every dependency is hash-pinned.**
  - Python development lock: `backend/requirements-dev.lock`, produced by `backend/scripts/relock.sh` (`pip-tools --generate-hashes`, extras `dev`, `mock`, `audit`, `ui`, `research`). Install with `--require-hashes`. This lock is what CI installs. It is **never shipped**.
  - Voice, this Mac only: `backend/requirements-voice-mac.lock` from `backend/scripts/relock-voice.sh` (Python 3.13, extra `voice`). Install into `backend/.venv-voice`. `deploy.sh` never ships it (`mac_only_locks`): `atlas-release` would refuse its `# via` lines and abort the release. The Pi's lock is `requirements-voice.lock` (below), with the same pins.
  - Pi runtime locks that exist today: `requirements-audit.lock`, `requirements-core.lock`, `requirements-executor.lock`, `requirements-market.lock`, `requirements-search.lock`, `requirements-ui.lock`, `requirements-voice.lock`. `backend/scripts/relock-pi.sh` writes one (Linux aarch64, Python 3.13, binary wheels only). Cross-check in the ARM64 Debian VM. Install with `--require-hashes --only-binary=:all:`.
  - npm: `frontend/hud/package-lock.json` integrity hashes, `npm ci --ignore-scripts`.
  - Models: SHA-256 recorded in `backend/atlas/voice/models.py` (speech models are ONNX). GGUF/ONNX/safetensors only, never pickle (PLAN.md §6, T6).
- **Adding or upgrading a dependency is its own reviewed change.** Edit `backend/pyproject.toml`, regenerate the lock that contains that extra (`relock.sh`, `relock-pi.sh` or `relock-voice.sh`), and explain the new package (why, maintainer, licence, transitive deps) in the handoff. Prefer the standard library. Minimal dependencies is a security control here.
- `backend/pyproject.toml` runtime `dependencies` is empty on purpose. Optional extras: `audit`, `core`, `executor`, `market`, and `ui` (Pi locks above); `voice` (Mac lock + Pi `requirements-voice.lock`); `research` (trafilatura, in the dev lock only; no Pi lock yet — Pi research uses stdlib + host SearXNG); `mock` and `dev` (dev machines only, never installed on the Pi).
- `atlas-hostd` has an empty dependency list and no lockfile. PLAN §7.0 still says a lock for it would resolve for Windows `x86_64`. Don't add one unless a dependency is added.
- Development tooling stays pinned and separate from shipped dependencies. The Mac builds everything the Pi runs, so a bad dev dependency is a supply-chain risk.

## Layout

```text
.github/workflows/  checks.yml (backend on Python 3.13, HUD on Node 22)
contracts/          versioned interfaces (+ examples/, proposals/, CHANGELOG.md)
docs/               PLAN.md, adr/, runbooks/, known-issues.md, inventory/, threat-model/
backend/atlas/      core/ voice/ llm/ power/ integrations/ research/ egress/ audit/
                    memory/ ui_server/ policy/ executor/ journal/ backup/ net/
backend/scripts/    relock.sh, relock-pi.sh, relock-voice.sh
backend/tests/      unit + contract tests
hostd/              atlas_hostd: Windows service + per-user helper (stdlib only)
frontend/hud/       @atlas/hud
deploy/             systemd/, nftables/, wireguard/, provisioning/, kiosk/, vm/, searxng/
bench/              B5 and B10 harnesses; results in bench/results/ (the plan names B1–B12)
tests/              system-level: privacy/ redteam/ failure/ latency/ ui-perf/
```
