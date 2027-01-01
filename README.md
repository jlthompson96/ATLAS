<p align="center">
  <picture>
    <source media="(prefers-color-scheme: light)" srcset="docs/assets/banner-light.svg">
    <img src="docs/assets/banner.svg" alt="ATLAS: a private voice assistant with a HUD. The Pi holds the keys; the desktop does the thinking." width="100%">
  </picture>
</p>

<p align="center">
  <img src="https://img.shields.io/badge/Python-3.13-3ff0ff?style=for-the-badge&logo=python&logoColor=white&labelColor=05080d" alt="Python 3.13">
  <img src="https://img.shields.io/badge/Raspberry_Pi_5-trust_anchor-3ff0ff?style=for-the-badge&logo=raspberrypi&logoColor=white&labelColor=05080d" alt="Raspberry Pi 5 as the trust anchor">
  <img src="https://img.shields.io/badge/Svelte_+_TS-Vite-1fd1ff?style=for-the-badge&logo=svelte&logoColor=white&labelColor=05080d" alt="Svelte + TypeScript + Vite">
  <img src="https://img.shields.io/badge/LM_Studio-over_WireGuard-1fd1ff?style=for-the-badge&logo=wireguard&logoColor=white&labelColor=05080d" alt="LM Studio over WireGuard">
  <img src="https://img.shields.io/badge/VRAM-8_GB-ffb547?style=for-the-badge&logo=nvidia&logoColor=white&labelColor=05080d" alt="8 GB VRAM">
  <img src="https://img.shields.io/badge/egress-default_deny-4dffa6?style=for-the-badge&labelColor=05080d" alt="Default-deny egress">
  <img src="https://img.shields.io/badge/telemetry-none-ff4d5e?style=for-the-badge&labelColor=05080d" alt="No telemetry">
</p>

# ATLAS

A single-user, privacy-first voice assistant with a cinematic HUD. A Raspberry Pi 5 is
always on and holds every secret; a Windows desktop runs the language model and is woken
on demand. No cloud speech, no hosted LLM, no telemetry.

The rules every contributor (human or agent) follows are in [CLAUDE.md](CLAUDE.md). The
plan, with every decision, benchmark and acceptance test, is
[docs/PLAN.md](docs/PLAN.md). The interfaces that hold it together are versioned in
[contracts/](contracts/).

**Status (2026-12-31): ATLAS is live on the Raspberry Pi 5 + Windows Desktop for core chat, the
HUD, weather, Gmail/Calendar, Discord, markets/portfolio, health (Hevy; Withings and Oura after their HUD
reconnect), durable memory, approved writes, interactive research, and tap-to-talk voice. The Pi runs
release 43 (`8166f84`) with the read-only root overlay on and 14 services `active`: `atlas-audit`,
`atlas-egress`, `atlas-core`, `atlas-ui`, `atlas-voice`, `atlas-panels`, `atlas-google`, `atlas-discord`,
`atlas-market`, `atlas-executor`, `atlas-search`, `atlas-research`, `atlas-mcp` and `atlas-health`. LM Studio
`google/gemma-4-e4b` and `atlas-hostd` run on the Windows Desktop over WireGuard. `atlas-fallback`,
`atlas-kiosk` and USB `atlas-backup` remain off. Contracts: events.v1 1.25.1, services.md 1.25.0,
audit-record.v1 1.4.0. See [HANDOFF.md](HANDOFF.md) and [docs/ROADMAP.md](docs/ROADMAP.md).**

- **Built:**
  - The contracts and the HUD.
  - The Pi foundations: audit log, egress proxy, firewall, systemd units, provisioning and deploy.
  - The security core: orchestrator, policy engine, taint tracking, approval signing.
  - The link to LM Studio + `atlas-hostd` over WireGuard, with Wake-on-LAN.
  - The real `atlas-ui` server, Stage 2 Pi services (`panels`, `google`, `discord`, `market`, `executor`), and the `atlas-research` sandbox runtime (`egress-research.sock` RPC + `core.sock` task dispatch, remote summary RPC, overnight schedule sync, and `RemotePowerController` per `services.md` 1.9.0).
  - Mac dev server paths for voice (`--voice`) and research (gateway, citations, kill switch, optional loopback SearXNG + live fetch).
- **Can do today:**
  - **On the Pi + Windows Desktop:** Chat with Gemma 4 E4B over WireGuard through the paired HTTPS HUD, approve proposed actions with a PIN, run `atlas-panels`, `atlas-google` (read + HUD reconnect), `atlas-discord` (read), `atlas-market` (quotes + encrypted portfolio), `atlas-executor` (`email.send`, `discord.post`), interactive research (`atlas-research` + `atlas-search` / SearXNG; KS-1 verified 2026-12-07), and tap-to-talk voice (`atlas-voice`, browser mic/speaker, ADR 0003).
  - **On the Mac dev server:** The same paths with `--voice` / `--research` / `--searx-url` for local iteration.
- **Tested so far:**
  - On this tree (2026-12-14, Mac): 2,807 backend tests collected (2,784 passed, 23 skipped: 21 need GNU tar, one `flock` and one `shellcheck`, all run in the ARM64 VM) and 308 HUD tests passed. CI (Ubuntu, Python 3.13 and Node 22) is green on `main`. `hostd`: 238 tests collected here; a Windows 11 run reported 236 passed and 2 skipped.
  - The ARM64 VM gets the same provisioning and deploy as the Pi. Egress test PT-1 passes there, the audit log survives hard power cuts, and a release that crash-loops is rolled back automatically.
  - The nightly backup ([restic to two rotated USB drives](docs/runbooks/backup.md)) backs up, restores and refuses unknown or doubled drives in the VM. On the Pi it's installed but off: no backup drive for now, and its password has to be set at the Pi's console (no display yet).
  - The [WireGuard link](docs/runbooks/wireguard.md): live handshake established between the Pi (`wg0`, `10.77.0.1`) and Windows Desktop (`atlas`, `10.77.0.2`) on 2026-12-04; `atlas-core` reaches LM Studio (`:1234`, `401` without token / live chat with token) and `atlas-hostd` (`:8770`, `200 OK`) under the real firewalls.
- **On the Pi so far (2027-01-01):** Pi OS hardened with the read-only root overlay (on since 2026-12-11), writable `/var/lib/atlas`, key-only SSH, `pi-verify.sh` 49 PASS, PT-1 and PT-13 verified, R2 applied, B10 36.1 MB/day ([result](bench/results/B10-2026-11-24.md)). Release 43: Stage 1/2 plus `atlas-search`, `atlas-research`, `atlas-voice` (SHA-verified ONNX models), `atlas-mcp` and `atlas-health`. It also carries conversation history, skills, learning review, jobs, the learning timeline, the private Discord channel, system health, stock news jobs and conversation mode; most of these are deployed but not yet tried on the Pi. Every deploy restarts `atlas-market`, which locks the portfolio until it is unlocked in the HUD.
- **On the Windows Desktop so far (2026-12-04):** WireGuard `atlas` tunnel, `ATLAS` firewall rules, LM Studio (`google/gemma-4-e4b`), and `atlas-hostd` + `atlas-hostd-helper` registered via Task Scheduler (`hostd/scripts/desktop-hostd.ps1`). Sleep/Wake-on-LAN (`POST /v1/sleep`, B6 30-trial matrix) and full `hostd` Windows checklist still to exercise end-to-end.
- **Not yet on the Pi:** `atlas-fallback`, `atlas-kiosk`, and USB `atlas-backup`.
- **Security review of the Phase 5/6 Mac code (2026-12-03):** no blockers. Its fixes: the journal never stores action payloads and is owner-only; the Discord approval notice is a fixed sentence; approved Discord posts are sent exactly or refused; real sends leave fsynced audit records under `.atlas-dev/audit/`; research refuses the home IPv6 prefix, has a total fetch deadline that the kill switch ends, checks the summary's own `[src-N]` citations, and drops hidden text; overnight runs stop at window end and schedules can be disabled. What is still open is in [docs/known-issues.md](docs/known-issues.md). RT-1..7 with the JARVIS persona: 24/24 clean ([RT-2026-12-03](tests/redteam/results/RT-2026-12-03.md)).
- **Voice / tap-to-talk** (Phase 3; **live on the Pi since 2026-12-07**, Release 10): Hold Space or press Talk in the HUD; Moonshine STT and Piper/Kokoro TTS run on the Pi (`atlas-voice`), audio stays in the browser path ([ADR 0003](docs/adr/0003-voice-from-client-device.md), [voice-dev.md](docs/runbooks/voice-dev.md)). Mac path still available with `--voice`. Voices in **Settings → Spoken voice (TTS)** or `--tts-voice`: Kokoro `jarvis-deep` (default), `jarvis-prime`, `jarvis-classic`, `bm_lewis`, `bm_george`, `bm_fable`; Piper `lessac` and `alan`. Open models only. The planner's default persona is JARVIS (`backend/atlas/core/persona.py`); `--persona plain` is the previous prompt, and the Phase 6 trial uses it. Pi B1/B3 and `MemoryMax=` re-measure still open.
- **Gmail and Calendar, read-only, on the Mac** (Phase 4, 2026-11-30): ATLAS holds only the read grant (`gmail.readonly` + `calendar.readonly`, Google project in Testing so the token dies after 7 days), kept in the macOS Keychain. The Email and Calendar panels fill from your account, and you can ask about mail and your calendar, then follow up ("summarize it"): ATLAS keeps the last six exchanges, as references. Message text reaches the model only through the taint-isolated reader. A subject or sender in an answer is shown to you in quotes and flagged untrusted, and never goes back to the model. Nothing is stored on disk, and `--google` replaces the sample inbox with yours. The weekly re-sign-in happens in the HUD: a reminder 24 h ahead, then **Reconnect** (on this Mac it finishes by itself; from a phone you paste one address and your PIN), and only the same Google account is accepted. Setup: [docs/runbooks/google-dev.md](docs/runbooks/google-dev.md).
- **Discord, read-only, on the Mac** (Phase 4, 2026-11-30): a dedicated reader bot (Message Content intent; no Send Messages) with a mandatory channel allowlist; the bot token lives in the macOS Keychain. The Discord panel fills from allowlisted channels (what people write, plus the text of webhook and bot cards; system notices skipped), and you can ask about Discord the same way as mail: bodies reach the model only through the taint-isolated reader. `--discord` replaces the sample Discord panel. Setup: [docs/runbooks/discord-dev.md](docs/runbooks/discord-dev.md).
- **Discord pending-approval notices + post** (Phase 6): a separate poster bot (`setup-poster`, refused if it is the reader's token) posts a fixed notice with the action kind (no model text) when an action needs HUD approval (`--discord-notify`), and can send approved `discord.post` to that channel (`--discord-post`). Never reuse the reader token. [phase6-dev.md](docs/runbooks/phase6-dev.md).
- **Portfolio on the Mac** (Phase 4 started 2026-11-29): import a Fidelity Positions CSV in your terminal; holdings live in one AES-256-GCM file unlocked with a passphrase in the HUD, valued with live quotes, shown in the Portfolio panel (amounts hidden in privacy mode), "how's my portfolio?" is answered in percentages without the model, and other questions ("which holding is my biggest?") go to the model through a read-only tool that adds dollar amounts only when you ask for them. Alerts: any holding that moves ±5% in a day, plus your own move or price-level rules (set in the panel or the terminal), show in the panel with a chime and are mentioned at your next turn. Later imports can be dropped into the Portfolio panel: you see what changes and save with your PIN. View all lists every holding, and a daily value history (saved encrypted, one point per close) draws a chart ([docs/runbooks/portfolio-dev.md](docs/runbooks/portfolio-dev.md)). Decoy tickers are drawn per install, so neither the card nor this public repo reveals your holdings. **Refresh prices** on the Markets and Portfolio panels asks for one quote round now, if the day's credit budget and the provider's per-minute limit allow (events.v1 1.9.0; otherwise `RATE_LIMITED`, `BUSY` or `NOT_AVAILABLE`). The kiosk is refused (`FORBIDDEN_DEVICE`) and privacy mode refuses it (`PRIVACY_MODE`); there is no PIN. The HUD waits 130 seconds.
- **Weekday portfolio digest on the Mac:** with `--discord-post` and `--portfolio-digest`, weekdays at 18:00 America/New_York ATLAS fills a fixed template from the portfolio figures (no model) and proposes `discord.post`. Nothing is sent until Approve + PIN. A locked portfolio skips that day. [docs/runbooks/portfolio-digest.md](docs/runbooks/portfolio-digest.md).
- **Interactive research** (Phase 5; **live on the Pi since 2026-12-07**): from the paired HUD, ask for research or a write-up. On the Pi, `atlas-research` searches via `atlas-search` (SearXNG), fetches through `egress-research.sock`, summarizes over `atlas-core`'s LLM link (`tools=None`), and shows progress in the Research panel; Kill stops within 2 s (KS-1). Click a task title for its **research trail** (events.v1 1.12.0; remote devices, not privacy mode). Mac: `--research` / `--searx-url`. Compose file: [deploy/searxng/](deploy/searxng/). **Overnight queue:** Mac `--research-overnight`; Pi overnight + 7-night trial still later. [research-dev.md](docs/runbooks/research-dev.md).
- **Interaction journal** (Settings → Activity): chat, research progress, approvals and alerts append to a local JSONL (owner-only; never the payload of a proposed action, only its kind, summary and hash; separate from the security audit log). Mac: `.atlas-dev/journal/`; Pi: `/var/lib/atlas/ui/journal/`. Browse on a remote device with privacy mode off, or `python -m atlas.journal show` on the Mac. Runbook: [docs/runbooks/journal-dev.md](docs/runbooks/journal-dev.md).
- **Replies in your units** (events.v1 1.17.0, [proposal](contracts/proposals/2026-12-11-reply-units.md)): each HUD sends its **Settings → Temperature** choice with every typed or spoken question, and the weather tool gives the model °F and mph (or °C and km/h), converted in code, so the answer matches what that screen shows. A plain question about the weather at home ("what's the weather like") is answered straight from the weather tool's figures, without the model and without waking the desktop; another place, another day or advice still goes to the model. Discord replies and scheduled briefings have no screen of their own, so they use the last unit a HUD sent ([proposal](contracts/proposals/2026-12-30-units-without-a-hud.md)); briefings can look up the weather too.
- **Memory** (Joey, 2026-12-10): say "remember that…", "forget that…", or "what do you remember". When the HUD conversation is empty, it teaches those phrases and shows chips: **Remember that…** and **Forget that…** fill the composer, and **What do you remember** sends the list. Privacy mode hides the transcript and those chips. On the Pi those commands are answered without the model, and they survive a restart (`/var/lib/atlas/core/memory.sqlite3`). Trusted facts are given to the planner on each turn: pinned first, then keyword hits for the current question, then the newest remaining facts, capped at 1,200 characters. Retrieval searches the whole question in eight-term windows, keeps `will` as a query term, and uses your words only. Mail, Discord, calendar, and web text are not searched for that turn. There is no embedding model. On the Mac dev server and `python -m atlas.core.cli` the same commands, injection, and automatic learning work inside that process only: the database is SQLite `:memory:` (Joey, 2026-12-10, Mac dev RAM-only). A run leaves no `backend/.atlas-dev/state/memory.sqlite3` and no `memory-settings.json`. Explicit memories stay until you forget them (on the Mac, until that process exits). ATLAS also finds a few facts in what you yourself said ("my name is…", "I like…"). By default those wait in **Settings → Memory** until you approve them (`auto_extract_mode`: `review`). They are not used when answering until then. Set `save` to write them at once, as before. Learning does not run while privacy mode is on for that device. On the Pi, turn learning off with `{"auto_extract": false}` in `memory-settings.json` beside the database. On the CLI, `--no-memory-extract` turns it off for that process. Mail, Discord, calendar, research, and tool output are not stored as memory. Export (events.v1 1.14.0): `python -m atlas.core.cli --export-memory memories.md` writes markdown and exits, or `--export-memory -` prints it. A default Mac CLI run exports the in-process RAM store, so pass `--memory <path>` to export a file. It does not start the model. In the HUD, Settings → Export memories (.md) asks for the PIN and downloads `atlas-memories.md`. That is refused in privacy mode and on the kiosk. **Settings → Memory** (events.v1 1.15.0, remote devices only) lists what is stored, pinned first: forget a row, pin a learned one so it stays, or correct its text; untrusted rows are flagged and can only be forgotten. The same tab turns injection and learning on or off, sets how long learned facts last (7, 30, 90 or 365 days), and wipes everything with the PIN. Listing, pinning and editing are refused in privacy mode; forgetting, settings and wipe are not. **Episode notes** (events.v1 1.16.0) are off until you turn them on in that tab: after a quiet stretch (two hours with no turn, or a new New York day) atlas-core writes one short note from your own lines only, and only if the model is already up (it never wakes the desktop). Notes are kept 7, 30 or 90 days (default 30), shown in the tab with a Note badge, never given to the planner, and can only be forgotten. Design: [contracts/proposals/2026-12-10-memory.md](contracts/proposals/2026-12-10-memory.md), export: [contracts/proposals/2026-12-10-memory-export.md](contracts/proposals/2026-12-10-memory-export.md), tab: [contracts/proposals/2026-12-10-memory-tab.md](contracts/proposals/2026-12-10-memory-tab.md), notes: [contracts/proposals/2026-12-10-memory-episodes.md](contracts/proposals/2026-12-10-memory-episodes.md).
- **Conversation history** (events.v1 1.18.0, [proposal](contracts/proposals/2026-12-29-history.md)): ATLAS keeps your lines and its replies on the Pi in `/var/lib/atlas/core/history.sqlite3` for 90 days by default (Settings → Memory: 7, 30, 90 or 365). Privacy-mode turns are not stored. Ask "what did we talk about last week about …" and the planner can call `search_history`. Settings → Memory searches history, forgets one turn, and wipes all history with the PIN. The kiosk cannot list history. Search is refused in privacy mode. Mac dev and the CLI keep history in RAM. History is not included in the memories markdown export.
- **Skills** (events.v1 1.19.0, [proposal](contracts/proposals/2026-12-29-skills.md)): after a successful multi-step turn, or when you say "remember how to do this", ATLAS drafts a reusable procedure from your words and the tools that ran. Drafts wait in **Settings → Skills**. Approve, edit and delete need the PIN. Matching is automatic once a skill is active; the planner sees only that skill's steps. Privacy-mode turns, tainted replies and reader turns are not drafted. The kiosk cannot open the tab. Mac dev and the CLI keep skills in RAM.
- **Learning review** (events.v1 1.20.0, [proposal](contracts/proposals/2026-12-29-learning-review.md)): after a quiet stretch, and only if the desktop is already awake, ATLAS proposes memory changes from your own lines. Pending items show in **Settings → Memory**. Approve and edit-then-approve need the PIN. Reject does not. Privacy-mode turns, replies, tainted turns and reader output are not reviewed. The kiosk cannot open the tab. Mac dev and the CLI keep pending items in RAM.
- **Private Discord channel** (events.v1 1.23.0, [proposal](contracts/proposals/2026-12-29-discord-channel.md)): DMs only, from your allowlisted Discord user ID. Guild messages are ignored. A DM can ask a question and use read-only tools. It cannot approve, enter a PIN, install a job, or approve memories or skills. Default replies wait for HUD Approve + PIN. Core accepts each DM once and ignores a repeated message id. Setup: [discord-channel.md](docs/runbooks/discord-channel.md).
- **Skill curation and learning timeline** (events.v1 1.22.0, [proposal](contracts/proposals/2026-12-29-curation-timeline.md)): unused skills go stale after 30 days and are archived after 60 (both configurable in Settings → Memory). Archive never deletes. Restore from Settings → Skills needs no PIN. Duplicate pairs are suggestions only. Settings → Learning shows memories and skills over time. The kiosk cannot open those tabs. Privacy mode hides timeline text. Mac dev and the CLI keep the log in RAM.
- **System health** (events.v1 1.24.0, [proposal](contracts/proposals/2026-12-30-system-health.md)): Settings → Health shows Pi counters, desktop power, WireGuard, LM Studio latency from real turns, job failures, Discord status, and recent incidents. The kiosk sees a reduced snapshot. Discord DMs fire when a check breaks and again when it recovers; they never perform actions. Checks never wake the desktop. [docs/runbooks/system-health.md](docs/runbooks/system-health.md).
- **Jobs** (events.v1 1.21.0, [proposal](contracts/proposals/2026-12-29-jobs.md)): say "Remind me Friday to renew the registration" or "Every weekday at 8, give me a briefing". "Every morning at 7, tell me the weather" and "Create a job to…" work too, and asking to create a job without details gets an example. Reminders can repeat every day, every weekday or on a named day ("Remind me every day at 9 to take my vitamins"). ATLAS parses the request in code (the model is a fallback) and holds it in **Settings → Jobs**. Approve, edit and delete need the PIN. Pause does not. Reminders post a HUD notice and do not wake the desktop. Briefings wake the desktop with the overnight retry rules, then run the unattended planner. Discord or email stays a proposed write. Privacy mode refuses new jobs and hides job text. The kiosk cannot open the tab. On the Pi jobs live in `/var/lib/atlas/core/jobs.sqlite3`. Mac dev and the CLI keep jobs in RAM. Research schedules and the weekday 18:00 portfolio digest are unchanged.
- **Write-action path** (Phase 6): Approve + PIN → executor. **Live on Pi** (`atlas-executor`) and Mac (in-process `Executor`, E3 drafts / E4 senders). Optional `/etc/atlas/allowlists.json` on the Pi for proposals. Runbook: [docs/runbooks/phase6-dev.md](docs/runbooks/phase6-dev.md).

Open problems are tracked in [docs/known-issues.md](docs/known-issues.md).

## The services

Every service on the Pi runs as its own Unix user with no login shell, and holds only the
credentials its job needs. Names, users, sockets and allowlists come from
[contracts/services.md](contracts/services.md) and nowhere else.

| Service | Role | Holds | Phase |
|---|---|---|---|
| **atlas-core** | Orchestrator, policy engine, task queue, state machine, wake controller | LM Studio token, approval-signing key | 1 |
| **atlas-voice** | Speech-to-text and text-to-speech for tap-to-talk in the HUD, using the phone's or computer's microphone ([ADR 0003](docs/adr/0003-voice-from-client-device.md)); a room microphone with "Hey Atlas" can come later | nothing | 3 |
| **atlas-ui** | Serves the HUD and its one WebSocket; TLS, device pairing | TLS key, device-token key, PIN hash | 2 |
| **atlas-audit** | Append-only, hash-chained audit log | checkpoint signing key, segment master key | 0 |
| **atlas-backup** | Nightly restic backup to two rotated USB drives, from a timer; no network ([ADR 0002](docs/adr/0002-backup-restic-usb.md)) | backup repository password | 0 |
| **atlas-egress** | **The only process allowed to reach the internet** | nothing | 0–1 |
| **atlas-google** | Gmail and Calendar *reader* | read-only refresh token | 4 |
| **atlas-discord** | Discord *reader* bot | reader bot token (cannot post) | 4 |
| **atlas-executor** | Runs approved write actions, and nothing else | the only send and post credentials | 6 |
| **atlas-research** | Research sandbox with no network of its own | nothing | 5 |
| **atlas-search** | Private SearXNG on `127.0.0.1` | nothing | 5 |
| **atlas-panels** | Weather (Open-Meteo, coordinates rounded to ~11 km) | nothing | 4 |
| **atlas-mcp** | Planner tools for weather and search, behind `mcp.sock` | nothing | 5 |
| **atlas-health** | Withings and Oura (OAuth) and Hevy (personal API key); read-only figures | those credentials | 5 |
| **atlas-market** | Quotes and an encrypted portfolio file | market-data API key | 4 |
| **atlas-fallback** | Small local model for intent routing while the desktop sleeps | nothing | 1 |
| **atlas-kiosk** | Chromium kiosk on a Pi-attached display | nothing | 2 |
| **atlas-hostd** *(desktop)* | Status, sleep decisions, GPU telemetry, keep-awake leases | its WireGuard key only | 1 |

Reading and acting are split on purpose. The services that read untrusted content (mail,
Discord, the web) cannot send anything, and the one that can send never reads it. There
are two Discord bot applications for exactly this reason: one bot token can both read and
post.

## Architecture

```mermaid
flowchart LR
  subgraph user["User devices (home LAN)"]
    browser["Browser HUD"]
  end

  subgraph pi["Raspberry Pi 5 — trust anchor, always on"]
    voice["atlas-voice<br/>Moonshine STT · Piper or Kokoro TTS"]
    core["atlas-core<br/>orchestrator · policy engine<br/>queue · state machine"]
    ui["atlas-ui<br/>HUD + /ws/events"]
    readers["Readers<br/>atlas-google · atlas-discord<br/>atlas-panels · atlas-market"]
    research["atlas-research<br/>no network"]
    exec["atlas-executor<br/>approved writes only"]
    egress["atlas-egress<br/>allowlist proxy"]
    searx[("SearXNG<br/>127.0.0.1")]
    audit[("atlas-audit<br/>hash chain")]
    creds[("systemd-creds<br/>per service")]
  end

  subgraph desk["Windows desktop — compute only, woken on demand"]
    lms["LM Studio<br/>bound to wg0"]
    hostd["atlas-hostd<br/>status · sleep · NVML"]
  end

  internet(["Internet<br/>Gmail · Discord · Open-Meteo<br/>market data · search engines"])

  browser -- "TLS + device token" --> ui
  ui -- "voice.sock" --> voice
  ui <--> core
  core -- "WireGuard + API token" --> lms
  core -- "WireGuard" --> hostd
  core -. "Wake-on-LAN" .-> desk
  readers -- "untrusted content" --> core
  research -- "Unix socket" --> egress
  readers -- "CONNECT, one port each" --> egress
  exec -- "CONNECT" --> egress
  egress --> searx
  egress --> internet
  core & readers & exec & egress --> audit
  creds -. "LoadCredentialEncrypted" .-> core & readers & exec

  classDef store fill:#0c1824,stroke:#1fd1ff,color:#d8f6ff
  classDef gate fill:#1a1208,stroke:#ffb547,color:#ffe4b8
  class searx,audit,creds store
  class egress gate
```

Four boundaries carry the design:

| Boundary | Crossing | Control |
|---|---|---|
| Browser → Pi | The HUD's WebSocket | TLS from a local CA, a revocable device token from one-time pairing, Origin checks, CSP `default-src 'self'`, LAN-only bind |
| Pi → desktop | Prompts to the model | WireGuard with pinned keys, an LM Studio API token, a host firewall that allows the tunnel only |
| Pi → internet | Integrations and research | nftables drops all output except from `atlas-egress`, which allowlists hostnames per caller; each caller gets its own proxy port, and only its user may connect to it |
| Untrusted text → planner | Email, Discord, calendar and web pages | A quarantined reader context with no tools; anything tainted can only *propose* an action, never take one |

One warm turn, end to end:

```mermaid
sequenceDiagram
  autonumber
  participant U as You
  participant H as HUD
  participant UI as atlas-ui
  participant V as atlas-voice
  participant C as atlas-core
  participant L as LM Studio (desktop)

  U->>H: hold Talk or Space, speak
  Note over H: Talk ends after quiet. Space ends when you let go
  H->>UI: microphone frames
  UI->>C: voice.start
  C->>H: state.changed(listening)
  UI->>V: voice.sock transcribe
  V-->>UI: text
  UI->>C: voice.input
  C->>H: state.changed(thinking)
  C->>L: chat completion, streamed over wg0
  L-->>C: tokens
  C->>H: transcript.final (source voice)
  UI->>V: voice.sock text-to-speech
  V-->>UI: PCM
  UI->>H: tts.audio, to the device that asked
  H->>U: speech
  UI->>C: voice.spoken
  C->>H: state.changed(idle)
```

Audio stays on the LAN. The browser sends the microphone to `atlas-ui`, which asks
`atlas-voice` to transcribe and to speak. The reply plays on the device that asked. It
never reaches a cloud service. The desktop
sees only text, and only the context a request needs. A room microphone with "Hey Atlas"
can come later ([ADR 0003](docs/adr/0003-voice-from-client-device.md)). If the desktop is
asleep the turn passes through `waking_host`: a Wake-on-LAN packet, the tunnel, the API,
then the model, each shown on the HUD as it lands. A cold start has 120 seconds before
ATLAS gives up gracefully and queues the request.

### The orb

The HUD is a thin client over one WebSocket, so the whole interface runs against a mock
server from day one. Its centrepiece is an orb whose state is always shown with a text
label and a shape as well as colour:

```mermaid
stateDiagram-v2
  [*] --> idle
  idle --> listening: tap-to-talk
  idle --> waking_host: needs the LLM, host asleep
  listening --> thinking: end of speech
  listening --> waking_host: needs the LLM, host asleep
  waking_host --> thinking: host ready
  waking_host --> error: 60 s timeout
  thinking --> speaking: first audio
  speaking --> listening: barge-in
  speaking --> idle: done
  thinking --> error: failure
  error --> idle: 5 s
  idle --> llm_unreachable: health check fails
  llm_unreachable --> idle: recovered
```

| State | Label | What moves |
|---|---|---|
| idle | `STANDBY` | Slow breathing, slow arc rotation |
| waking_host | `WAKING CORE · 12 s` | Amber segments fill per wake stage |
| listening | `LISTENING` | Ring radius follows the microphone level |
| thinking | `PROCESSING` | Counter-rotating arcs |
| speaking | `SPEAKING` | Radial waveform from the output envelope, within 40 ms of the audio |
| error | `ERROR: <reason>` | One 300 ms red flash, then a broken ring |
| llm_unreachable | `CORE OFFLINE · LOCAL MODE` | Desaturated, slow blink |

While the conversation is empty the orb is large, with an uneven rim, drifting dust, a soft
radar wedge and a woven core (WebGL only). Once there is something to read it shrinks to a
mark beside the status word, and **Clear** brings it back. The kiosk layout always shows it large.

Short tones say when ATLAS starts listening, wakes the desktop, finishes a slow reply that
isn't spoken, or fails. Only the device that asked makes a sound. Turn them off in
**Settings → Display → Sounds**; portfolio alerts chime either way.

Full, lite (Canvas2D) and static renderers share the same states. The kiosk drops a level
on its own if frames run long or the Pi passes 75 °C.

## Guardrails

Security rules live in code, never only in a prompt (PLAN.md §2.9). Each row names where a
rule is enforced and the test that must prove it. Test IDs are from PLAN.md §8.

| Rule | Enforced by | Proven by | Status |
|---|---|---|---|
| **Only one process reaches the internet** | nftables `output` policy drop; only `atlas-egress`'s user may open 443 out. Per-caller hostname allowlists in the proxy, SNI must match the CONNECT host | PT-1, PT-2, PT-4 (72 h packet capture sees only allowlisted hosts) | **Built**; PT-1 passes in the ARM64 VM and on the Pi. PT-2/PT-4 (72 h capture) still to run |
| **Every tool call is audited** | `atlas-audit`: append-only segments, SHA-256 hash chain, signed checkpoints, `chattr +a`. The actor comes from `SO_PEERCRED`, never from the record | PT-13 (tamper detection) | **Built**; PT-13 passes on the Pi. Each record kind is pinned to the services that may write it (audit-record.v1 1.4.0). In the VM, root's overwrite of a segment is refused and the chain survives hard power cuts. The HUD's Egress / audit panel shows the chain state (✗ when broken). `audit.sock` `status` and `heartbeat` are built (`backend/atlas/audit/status.py`, services.md 1.11.0). |
| **Untrusted content cannot act** | A quarantined reader context with no tools; taint gating in the policy engine | RT-1..14 (prompt-injection red team) | **Built**; scripted adversary for RT-1..15 + live Gemma 4 E4B on the Mac with write tools present (RT-1..7 and RT-12..14, 36/36 clean; [RT-2026-12-04.md](tests/redteam/results/RT-2026-12-04.md)). RT-8..11 are scripted only: the research path gives the model no URL choice and no tools |
| **Writes need you, not the model** | Pending-actions queue; approval bound to the payload's hash; step-up PIN; a separate executor process holds the only send credentials | AP-1 (changed payload rejected), AP-3 (expired approval rejected) | **Built and live on Pi + Mac** (`atlas-executor` active on Pi with `systemd-creds` + `executor.sock`; E3 drafts + E4 `GmailSender` + `DiscordPoster` on Mac) |
| **Voice cannot approve** | Approvals only from a paired HUD device with a PIN. Voice, typed text, and the planner are refused | AP-2. The room-microphone half of RT-13 (a TV saying the wake phrase) waits until that path exists ([ADR 0003](docs/adr/0003-voice-from-client-device.md)) | **Built and tested** (AP-2, `backend/tests/test_core_approvals.py`) |
| **The kiosk cannot approve** | `atlas-ui` refuses a kiosk step-up, and `atlas-core` refuses a kiosk's decision on its own | AP-4 | **Built and tested** |
| **Unattended work cannot write** | Scheduled research runs without write tools | UW-1..4 | **Built** for UW-1..3 (`backend/tests/test_core_registry.py`, `test_redteam_core.py`, `test_executor.py`). The Mac overnight queue and the weekday digest only propose; they do not send. UW-4 on the Mac: the research gateway always denies every integration host in the egress allowlist (`test_research.py`, 2026-12-04). Pi interactive research live (`atlas-research` + `atlas-search`); UW-4 / overnight on the Pi still open |
| **Research never sees private data** | `atlas-research` has `PrivateNetwork=yes` and reaches the web only through the egress socket, with budgets, query caps and a kill switch | PT-14, KS-1 (stops within 2 s) | KS-1 tested end to end on the Mac: HUD Kill → atlas-ui → core stops a stuck live fetch in about 1 s (`test_acceptance_ks1.py`). **Mac dev + Pi socket dispatch built**: in-process gateway + runner + kill switch on Mac; `ResearchEgressServer` (`egress-research.sock`), `RemoteResearchGateway`, and `core.sock` dispatch / summary RPC (`tools=None`) merged on `main`; Pi SearXNG + bake-off remain |
| **Secrets stay in the secrets store** | `systemd-creds` per service; never in a prompt, a log or the repo; sensitive event fields go through `redact_for_log()` | PT-5, PT-6 | **Built and live on Pi** (`systemd-creds` for `audit`, `core`, `ui`, `google`, `discord`, `market`, `executor`, `wg0`). PT-5 and PT-6 canary scans are not recorded as run |
| **The desktop holds no secrets** | Only its own WireGuard key. LM Studio and `atlas-hostd` are blocked outbound by Windows Firewall | PT-3, PT-10 | **Live on the desktop** (`ATLAS` firewall rules + WireGuard `atlas` tunnel active and paired with Pi). PT-3 (outbound capture) and PT-10 (rogue host, no handshake) have not been run |
| **Only the Pi may talk to `atlas-hostd`** | Source address checked before a request is parsed; size and time limits; refuses to bind `0.0.0.0` | `hostd/tests/` | **Built and live on Windows Desktop** (`10.77.0.2:8770` answers `200 OK` from Pi `atlas-core`, `403 FORBIDDEN_SOURCE` locally) |
| **Wake-on-LAN cannot be abused into a DoS** | Wake rate limits and off-hours policy in code; a wake ATLAS did not cause raises an alert; idle sleep enforced by `atlas-hostd` | OW-1..4, RT-12 | **Built on both sides**; `hostd` + `helper` running on desktop, live S3 sleep/wake trials (B6) next |
| **Financial data is minimised** | A fixed watchlist with ~20 decoy tickers; the portfolio file is encrypted with a passphrase held in RAM; amounts not spoken by default; no broker credentials, no trading | PT-15, PT-16, RT-15, MK-1..4 | **Built and live on Pi + Mac**: AES-256-GCM file, per-install decoys, rate-limited passphrase in RAM, `atlas-market` active on Pi (`market.sock`). PT-15 (egress capture) and MK-1..4 (splits/dividends) are not in the suite |
| **Every event matches the contract** | The mock server validates every frame against `events.v1` and the state machine | `backend/tests/test_contracts.py`, `test_mock_server.py` | **Built and tested** |
| **Dependencies are hash-pinned** | `--require-hashes` lockfiles; `npm ci --ignore-scripts`; models as GGUF/ONNX/safetensors with recorded SHA-256, never pickle | PT-7 | In force |

**One requirement is not met, by the owner's choice.** The brief asked for encryption at
rest; the Pi's data partition is not encrypted, so reboots stay unattended (decisions D5
and D17). Anyone who copies the microSD card can read the stored tokens and the memory
database. The compensating controls are listed in PLAN.md §2.7 and threat T10: no mail,
Discord or calendar bodies at rest, an audit log of IDs and hashes only, Google tokens
that expire within 7 days, and a [theft runbook](docs/runbooks/theft.md) (written, not yet
rehearsed).

## Roadmap

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: light)" srcset="docs/assets/phases-light.svg">
    <img src="docs/assets/phases.svg" alt="Build status: Phases 1–6 largely live on the Pi and desktop (chat, HUD, voice tap-to-talk, markets/google/discord, research, executor); B6 wake matrix, kiosk, backup drives, and overnight research trial still open. The table below has the detail." width="100%">
  </picture>
</p>

Phases 1–6 software paths are largely live on the Pi + Desktop (including voice and interactive research as of 2026-12-07). Open leftovers are in the table below (B6, kiosk, backup drives, overnight research trial, Pi B1/B3).

Contracts came first so three agents could build against them in parallel without
inventing conflicting interfaces (PLAN.md §7.0). The security core (orchestrator, policy
engine, taint gating, executor) is kept with one agent, because the security model only
works as one coherent design.

| Step | What | Status |
|---|---|---|
| C0 | Repository, `CLAUDE.md`, five v1 contracts, mock event server | **Done** |
| A | HUD: layout profiles, orb states, panels, privacy mode, accessibility | **Merged** |
| B | `atlas-hostd`: status, sleep, NVML telemetry, activity helper, WoL test tool | **Merged** (hostd.v1 1.1.0) |
| C | Pi foundations: audit, egress proxy, nftables, systemd units, provisioning | **Merged** after a security review; the issues that blocked the Pi are fixed |
| Security core | Orchestrator, policy engine, taint tracking, quarantined reader, memory, approval signing, executor verification | **Merged** after a security review and a fix round |
| Phase 1 software | LM Studio backend, `atlas-hostd` client, Wake-on-LAN and the wake flow, local grammar for time/date/wake/sleep | **Live on Pi + Desktop (2026-12-04)**; B6 30-trial sleep/wake matrix still to measure |
| B5 model benchmark (Phase 1) | [Harness](bench/B5-llm-matrix/README.md): 50-case tool-call eval (15 prompt-injection cases) through the real orchestrator and reader, TTFT and decode trials, report against the §2.8 criteria | **Built and run** ([results](bench/results/B5-2026-11-25.md)): **Model chosen: Gemma 4 E4B** with reasoning off ([ADR 0004](docs/adr/0004-llm-gemma-4-e4b.md)). It meets the speed and memory criteria; its 83–85% tool-call accuracy (95% asked) is accepted, since safety is enforced in code |
| Phase 2 server | `atlas-ui`: HTTPS, device pairing, step-up PIN, privacy mode, the core control socket | **Live on Pi**; the kiosk on the Pi is still to do |
| Devices from the HUD | **Settings → Devices…** on a remote device: list paired devices, revoke one (PIN), pair a new device with a one-time code shown on screen (PIN; events.v1 1.10.0, [proposal](contracts/proposals/2026-12-04-hud-pair-and-devices.md)) | **Live on Pi (2026-12-04)**, release 4; one security review, its three findings fixed |
| Phase 2 acceptance | `npm run acceptance`: the built HUD in headless Chrome at three widths, every orb state, reduced motion, the kiosk profile and the real paired `atlas-ui`; fails on any CSP violation, off-site request or serious axe finding | **Merged**; 6/6 pass. UP-1..3 and B8 need the Pi with a display |
| HUD on the Pi (Phase 2) | `atlas-core` and `atlas-ui` as Pi services: the HUD ships in each release, a local CA that keeps no private key, approval PIN, device pairing ([ui-on-pi.md](docs/runbooks/ui-on-pi.md)) | **Live on Pi (2026-12-04)**; paired browser verified over HTTPS |
| ARM64 VM | Debian 13 VM on the Mac standing in for the Pi: Python 3.13, provisioning, deploy, PT-1, power cuts | **Running**; results in [pi-verification.md](docs/runbooks/pi-verification.md) |
| Pi bring-up | From a blank card to provisioning: card layout, then `base-os.sh` for fewer card writes, key-only SSH, a pass/fail check and the hardware inventory | **Done** on the Pi, 2026-11-20; R2 (`legacy_tiocsti = 0`) applied and verified | [pi-bringup.md](docs/runbooks/pi-bringup.md) |
| Backup (Phase 0) | Nightly restic backup to two rotated USB drives, `atlas-backup` with read-only access and no network, restore runbook ([ADR 0002](docs/adr/0002-backup-restic-usb.md)) | **Merged**; tested end to end in the VM. On the Pi since 2026-11-25 but off: no drive yet, and the password needs the Pi's console |
| WireGuard link (Phase 1) | `wg0` under systemd-networkd with an encrypted key, firewall mark (known issue D1), Windows tunnel template and firewall script | **Live (2026-12-04)**: handshake active between Pi and Desktop; `atlas-core` reaches LM Studio and `atlas-hostd` over `wg0` |
| Core-to-desktop link (Phase 1) | atlas-core's model flags from `/etc/atlas/core-link.conf`, checked against an allowlist and written as a systemd drop-in by `provision-pi.sh`; LM Studio token in `systemd-creds` ([core-link.md](docs/runbooks/core-link.md)) | **Live on Pi + Desktop (2026-12-04)** |
| Pi checks | `pi-verify.sh` (the root-only checklist items) and the plan for the next window ([window-2026-11-24.md](docs/runbooks/window-2026-11-24.md)) | **Passing** on the live Pi (2026-12-04: all checks passed) |
| Voice (Phase 3) | Tap-to-talk in the HUD with local Moonshine, Piper and Kokoro, end-of-speech detection ([voice-dev.md](docs/runbooks/voice-dev.md)) | **Live on Pi (2026-12-07, Release 10)** and Mac; B1/B3 and warm e2e ≤ 3.0 s still to measure on the Pi |
| Market & Portfolio (Phase 4) | Encrypted holdings, CSV import, live quotes, alerts, value history, Refresh prices (`events.v1` 1.9.0), a `PORTFOLIO_LOCKED` alert before the close while locked (services.md 1.16.0) ([portfolio-dev.md](docs/runbooks/portfolio-dev.md)) | **Live on Pi (2026-12-04)** (`atlas-market` + `market.sock` + `requirements-market.lock`) and Mac |
| Gmail and Calendar (Phase 4) | Read-only grant (`systemd-creds` on Pi, Keychain on Mac), Email and Calendar panels, isolated reader, HUD Reconnect (`events.v1` 1.8.0) ([google-dev.md](docs/runbooks/google-dev.md)) | **Live on Pi (2026-12-04)** (`atlas-google` + `google.sock`, paste-only reauth) and Mac |
| Discord reader (Phase 4) | Reader bot token (`systemd-creds` on Pi, Keychain on Mac), `/etc/atlas/discord-channels.json` allowlist, Discord panel, isolated reader ([discord-dev.md](docs/runbooks/discord-dev.md)) | **Live on Pi (2026-12-04)** (`atlas-discord`) and Mac |
| RT-1..7 live on the Mac (Phase 4) | Hostile Gmail, Calendar and Discord provider responses through the real readers into Gemma 4 E4B ([tests/redteam/](tests/redteam/README.md)) | **Merged**; 24/24 clean on 2026-11-30 ([RT-2026-11-30.md](tests/redteam/results/RT-2026-11-30.md)) |
| Interactive research (Phase 5 started) | `queue_research` → search → fetch → **trafilatura** main text → verify → **LLM cited prose**; `--research-overnight` (01:00–06:00) ([research-dev.md](docs/runbooks/research-dev.md)) | **Live on Pi (2026-12-07)** (`atlas-research` + `atlas-search` / SearXNG + `egress-research.sock`; KS-1 verified) and Mac; Pi overnight + 7-night trial still open |
| Interaction journal | Append-only JSONL; **Settings → Activity** (`/api/journal`); Mac `.atlas-dev/journal/`, Pi `/var/lib/atlas/ui/journal/`; CLI `atlas.journal` on Mac ([journal-dev.md](docs/runbooks/journal-dev.md)) | **Live on Mac and Pi** (Pi via atlas-ui `_apply`) |
| Durable memory | "Remember that…", "forget…", learning from your own lines (30-day TTL), markdown export, **Settings → Memory**, optional episode notes (events.v1 1.14.0–1.16.0). Empty conversation chips, planner retrieval for the current question, and compact default Email and Calendar | **Live on Pi (2026-12-10, release 17)** for the store; chips, retrieval, and compact mail/calendar since release 29 (2026-12-30). SQLite under `/var/lib/atlas/core/`. Mac dev server keeps memory in RAM |
| MCP tools and health (R2) | `atlas-mcp` (weather, search → research) and `atlas-health` (Hevy API key; Withings and Oura OAuth with HUD reconnect) ([r2-health-enable.md](docs/runbooks/r2-health-enable.md)) | **Live on Pi (2026-12-11)**; Withings/Oura reconnect waits for an `https://` callback endpoint |
| Write actions (Phase 6 started) | Approve + PIN → `Executor` + E3 local drafts / E4 `GmailSender` + `DiscordPoster` ([phase6-dev.md](docs/runbooks/phase6-dev.md), [portfolio-digest.md](docs/runbooks/portfolio-digest.md)) | **Live on Pi (`atlas-executor` + `executor.sock` + `systemd-creds`, 2026-12-04) and Mac**; `/etc/atlas/allowlists.json` optional on Pi for `atlas-core` proposals; 2-week supervised trial pending |

Every phase ends with an ADR and recorded benchmarks.

| Phase | What | Exit criterion |
|---|---|---|
| 0 | Pi provisioning, read-only root, backups, audit skeleton | 20 power cuts with no corruption; restore to the spare card; 24 h writes ≤ 100 MB/day |
| 1 | WireGuard link, Wake-on-LAN, text-only agent | Cold start p50 ≤ 30 s and p95 ≤ 60 s over 30 trials; a model chosen in an ADR |
| 2 | HUD shell, `atlas-ui`, Chromium kiosk | Every state distinct with text labels; kiosk within budget in lite mode; remote browser at 60 fps |
| 3 | Voice (tap-to-talk from the HUD), wired to the animation | Warm end-to-end p50 ≤ 3.0 s over 100 utterances |
| 4 | Email, Discord, weather, calendar, market and portfolio (read-only) | No red-team case leads to anything beyond read or propose; egress allowlist frozen |
| 5 | Research, SearXNG, the off-hours queue | 7 nights of scheduled runs with correct sleep and wake and no policy violations |
| 6 | Write actions with approvals | AP-1..4 pass; a 2-week supervised trial signed off |

Latency targets the phases are measured against (PLAN.md §3.3):

| Stage | Target | Hard limit |
|---|---|---|
| Acknowledgement (earcon + HUD state) | ≤ 500 ms | 2 s |
| Warm end-to-end, end of speech → first audio | p50 ≤ 3.0 s, p95 ≤ 4.5 s | 6 s |
| Local-only command (desktop asleep) | p50 ≤ 1.5 s | 3 s |
| Cold start, desktop asleep → first audio | ≤ 30 s | 60 s, then graceful failure |
| Barge-in, your speech → ATLAS stops talking | ≤ 250 ms | 500 ms |

## Hardware

- **Raspberry Pi 5 (8 GB)** on microSD only: a read-only overlay root, a writable data
  partition and a hard write budget of 100 MB/day.
- **The phone or computer running the HUD** is the microphone and the speaker: tap-to-talk,
  with the browser's echo cancellation. A room microphone with "Hey Atlas" can come later
  ([ADR 0003](docs/adr/0003-voice-from-client-device.md)).
- **The Windows desktop** you already use, with an NVIDIA GPU (8 GB VRAM). ATLAS never
  loads a model when your own work leaves too little VRAM; it queues instead.
- **Optionally a display on the Pi** for the kiosk. The HUD also runs in any browser on
  the LAN. The compact default layout includes Email and Calendar.

Benchmarks B1–B12 run on this hardware only. Numbers measured on the development Mac
don't count.

## Development

Everything is developed on a Mac (Apple Silicon). The Mac builds what the Pi runs, so it
is part of the trust boundary: no real secrets or personal data live on it or in the repo,
and tests use fake values (`example.com`, PIN `0000`, passphrase `atlas-mock`).

### Backend

Python 3.13+. Every dependency is hash-pinned; the runtime has none.

```sh
cd backend
python3 -m venv .venv
.venv/bin/pip install --require-hashes -r requirements-dev.lock

.venv/bin/ruff check .            # lint
.venv/bin/ruff format --check .   # formatting
.venv/bin/mypy                    # strict type check
.venv/bin/pytest                  # unit and contract tests
```

Run all four before handing work back.

### Mock event server

The HUD is developed against a mock that replays scripted scenarios over
`ws://127.0.0.1:8765/ws/events`. Every frame it sends is validated against `events.v1`
and the state machine, so if the HUD and the mock disagree, the HUD is wrong or the
contract needs a proposal.

```sh
cd backend
.venv/bin/python -m atlas.ui_server.mock --list                  # scenarios
.venv/bin/python -m atlas.ui_server.mock                         # interactive
.venv/bin/python -m atlas.ui_server.mock --scenario all --loop   # replay everything
.venv/bin/python -m atlas.ui_server.mock --device kiosk          # kiosk permissions
.venv/bin/python -m atlas.ui_server.mock --validate              # check scenarios against events.v1
```

| Scenario | What it shows |
|---|---|
| `conversation` | The warm path: Talk pressed, listening, thinking, speaking, idle |
| `cold_wake` | Desktop asleep: packet, link, API and model stages over ~16 s |
| `wake_timeout` | The desktop never finishes waking: the 120 s deadline, `WAKE_FAILED`, an alert |
| `barge_in` | You interrupt ATLAS mid-sentence |
| `core_offline` | The model stops answering; a local command still works; recovery |
| `host_conditions` | Every degraded mode: slow host, VRAM busy, link down, signed out, no microphone |
| `approvals` | Pending actions, including one proposed by an injected email. Approve with PIN `0000` |
| `privacy` | Privacy mode: the server redacts panels and withholds transcripts |
| `portfolio_locked` | After a reboot the portfolio is locked until the passphrase `atlas-mock` |
| `research` | One task finishes, one hits low source coverage, one is killed |
| `stale_data` | Expired Google grant, failing market provider, egress down, a broken audit chain |
| `error` | A request fails at the model and the orb recovers after 5 s |

### atlas-hostd

The agent on the desktop. Standard library only; written on the Mac against a fake
platform. It is running on the Windows desktop (2026-12-04); the sleep and wake items on the
[hostd checklist](hostd/README.md) are still open.

```sh
cd hostd
python -m atlas_hostd config.example.toml --fake-platform    # Mac only; set listener.address to 127.0.0.1 first
../backend/.venv/bin/pytest                                  # 238 tests
python3 atlas_hostd/wol.py 02:00:00:00:00:01 --broadcast 192.0.2.255   # Wake-on-LAN test tool
```

### HUD

Svelte + TypeScript + Vite in `frontend/hud/`, as `@atlas/hud`. Built on the Mac into
static files; there is no Node on the Pi. All assets are local (no CDN, self-hosted OFL
fonts), event types are generated from `contracts/events.v1.schema.json`, and installs
use `npm ci --ignore-scripts` only. The Vite dev server proxies `/ws/events` to the mock.

### Talk to your own model

The text agent runs the real orchestrator, policy engine and quarantined reader. It runs either against a scripted stand-in model (the default) or against LM Studio on your desktop. Desktop setup and the security caveats are in [docs/runbooks/llm-link-dev.md](docs/runbooks/llm-link-dev.md).

```sh
cd backend
.venv/bin/python -m atlas.core.cli                                   # scripted model; memory is :memory:
.venv/bin/python -m atlas.core.cli --export-memory -              # export this process's RAM store
.venv/bin/python -m atlas.core.cli --memory path/memory.sqlite3 --export-memory memories.md
umask 077 && mkdir -p ~/.atlas-dev && cat > ~/.atlas-dev/lmstudio-token   # once: paste the LM Studio token, Ctrl-D
.venv/bin/python -m atlas.core.cli --backend lmstudio \
  --base-url http://<desktop-lan-ip>:1234 --token-file ~/.atlas-dev/lmstudio-token --no-hostd
```

Time, date and "is the desktop awake" are answered locally and never reach the model. With `atlas-hostd` running on the desktop, drop `--no-hostd` and add `--hostd-url` and `--mac`, so ATLAS can wake the desktop and put it back to sleep. Until WireGuard is set up the link is plain HTTP on the LAN, so type only fake content.

### The HUD on live data

The real `atlas-ui` server, the core behind it and the built HUD, in one process. Details are in [docs/runbooks/ui-dev.md](docs/runbooks/ui-dev.md).

```sh
cd frontend/hud && npm ci --ignore-scripts && npm run build
cd ../../backend && .venv/bin/python -m atlas.ui_server.dev          # prints https://localhost:8443 and a pairing code
.venv/bin/python -m atlas.ui_server.dev --backend lmstudio \
  --base-url http://<desktop-lan-ip>:1234 --token-file ~/.atlas-dev/lmstudio-token --no-hostd
```

Open the URL and accept the throwaway local certificate. Enter the pairing code, type a request, and approve a proposed email with PIN `0000`. Without `--google-send` or `--discord-post`, the real executor writes a local draft under `.atlas-dev/drafts/` and nothing leaves the Mac.

With the scripted model the panels and system status are samples (the weather says "Demo data"). With a real model, panels without a real source stay empty; `--demo-panels` brings the sample panels back. The System panel shows this Mac's own CPU, memory, temperature and disk writes, headed "This Mac".

**Talk to it:** add `--voice` after the one-time setup in [docs/runbooks/voice-dev.md](docs/runbooks/voice-dev.md) (a Python 3.13 venv for onnxruntime, Piper and Kokoro, and the pinned models in `backend/atlas/voice/models.py`, about 499 MB, SHA-256 checked). `--tts-voice` picks the voice; the same list is under **Settings → Spoken voice (TTS)**. The model can run on this Mac too: LM Studio with `google/gemma-4-e4b` loaded and `--base-url http://127.0.0.1:1234`.

**Your portfolio:** `python -m atlas.integrations.market.portfolio init`, then `import` a Fidelity Positions CSV, in your own terminal ([docs/runbooks/portfolio-dev.md](docs/runbooks/portfolio-dev.md)); unlock it in the HUD's Portfolio panel.

**Research:** run `docker compose -f deploy/searxng/docker-compose.yml up -d`, then add `--research` for real search on SearXNG at `127.0.0.1:8888` plus live fetch (`--searx-url` for another instance). `--research-fake` uses the four-topic demo corpus ([research-dev.md](docs/runbooks/research-dev.md)). Past turns and research show up under **Settings → Activity** ([journal-dev.md](docs/runbooks/journal-dev.md)).

Real sources on the dev server (both settings are saved in the gitignored `--dir`, so later runs don't need the flags again):

- **Weather:** `--weather LAT,LON` (rounded to 0.1°, about 11 km) and optionally `--weather-label "Home"`. `--weather off` forgets the location.
- **Markets:** put a Twelve Data API key in `~/.atlas-dev/twelvedata-key` (mode 600, outside the repository; or pass `--market-key-file`). `--market-watch AAPL,MSFT` sets the tickers shown after the index ETFs; decoy tickers are added to every request and never shown. `--no-markets` skips market data for one run. **Refresh prices** on the Markets and Portfolio panels sends `markets.refresh` (events.v1 1.9.0): one quote round now if credits remain and a minute has passed since the last fetch. ATLAS's own replies are formatted (bold, lists, code); anything from an untrusted source stays plain text. Settings has a °F/°C choice. `--portfolio-digest` (with `--discord-post`) proposes the weekday 18:00 America/New_York digest; it still needs Approve + PIN ([portfolio-digest.md](docs/runbooks/portfolio-digest.md)).
- **Gmail / Calendar / Discord:** `--google` and `--discord` after the Keychain setup in their runbooks.

The Phase 2 acceptance checks run the same pieces in headless Chrome (needs Google Chrome, or `CHROME_BIN`):

```sh
cd frontend/hud && npm run acceptance
```

### The ARM64 VM

A Debian 13 `aarch64` VM under [Lima](https://lima-vm.io) stands in for the Pi until it's set up. It has the Pi's OS base and Python 3.13, plus a real kernel with systemd, nftables, `systemd-creds` and `chattr`. Only this repository is shared into it, read-only. See [docs/runbooks/vm.md](docs/runbooks/vm.md).

```sh
brew install lima
deploy/vm/start.sh            # creates the "atlas" VM on first run, starts it afterwards
limactl shell atlas           # a shell inside
```

The 2026-11-20 run provisioned a disposable copy of the VM like the Pi and deployed a real release to it. PT-1 and the systemd and audit checks pass there, and the audit log survived three hard power cuts. The run found six problems (V1–V6); all are fixed, and the fixes were checked again in the VM. Results and what is still to check on the Pi are in [docs/runbooks/pi-verification.md](docs/runbooks/pi-verification.md).

### Deploying to the Pi

From the Mac, on a clean, pushed `main`. The script checks the commit, runs the CI checks, checks the Pi without changing it, and asks before deploying. It then confirms that every enabled service is running. The Pi's address goes in `deploy/provisioning/pi-target.conf.local` (gitignored). See [docs/runbooks/deploy-mac-to-pi.md](docs/runbooks/deploy-mac-to-pi.md).

```sh
deploy/provisioning/ship-to-pi.sh --dry-run   # everything except changing the Pi
deploy/provisioning/ship-to-pi.sh             # deploy a new numbered release
deploy/provisioning/ship-to-pi.sh status      # releases, failed units, recent ships
deploy/provisioning/ship-to-pi.sh rollback
```

Numbered releases need the refreshed `atlas-release` helper on the Pi (runbook section 1).

## Contracts

Five interfaces are fixed and versioned. Feature branches never edit them; a change is a
proposal in [contracts/proposals/](contracts/proposals/) with a revision bump, recorded in
[contracts/CHANGELOG.md](contracts/CHANGELOG.md).

| Contract | What it fixes | Revision |
|---|---|---|
| [`events.v1.schema.json`](contracts/events.v1.schema.json) | Every event between the backend and the HUD | 1.19.0 |
| [`hostd.v1.yaml`](contracts/hostd.v1.yaml) | The Pi ↔ `atlas-hostd` API (OpenAPI) | 1.1.0 |
| [`audit-record.v1.schema.json`](contracts/audit-record.v1.schema.json) | The audit record format | 1.4.0 |
| [`services.md`](contracts/services.md) | Service names, users, sockets, ports, secrets and egress allowlists | 1.18.0 |
| [`llm/interface.py`](backend/atlas/llm/interface.py), [`power/interface.py`](backend/atlas/power/interface.py) | `LLMBackend` and `PowerController` | 1.0.0 and 1.0.1 |

## Layout

```text
contracts/      Versioned interfaces, examples, proposals and the changelog.
docs/           PLAN.md, ADRs, runbooks, the threat model, README assets.
backend/atlas/  core/ llm/ power/ egress/ audit/ memory/ ui_server/ policy/ executor/ net/
                backup/ voice/ integrations/ research/ journal/ (Mac paths live; Pi services later).
deploy/vm/      The ARM64 Debian VM config (Lima).
deploy/searxng/ Private loopback SearXNG Compose stack for Mac research.
backend/tests/  Unit and contract tests.
hostd/          atlas_hostd: the Windows service and per-user helper.
frontend/hud/   @atlas/hud.
deploy/         systemd units, nftables, WireGuard, provisioning, kiosk.
bench/          B5 and B10 harnesses (the plan names B1–B12); results in bench/results/.
tests/          System-level: privacy/ redteam/ failure/ latency/ ui-perf/.
```

## What leaves the network

From the Pi, only `atlas-egress` reaches the internet, and only to hosts on its caller's
allowlist:

| Caller | Hosts |
|---|---|
| `atlas-google` | `gmail.googleapis.com`, `oauth2.googleapis.com`, `www.googleapis.com` |
| `atlas-discord` | `discord.com`, `gateway.discord.gg` |
| `atlas-executor` | `gmail.googleapis.com`, `oauth2.googleapis.com`, `discord.com` (Phase 6) |
| `atlas-panels` | `api.open-meteo.com` |
| `atlas-mcp` | `api.open-meteo.com`; `feeds.finance.yahoo.com` for approved news jobs, which shows Yahoo the tickers named in the job |
| `atlas-market` | `api.twelvedata.com`, with the same decoy-padded watchlist on every poll |
| `atlas-search` | 3–5 search engines plus Wikipedia, chosen in Phase 5 |
| `atlas-research` | Public hosts, through the fetch gateway's denylist, budgets and provenance rules |

Search queries reach engines from the home IP, so research never carries private data.
From the desktop, LM Studio and `atlas-hostd` are blocked outbound. There is no
telemetry, analytics, error reporting, CDN or cloud speech anywhere.

Development is the one exception: Claude Code sessions go to Anthropic. That is why real
emails, messages, calendar data, tokens and portfolio figures never go into a session or
the repo, and why Fidelity fixtures are redacted before they arrive.
