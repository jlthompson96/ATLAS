# ATLAS contracts

**Status: v1 Approved 2026-11-16 (Step C0, PLAN.md §7.0).** Every change now follows the process below.

These files are the interfaces that parallel agents build against. They are code: tests in `backend/tests/test_contracts.py` validate them and check them against each other.

| File | What it fixes | Plan section | Consumers |
|---|---|---|---|
| [`events.v1.schema.json`](events.v1.schema.json) | Backend → HUD event stream (JSON Schema 2020-12) | §4.5 | HUD (agent A), `atlas-ui`, mock server |
| [`hostd.v1.yaml`](hostd.v1.yaml) | Pi ↔ `atlas-hostd` HTTP API (OpenAPI 3.1) | §5.4 | `atlas-hostd` (agent B), `atlas.power` |
| [`audit-record.v1.schema.json`](audit-record.v1.schema.json) | One audit log record, hash-chain rule | §2.12 | `atlas-audit` (agent C), every Pi service |
| [`services.md`](services.md) | Service names, Unix users, ports, sockets, egress allowlists, credentials | §5.2 | nftables, systemd units, egress proxy (agent C) |
| [`../backend/atlas/llm/interface.py`](../backend/atlas/llm/interface.py) | `LLMBackend` | §5.8 | orchestrator, LLM backends |
| [`../backend/atlas/power/interface.py`](../backend/atlas/power/interface.py) | `PowerController` | §5.8 | orchestrator, power controller |
| [`examples/audit-chain.v1.jsonl`](examples/audit-chain.v1.jsonl) | Golden 8-record hash chain | §2.12 | `atlas-audit` tests |

## Versioning

Each contract carries a revision `MAJOR.MINOR.PATCH` (`x-atlas-schema-revision`, `info.version`, `CONTRACT_REVISION`, or the header of `services.md`). The `v` field on the wire, and the `v1` in file names, is the MAJOR version.

| Change | Bump | Examples |
|---|---|---|
| Wording, descriptions, new entries in the code catalogue below | PATCH | Clarify a field; add alert code `FOO_BAR` |
| Additive and backwards-compatible | MINOR | New optional field, new event type, new enum value that old consumers can ignore, new `action.kind` payload shape |
| Anything that can break a consumer | MAJOR (new `*.v2.*` file, kept alongside v1 during migration) | Remove or rename a field, make an optional field required, change a type or unit, remove an enum value |

**Consumers must tolerate MINOR changes:**

- ignore unknown fields;
- log and drop unknown event types;
- treat an unknown enum value as "unknown" or "other";
- show `message` for an unknown `code`.

Producers validate strictly against the schema, which is closed (`additionalProperties: false`), so producer drift fails tests immediately.

## Change process (after approval)

1. **Agents never edit a contract directly.** An agent that needs a change writes a proposal in `contracts/proposals/YYYY-MM-DD-<topic>.md`: what, why, the bump level, and who is affected.
2. The owner reviews it. If approved, the contract owner applies it, bumps the revision, and adds a line to `contracts/CHANGELOG.md`.
3. Every agent building against that contract is told about the change before its next merge.

## Rules the schemas can't fully express

**Event stream (`events.v1`)**

- **State machine.** Legal orb-state transitions are in `$defs.State.x-atlas-state-transitions`; `StreamChecker` in `backend/atlas/ui_server/protocol.py` enforces them. `idle` and `llm_unreachable` are the two resting states: while the core is offline, the server returns to `llm_unreachable`, not `idle`. A `sync.snapshot` resets the machine.
- **Wake stages** never go backwards within one `waking_host` episode, and `elapsed_ms ≤ deadline_ms`.
- **TTS envelope lead.** `audio.level` batches with `stream: "tts"` are sent ≥ 100 ms before `t_play` (§4.4).
- **Privacy mode is enforced on the server, per device.** While it is on, the device receives redacted panels, actions and tasks, and no `transcript.*` or `assistant.delta` frames. Every privacy change is followed by a fresh `sync.snapshot`. The HUD's blur is a second layer, not the protection.
- **Inactivity.** The server turns privacy on (`reason: inactivity`) after a device's inactivity window. Every client frame except `clock.ping` and `sync.request` resets it. The HUD sends `activity.ping` (empty payload, no reply) only on real pointer, touch or key input, at most once every 30 s; the server never rejects a faster one, it just resets the timer.
- **Approvals are bound to what the user saw.** `action.pending.payload_canonical` is the exact JCS payload; `payload_sha256` is its SHA-256. The HUD recomputes the hash, refuses to offer Approve on a mismatch, and sends its own hash in `action.decide`. Approval also needs a step-up token (`stepup.verify` → `stepup.granted`, valid 60 s). Voice can never approve.
- **Untrusted text.** Fields typed `UntrustedText` (`x-atlas-untrusted`) come from third parties. Render them as plain text only: never as HTML or Markdown, and never as a link or image source.
- **Sensitive fields** (`x-atlas-sensitive`: `passphrase`, `pin`, `step_up_token`, `token`, `text`, `pairing_code`, `device_name`, among others) are never logged. Use `redact_for_log()`, which redacts a sensitive field's name wherever it appears in a frame.
- **Every free-text string a client sends is sensitive.** Free text means a `string` with no `pattern`, `enum` or `const`, such as what the user typed (`text.input`). A contract test checks every `ClientMessage` payload (since events.v1 1.2.0).
- **Voice (tap-to-talk, ADR 0003; since events.v1 1.3.0).**
  - Audio is content: `ptt.audio.pcm` and `tts.audio.pcm` are never logged and never written to disk. Only the transcript is kept, under the 7-day transcript rule.
  - `ptt.audio` is 16 kHz mono s16le, sent only between an accepted `ptt.start` and its `ptt.stop`, `chunk` counting 0, 1, 2, … An accepted chunk gets no reply; a refused one gets one `request.result` and ends the recording.
  - One recording at a time across all devices. `ptt.start` while another device records or while ATLAS is thinking: `BUSY`. While ATLAS is speaking it is allowed and interrupts the speech (barge-in). A device with `can_talk: false`: `FORBIDDEN_DEVICE`.
  - atlas-ui limits a recording to 30 s of audio, arriving no faster than 1.5 × real time plus 1 s of slack; over either: `RATE_LIMITED`, recording dropped.
  - `tts.audio` goes only to the device that spoke, never while it is in privacy mode. `audio.level` (`stream: "tts"`) carries the same `t_play` clock to every device.
- **Reply units (since events.v1 1.17.0, proposal 2026-12-11-reply-units).** `text.input` and `ptt.start` may carry `units` (`metric` or `imperial`) from the HUD's temperature setting: Fahrenheit sends `imperial`, Celsius sends `metric`, and `auto` sends whichever the browser's region implies. atlas-ui passes it to atlas-core with that request only (`core.sock` `text.input`, and `voice.input` for the recording it started). Tools that return measurements give them in that unit, so the model never converts. Absent means metric. Panel data stays Celsius and km/h; the HUD still converts panels itself. Allowed on every device, the kiosk included, and in privacy mode. The value is an enum, not content.
- **Portfolio unlock.** `portfolio.unlock` goes from atlas-ui to atlas-market (`market.sock`) only, never through atlas-core. `can_unlock_portfolio` is true only for a `remote` device (`role == "remote"` in `backend/atlas/ui_server/devices.py`). A kiosk is `FORBIDDEN_DEVICE`. There is no settings exception (errata, events.v1 1.14.1). The same flag gates import and alert-rule changes.
- **Portfolio import from the HUD (since events.v1 1.4.0, PLAN §2.16).**
  - `portfolio.import.csv` is the raw export: sensitive, never logged, never written to disk, and it goes from atlas-ui to atlas-market (`market.sock`) only, never through atlas-core.
  - Allowed from a device with `can_unlock_portfolio`, not in privacy mode (`PRIVACY_MODE`), while the portfolio is unlocked (`PORTFOLIO_LOCKED`); at most 10 in 10 minutes (`RATE_LIMITED`). An unusable file: `IMPORT_INVALID`, whose `message` names columns, never values.
  - `portfolio.preview` goes only to the device that sent the CSV, never while it is in privacy mode, and is not part of `sync.snapshot`. One pending import at a time; a new one replaces it; it expires after 10 minutes.
  - `portfolio.import.decide` `save` needs a step-up token (`STEP_UP_REQUIRED`); `discard` doesn't. An unknown or expired `import_id`: `UNKNOWN_IMPORT`.
  - Since 1.7.0 `portfolio.preview` also carries `changes_total` and `skipped_total`, the counts before the lists were cut to 300 and 50, so nothing is dropped without saying so.
- **Portfolio alert rules from the HUD (since events.v1 1.7.0).** `portfolio.alert_rule` goes from atlas-ui to atlas-market (`market.sock`) only, never through atlas-core. Same device rules as an import (`FORBIDDEN_DEVICE`, `PRIVACY_MODE`, `PORTFOLIO_LOCKED`), no step-up, at most 30 in 10 minutes (`RATE_LIMITED`). Out of range, too many rules, or a symbol the request set refuses: `RULE_INVALID`, whose `message` names the field, never a value. No such rule: `UNKNOWN_RULE`. A change applies at once and the Portfolio panel republishes.
- **Manual market refresh (since events.v1 1.9.0).** `markets.refresh` (empty payload) goes from atlas-ui to atlas-market (`market.sock`) only, never through atlas-core. It requires the market capability: a remote device (`FORBIDDEN_DEVICE` for the kiosk, which is view-only). Refused while privacy mode is on (`PRIVACY_MODE`). No step-up token. atlas-market runs one quote round if the day's credit budget covers the request set and the provider's per-minute gap has elapsed; otherwise `RATE_LIMITED` (budget or throttle) or `BUSY` (a round already running) or `NOT_AVAILABLE` (no poller / fetch failed). On success the Markets and Portfolio panels update via the usual `panel.update`. A `market.sock` read that ends while that round is still running is not `NOT_AVAILABLE` (owner, 2026-12-02; services.md 1.8.1). The HUD waits 130 seconds for the answer, longer than that 120 s read.
- **Devices from the HUD (since events.v1 1.10.0, proposal 2026-12-04-hud-pair-and-devices).** `pairing.create`, `pairing.cancel`, `device.list` and `device.revoke` are handled by atlas-ui itself (its own `pairing.json` and `devices.json`), never by atlas-core.
  - Only a device with `can_approve` (`FORBIDDEN_DEVICE`; the kiosk is view-only, AP-4). `pairing.create` and `device.revoke` need a step-up token (`STEP_UP_REQUIRED`), spent once, here and in atlas-core (`stepup.consume`).
  - `pairing.create` and `device.list` are refused in privacy mode (`PRIVACY_MODE`). `pairing.cancel` and `device.revoke` are allowed: they only take access away. When privacy mode turns on while a code is shown, the HUD hides it and sends `pairing.cancel`.
  - At most 3 `pairing.create` in 10 minutes per device, and 8 unused codes in all (`RATE_LIMITED`); 32 paired devices, counting codes still waiting: `DEVICE_LIMIT`.
  - A code from the HUD is the same as one from the CLI: single use, 10 minutes, redeemed at `/pair` with the existing lockouts. atlas-ui stores its hash, id, role, device name and the creating device's id, never the code.
  - `pairing.code`, `pairing.redeemed` and `devices.listed` go to the asking device only (`pairing.redeemed`: every connection of the device that made the code), never in `sync.snapshot`, and are withheld in privacy mode.
  - `pairing_code` and `device_name` are sensitive: never logged. `device_name` is rendered as plain text only.
  - `pairing.cancel` for a code that was used, expired, cancelled or made by another device: `EXPIRED`, the same answer for all four.
  - A device can't revoke itself (`FORBIDDEN_DEVICE`). A device that isn't paired: `UNKNOWN_DEVICE`. A revoked device's connections close at once (until they do, every frame from it is refused with `FORBIDDEN_DEVICE`), and any code it made stops working (from the HUD and from the CLI).
- **Health vendor reconnect from the HUD (since events.v1 1.13.0, proposal 2026-12-08-hevy-and-health-reauth).** `health.reauth` goes from atlas-ui to atlas-health (`health.sock`) only, never through atlas-core. Same device and step-up rules as Google (`can_approve`, `finish` needs PIN, ≤ 5 starts / 10 min). Payload includes `vendor` (`withings` | `oura`). `health.reauth.state` goes to the starting device only, never in `sync.snapshot`. Open `consent_url` only if it matches the schema pattern for that vendor. Hevy uses a personal API key stored as a systemd-cred, not this flow.
- **Google sign-in from the HUD (since events.v1 1.8.0, PLAN §2.10).** `google.reauth` goes from atlas-ui to atlas-google (`google.sock`) only, never through atlas-core. Only a device with `can_approve` (`FORBIDDEN_DEVICE`); `finish` needs a step-up token (`STEP_UP_REQUIRED`); at most 5 `start` in 10 minutes per device (`RATE_LIMITED`). `start` opens a 10-minute flow (replacing any open one) and the device gets `google.reauth.state {state: "consent"}`; the HUD opens `consent_url` only if it matches the schema's pattern. After consent the browser lands on `http://127.0.0.1:<port>/…`; on the Mac dev server atlas-google listens there and finishes on its own; elsewhere the user pastes that address into `finish`. The address is sensitive (it carries a one-time code bound to atlas-google's PKCE verifier) and is never logged. Codes: `REAUTH_INVALID` (not this flow's redirect, or Google returned an error), `UNKNOWN_FLOW`, `EXPIRED`, `GOOGLE_REFUSED` (exchange failed or scopes not exactly `gmail.readonly` + `calendar.readonly`; the grant is revoked), `ACCOUNT_CHANGED` (a different Google account than the current grant's; revoked, nothing changes). `google.reauth.state` goes to the starting device only, never in `sync.snapshot`.
- **Portfolio holdings and history (since events.v1 1.5.0 and 1.6.0).** `PortfolioData.holdings` (every position, with quantities) and `PortfolioData.history` (value at each close), and since 1.7.0 `PortfolioData.alert_rules`, are never sent to a `kiosk` device: atlas-ui removes it from that device's snapshot and `panel.update` frames, in privacy mode or not. Privacy mode drops it for every device (redacted shape).
  - Voice can never approve (unchanged).
- **Memory export (since events.v1 1.14.0, proposal 2026-12-10-memory-export).** `memory.export` (`format: "markdown"`, step-up token) goes from atlas-ui to atlas-core (`core.sock`). Only a remote device (`FORBIDDEN_DEVICE` on the kiosk). Refused in privacy mode (`PRIVACY_MODE`). The step-up token is spent once (`STEP_UP_REQUIRED`). On ok, `memory.exported` goes to the asking device only, never in `sync.snapshot`, and is withheld in privacy mode. The file lists non-expired rows in three sections (pinned, learned, untrusted), and since 1.16.0 a fourth, Notes (episode notes), only when there are any. Untrusted text is fenced so it stays data. `markdown` is sensitive: never logged. Nothing is written to a new file on the Pi. The Memory tab (list, edit, pin, forget, wipe) is not this message.
- **Memory tab (since events.v1 1.15.0, proposal 2026-12-10-memory-tab).** `memory.list`, `memory.forget`, `memory.pin`, `memory.edit`, `memory.settings` and `memory.wipe` go from atlas-ui to atlas-core (`core.sock`). Every one: remote device only (`FORBIDDEN_DEVICE` on the kiosk). `memory.list`, `memory.pin` and `memory.edit` are refused in privacy mode (`PRIVACY_MODE`); `memory.forget`, `memory.settings` and `memory.wipe` are allowed, because they only delete or show no rows. `memory.list` at most 30 a minute per device (`RATE_LIMITED`). `memory.wipe` needs a step-up token spent once (`STEP_UP_REQUIRED`). Ids are `memory:row/<n>`; a row that does not exist or has expired is `UNKNOWN_MEMORY`. Untrusted (tainted) rows can be forgotten, never pinned or edited (`INVALID_MESSAGE`). Pin and unpin change the expiry with the flag. `memory.listed` goes to the asking device only, never in `sync.snapshot`, and is withheld in privacy mode. Row and edit text are sensitive: never logged, rendered as plain text. Backups keep deleted rows for the restic window (PLAN §2.7).
  - **System health (since events.v1 1.24.0, proposal 2026-12-30-system-health).** `health.get` returns a snapshot of Pi counters, desktop power, tunnel, LM Studio (latency from real turns only), jobs, Discord status, and recent incidents. The kiosk may call it and receives a reduced snapshot. Remote devices see store sizes and can change `alerts_enabled` with `health.settings` and a step-up token. Both are allowed in privacy mode: the snapshot has no conversation content. Checks never wake the desktop. `health.listed` goes to the asking device only, never in `sync.snapshot`. Alerts DM the allowlisted owner on break and recover; they never perform actions. Default on only when Discord is configured.
  - **Discord owner channel (since events.v1 1.23.0, proposal 2026-12-29-discord-channel).** DMs only, from the allowlisted owner user ID. Guild messages are ignored. Inbound text is untrusted. A Discord message can ask questions and use read-only planner tools. It cannot approve, satisfy PIN step-up, install jobs, or approve memories or skills. `discord_reply_mode` `approve` (default) holds each reply for HUD Approve + PIN; `auto_safe` replies to the owner DM only when the reply has no sensitive data. Privacy mode sends a fixed notice only.
  - **Curation and timeline (since events.v1 1.22.0, proposal 2026-12-29-curation-timeline).** The skill curator is code: unused active skills become `stale` after `skill_stale_days` (default 30) and `archived` after `skill_archive_days` (default 60). Archive never deletes. Archived skills drop out of matching and the FTS index. `skill.restore` needs no PIN. Duplicate pairs are suggestions only. `learning.timeline` lists memory and skill events. The kiosk is `FORBIDDEN_DEVICE`. In privacy mode the timeline keeps ids, kinds, actions and times, and omits text. atlas-core runs the curator once a UTC day and does not wake the desktop.
  - **Jobs (since events.v1 1.21.0, proposal 2026-12-29-jobs).** A job is a reminder or briefing Joey asked for in his own words. Code parses the request; the model is a fallback. The job is stored as pending and runs only after HUD approval with a PIN. No planner tool installs a job. `job.list` is remote-only and refused in privacy mode. `job.approve` and `job.edit` need a step-up token and are refused in privacy mode. `job.pause`, `job.reject` and `job.delete` are allowed in privacy mode; delete needs a step-up token. The kiosk is `FORBIDDEN_DEVICE`. `job.listed` and `job.notice` go to the asking device / all devices respectively; `job.listed` is never in `sync.snapshot`; both are withheld in privacy mode. Unknown id: `UNKNOWN_JOB`. Job text is sensitive. Reminders do not wake the desktop. Briefings follow overnight wake retries. Research schedules and the weekday portfolio digest are unchanged. `atlas-hostd` stores no jobs.
  - **Learning review (since events.v1 1.20.0, proposal 2026-12-29-learning-review).** Learned memory changes wait in a pending queue. Grammar extraction defaults to `auto_extract_mode: review`. A quiet-stretch review proposes facts from the owner's own history lines only if the model is already up, and never applies them. `memory.review.list` is remote-only and refused in privacy mode. `memory.review.approve` needs a step-up token and is refused in privacy mode; optional `text` is edit-then-approve. `memory.review.reject` is allowed in privacy mode and needs no PIN. The kiosk is `FORBIDDEN_DEVICE`. `memory.review.listed` goes to the asking device only, never in `sync.snapshot`, and is withheld in privacy mode. Unknown id: `UNKNOWN_PENDING`. Pending text is sensitive. Nothing pending is injected into a planner turn. Skill drafts stay on the Phase 2 Skills tab.
  - **Skills (since events.v1 1.19.0, proposal 2026-12-29-skills).** A skill is a named procedure of allowlisted planner tools. The model drafts; nothing is matched until the owner approves it in the HUD. `skill.list` is remote-only and refused in privacy mode. `skill.approve` and `skill.edit` need a step-up token and are refused in privacy mode. `skill.reject`, `skill.disable` and `skill.delete` are allowed in privacy mode; delete needs a step-up token. The kiosk is `FORBIDDEN_DEVICE`. `skill.listed` goes to the asking device only, never in `sync.snapshot`, and is withheld in privacy mode. Unknown id: `UNKNOWN_SKILL`. Skill text is sensitive. Matching is deterministic in atlas-core; the planner receives only the matched active skill's steps. `atlas-hostd` stores no skills.
  - **Conversation history (since events.v1 1.18.0, proposal 2026-12-29-history).** atlas-core stores the owner's lines and ATLAS's HUD replies in `history.sqlite3`, 90 days by default (`history_retention_days`). Turns made in privacy mode are not stored. Research summaries, mail, Discord, calendar and reader text are not stored as their own records. `history.search` lists or searches turns for a remote device, not in privacy mode, at most 30 a minute. `history.forget` deletes one turn and is allowed in privacy mode. `history.wipe` needs a step-up token. The kiosk is `FORBIDDEN_DEVICE`. `history.found` goes to the asking device only, never in `sync.snapshot`, and is withheld in privacy mode. Turn text and the query are sensitive. The planner tool `search_history` is read-only; a tainted reply comes back as `$HIST`, never as quoted text. History markdown export is not part of `memory.export`.
  - **Episode notes (since events.v1 1.16.0, proposal 2026-12-10-memory-episodes).** Off unless `episodes` is on. atlas-core writes at most one note per quiet stretch (two hours with no turn, or a new America/New_York day), from the owner's own typed or spoken lines only (never a reply, tool output, mail, calendar, Discord, research or the reader; nothing from a privacy-mode turn). It writes only when the last `host.status` says the model is ready, and never wakes the desktop. A note is `category: "episode"`, at most 500 characters, trusted, never pinned, and expires after `episode_retention_days`. It is never injected into a planner turn, never returned by `search_memory`, and the voice list names its date only. `memory.pin` and `memory.edit` on a note are `INVALID_MESSAGE`; forget and wipe remove it.
- **Research trail (since events.v1 1.12.0, proposal 2026-12-07-research-trail).** `task.trail.get` goes from atlas-ui to atlas-core (`core.sock`), which keeps each research task's trail.
  - Only from a remote device (`FORBIDDEN_DEVICE` on the kiosk: the trail names the pages a question led to, which is more than the Research panel shows). Refused in privacy mode (`PRIVACY_MODE`). At most 60 a minute per device (`RATE_LIMITED`). A task atlas-core has no trail for (never seen, or older than 30 days): `UNKNOWN_TASK`.
  - `task.trail` goes to the asking device only, never in `sync.snapshot`, and is withheld in privacy mode.
  - A `TrailEntry` holds the query, public page addresses without their query string or fragment, counts, codes and timings. Never page text, quotes or model output, and nothing in it reaches the planner. `query` and `url` are sensitive: never logged. The HUD shows addresses as plain text, not links.
  - atlas-core accepts `research.trail` entries only from atlas-research and only for a task it has seen in `research.progress`, and keeps them 30 days (one file per UTC day), at most 200 per task.
- **Money** is a decimal string, never a JSON number.
- **Decoy tickers** (D22) never appear in `panel.update`.

**Audit (`audit-record.v1`)**

- `hash = SHA-256(JCS(record minus "hash"))`; `prev_hash` links to the previous record; genesis uses 64 zeros. No floats anywhere in a record. A reference implementation (`record_hash`, `verify_chain`) is in `backend/tests/test_contracts.py`.
- `actor` comes from the socket peer credentials, never from the submitted body.
- A `write_ahead` record is fsynced before the executor acts. A `write_ahead` with no `write_result` after a crash means "outcome unknown": surface it, never retry automatically.

**hostd (`hostd.v1`)**

- Access control is network-based: bind `10.77.0.2` only, firewall to `10.77.0.1`, and reject other source addresses in code. There is no HTTP credential (see the spec's description).

## Code catalogue

`code` fields match `^[A-Z][A-Z0-9_]{1,47}$`. Known codes (adding one is a PATCH):

| Where | Codes |
|---|---|
| `state.changed` (`error`) | `WAKE_FAILED`, `LLM_AUTH_FAILED`, `LLM_ERROR`, `STT_FAILED`, `TTS_FAILED`, `TIMEOUT` |
| `state.changed` (`llm_unreachable`) | `CORE_UNREACHABLE`, `LINK_DOWN`, `SIGNED_OUT`, `WAKE_FAILED` (closed enum in the schema) |
| `alert` | `WAKE_FAILED`, `CORE_UNREACHABLE`, `CORE_RECOVERED`, `LLM_AUTH_FAILED`, `HOST_DEGRADED`, `HOST_BUSY`, `VOICE_UNAVAILABLE`, `PI_THERMAL`, `WRITE_BUDGET_EXCEEDED`, `GOOGLE_REAUTH_DUE`, `HEALTH_REAUTH_DUE`, `MARKET_STALE`, `EGRESS_DOWN`, `AUDIT_CHAIN_BROKEN`, `PORTFOLIO_LOCKED`, `TASK_KILLED`, `KILLSWITCH`, `UNEXPECTED_WAKE`, `RESEARCH_NOT_RUN`, `JOB_DUE`, `JOB_FAILED` |
| `request.result` | `INVALID_JSON`, `INVALID_MESSAGE`, `SEQ_NOT_INCREASING`, `BAD_PIN`, `BAD_PASSPHRASE`, `RATE_LIMITED`, `STEP_UP_REQUIRED`, `FORBIDDEN_DEVICE`, `UNKNOWN_ACTION`, `UNKNOWN_TASK`, `HASH_MISMATCH`, `EXPIRED`, `BUSY`, `NOT_LISTENING`, `VOICE_UNAVAILABLE`, `STT_FAILED`, `NOT_HEARD`, `NOT_AVAILABLE`, `PORTFOLIO_LOCKED`, `PRIVACY_MODE`, `IMPORT_INVALID`, `UNKNOWN_IMPORT`, `RULE_INVALID`, `UNKNOWN_RULE`, `REAUTH_INVALID`, `UNKNOWN_FLOW`, `GOOGLE_REFUSED`, `ACCOUNT_CHANGED`, `UNKNOWN_DEVICE`, `DEVICE_LIMIT`, `UNKNOWN_MEMORY`, `UNKNOWN_HISTORY`, `UNKNOWN_SKILL`, `UNKNOWN_PENDING`, `UNKNOWN_JOB`; mock only: `MOCK_SCENARIO_PLAYING` |
| `action.resolved` | `EXECUTOR_REJECTED`, `SEND_FAILED`, `GRANT_EXPIRED` |
| hostd `Error` | `FORBIDDEN_SOURCE`, `INVALID_BODY`, `BODY_TOO_LARGE`, `INVALID_LEASE_ID`, `LEASE_LIMIT`, `NVML_UNAVAILABLE`, `NOT_FOUND`, `METHOD_NOT_ALLOWED`, `INTERNAL_ERROR` |

## Checking the contracts

```sh
cd backend
.venv/bin/pytest tests/test_contracts.py               # schemas, examples, cross-contract consistency
.venv/bin/python -m atlas.ui_server.mock --validate    # every mock scenario against events.v1
```
