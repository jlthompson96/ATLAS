# ATLAS services, v1

**Schema revision:** 1.25.0 · **Sources:** PLAN.md §0.2, §1.2, §2.9–2.16, §5.1–5.3 · Versioning rules: [README.md](README.md)

This file is the single source for service names, Unix users, listeners, secrets and egress allowlists. nftables rules, systemd units, the egress proxy config and the audit `actor` enum are all generated from or checked against it.

## 1. Services

Each Pi service runs as its own system user, named the same as the service (`atlas-<name>`), with no login shell and no home directory beyond its `StateDirectory=`.

| Service | Unix user | Host | Role | Status |
|---|---|---|---|---|
| `atlas-core` | `atlas-core` | Pi | Orchestrator, policy engine, task queue, state machine, power controller, approval signing | Phase 1 |
| `atlas-voice` | `atlas-voice` | Pi | Tap-to-talk STT and TTS for the HUD (Moonshine, Piper or Kokoro). No wake word, VAD or AEC (ADR 0003) | Phase 3 |
| `atlas-ui` | `atlas-ui` | Pi | Serves the static HUD and `/ws/events`; TLS; device pairing | Phase 2 |
| `atlas-audit` | `atlas-audit` | Pi | Append-only hash-chained audit log | Phase 0 |
| `atlas-egress` | `atlas-egress` | Pi | **The only process allowed to reach the internet.** CONNECT proxy, research fetch/search API | Phase 0–1 |
| `atlas-google` | `atlas-google` | Pi | Gmail + Calendar **reader** (holds the read grant only). Called `atlas-mail` in older plan text. | Phase 4 |
| `atlas-discord` | `atlas-discord` | Pi | Discord **reader** bot | Phase 4 |
| `atlas-executor` | `atlas-executor` | Pi | Runs approved write actions only; holds the only send/post credentials | Phase 6 |
| `atlas-research` | `atlas-research` | Pi | Research sandbox, `PrivateNetwork=yes`; talks only to `atlas-egress` over a Unix socket | Phase 5 |
| `atlas-search` | `atlas-search` | Pi | SearXNG, private instance | Phase 5 |
| `atlas-panels` | `atlas-panels` | Pi | Weather (Open-Meteo) | Phase 4 |
| `atlas-mcp` | `atlas-mcp` | Pi | MCP tool bridge for planner weather/search (ATLAS-owned tools behind `mcp.sock`) | Phase 5 |
| `atlas-health` | `atlas-health` | Pi | Withings + Oura **reader** (OAuth) and Hevy **reader** (personal API key); structured daily / last-workout figures into core | Phase 5 |
| `atlas-market` | `atlas-market` | Pi | Quotes, portfolio ledger, encrypted portfolio file | Phase 4 |
| `atlas-fallback` | `atlas-fallback` | Pi | Pi fallback LLM for intent routing (`PiLocalBackend`), separate process so it can be preempted and memory-capped | Phase 1 (**new in C0**) |
| `atlas-kiosk` | `atlas-kiosk` | Pi | Chromium kiosk session (loopback only) | Phase 2 |
| `atlas-backup` | `atlas-backup` | Pi | Nightly encrypted restic backup of config, credentials and service state to a USB drive (ADR 0002). Oneshot unit started by `atlas-backup.timer`; no listener, no network, writes no audit records. Its root helper unit `atlas-backup-mount.service` mounts the allowlisted drive for the run (not a service user) | Phase 0 |
| `atlas-hostd` | Windows service account (`NT SERVICE\atlas-hostd`) | Desktop | Status, sleep, NVML telemetry, keep-awake leases | Phase 1 |
| `atlas-hostd-helper` | the signed-in user | Desktop | Per-user activity reporter, started at sign-in | Phase 1 |

**Reconciled in C0 (review these):**

- **Calendar belongs to `atlas-google`, not `atlas-panels`.** §5.2 lets `atlas-panels` reach the Calendar API, but §2.10 puts `calendar.readonly` in the same OAuth grant as `gmail.readonly`, and one grant means one refresh token. Giving that token to two services would double its exposure. So `atlas-google` fetches both mail and calendar and feeds both panels; `atlas-panels` does weather only.
- **Two Discord bot applications.** One bot token can both read and post, so a single bot breaks the rule that the reader physically cannot send (§2.9, rule 4). Plan: a *reader* bot (Message Content intent, **no** Send Messages permission in any channel) held by `atlas-discord`, and a *poster* bot (Send Messages only in allowlisted channels, no Message Content intent) held by `atlas-executor`. Discord enforces both through role permissions.
- **`atlas-fallback`** is a new service user. The plan names `PiLocalBackend` but not where it runs.

## 2. Listeners and ports

| Listener | Bound to | Who connects | Notes |
|---|---|---|---|
| `atlas-ui` HTTPS + WSS (`/ws/events`) | Pi LAN IP `:443` and `127.0.0.1:443` | LAN browsers, the kiosk | TLS from the ATLAS local CA. The certificate names the Pi's LAN address, 127.0.0.1 and localhost, plus the optional `PI_UI_NAME` from the site file. With a name set, `https://<name>` is an allowed Origin too. Device token cookie + Origin check (§4.5). Binds 443 via `AmbientCapabilities=CAP_NET_BIND_SERVICE`. |
| `atlas-core` control socket | `/run/atlas/core.sock` | `atlas-ui`, `atlas-voice`, `atlas-google`, `atlas-discord`, `atlas-panels`, `atlas-mcp`, `atlas-health`, `atlas-market`, `atlas-research`, `atlas-fallback` | Unix socket; peer identity from `SO_PEERCRED`. `atlas-research` may call `ping`, `research.subscribe` (receives `research.enqueue`, `research.kill`, `research.kill_all`, and `research.schedule_sync` — never HUD events or private items), `research.progress`, `research.complete`, `research.summarize` (runs the `tools=None` evidence summary on `atlas-core`'s LLM link so `atlas-research` keeps `PrivateNetwork=yes`), `research.schedule_ack`, `research.power_state`, `research.wake`, `research.wake_complete`, `research.sleep` (`SCHEDULED_RESEARCH` / `QUEUE_DRAINED` only, policy-checked in `atlas-core`), `panel.publish` (`digest` only), `alert.publish` (`WAKE_FAILED` only), and `research.trail` (one `TrailEntry` for a task it reported in `research.progress`; since 1.10.0). `atlas-ui` may call `task.trail.get` (since 1.10.0). `atlas-ui` may call `memory.export` (since 1.14.0): markdown of non-expired memory rows, after atlas-ui has checked the device (remote only), privacy mode, and a step-up token spent once. The markdown is the socket reply, not an event atlas-core publishes, and it is not logged or written on the Pi. `atlas-ui` may call `memory.list`, `memory.forget`, `memory.pin`, `memory.edit`, `memory.settings` and `memory.wipe` (since 1.15.0, the HUD Memory tab), after atlas-ui has checked the device (remote only), privacy mode where the rule refuses it, the rate limit, and for `memory.wipe` a step-up token spent once. On a settings change atlas-core rewrites `memory-settings.json` in its `StateDirectory` (0600, atomic replace), beside `memory.sqlite3`. Row text is never logged; atlas-core logs ids and counts. `atlas-ui` may call `history.search`, `history.forget` and `history.wipe` (since 1.17.0, proposal 2026-12-29-history), after atlas-ui has checked the device (remote only), privacy mode where the rule refuses it, the rate limit, and for `history.wipe` a step-up token spent once. atlas-core keeps conversation turns in `history.sqlite3` in its `StateDirectory` (mode 0600), beside `memory.sqlite3`. Turn text is never logged; atlas-core logs ids and counts. `atlas-ui` may call `skill.list`, `skill.approve`, `skill.edit`, `skill.reject`, `skill.disable` and `skill.delete` (since 1.18.0, proposal 2026-12-29-skills), after atlas-ui has checked the device (remote only), privacy mode where the rule refuses it, the rate limit, and for approve, edit and delete a step-up token spent once. atlas-core keeps skills in `skills.sqlite3` in its `StateDirectory` (mode 0600), beside `memory.sqlite3`. Skill text is never logged; atlas-core logs ids and counts. `atlas-ui` may call `memory.review.list`, `memory.review.approve` and `memory.review.reject` (since 1.19.0, proposal 2026-12-29-learning-review), after atlas-ui has checked the device (remote only), privacy mode where the rule refuses it, the rate limit, and for approve a step-up token spent once. Pending proposals live in `memory.sqlite3` in atlas-core's `StateDirectory`. Pending text is never logged; atlas-core logs ids and counts. `atlas-ui` may call `job.list`, `job.approve`, `job.edit`, `job.pause`, `job.reject` and `job.delete` (since 1.20.0, proposal 2026-12-29-jobs), after atlas-ui has checked the device (remote only), privacy mode where the rule refuses it, the rate limit, and for approve, edit and delete a step-up token spent once. atlas-core keeps jobs in `jobs.sqlite3` in its `StateDirectory` (mode 0600), beside `memory.sqlite3`. Job text is never logged; atlas-core logs ids and counts. `atlas-ui` may call `skill.restore`, `skill.duplicate.dismiss` and `learning.timeline` (since 1.21.0, proposal 2026-12-29-curation-timeline), after atlas-ui has checked the device (remote only) and privacy mode where the rule says so. atlas-core keeps learning events in `learning.sqlite3` in its `StateDirectory` (mode 0600), beside `memory.sqlite3`. Event text is never logged; atlas-core logs ids and counts. The skill curator runs in atlas-core once a UTC day and does not wake the desktop. `atlas-discord` may call `discord.inbound` (since 1.22.0, proposal 2026-12-29-discord-channel) for a DM from the allowlisted owner only. `atlas-ui` may call `privacy.announce` (`on`, `device_id`) so Discord turns refuse while any announced device is in privacy mode, and refuse until a HUD has announced after a core restart. The poster bot may DM that owner user ID. `atlas-ui` may call `health.get` and `health.settings` (since 1.24.0, proposal 2026-12-30-system-health), after atlas-ui has checked the device (the kiosk may `health.get` a reduced snapshot; `health.settings` is remote only), the rate limit, and for `health.settings` a step-up token spent once. atlas-core keeps `health-settings.json` and `health-incidents.sqlite3` in its `StateDirectory` (mode 0600). The Mac dev server and the CLI keep both in RAM. atlas-core also keeps the last `units` a HUD sent in `reply-units.json` there (mode 0600, one enum value; since 1.24.1), for Discord DMs and scheduled jobs. Health checks never wake the desktop. Incident text is never conversation content; atlas-core logs kinds and counts. `atlas-health` may call `health.figures` (structured daily Withings/Oura and Hevy last-workout figures for planner tools `get_withings` / `get_oura` / `get_hevy`; kept in atlas-core memory only, never sent to the HUD) and `alert.publish` (`HEALTH_REAUTH_DUE` only). `atlas-market` may call `alert.publish` (`PORTFOLIO_LOCKED` only; since 1.16.0): on a trading day, while the portfolio is locked during the 30 minutes before that day's regular close, one `warn` alert with `alert_id` `portfolio-locked-<YYYY-MM-DD>` (the New York trading day) and a fixed message with no figures, holdings or symbols. `atlas-core` keeps trails in `research-trail.jsonl*` in its `StateDirectory`: one file per UTC day, deleted after 30 days, at most 4 MiB per file. |
| `atlas-voice` socket | `/run/atlas/voice.sock` | `atlas-ui` only | Newline JSON; peer identity from `SO_PEERCRED`. `ping` (no payload). `stt` (one recording of base64 PCM, answered with the text). `tts` (text in, optional `voice` id, a stream of PCM chunks out). `set_voice` (a `voice` id; switches the default). An unknown id is `INVALID_MESSAGE`. The id list stays in `backend/atlas/voice/models.py`, not in this contract. Audio is held in memory only, never logged or written to disk (ADR 0003). |
| `atlas-market` socket | `/run/atlas/market.sock` | `atlas-ui` only | Newline JSON, one request per connection; peer identity from `SO_PEERCRED`. Operations: `portfolio.unlock` (the passphrase), `portfolio.import.preview` (the CSV text), `portfolio.import.save`, `portfolio.import.discard` (the HUD's CSV import, events.v1 1.4.0), `portfolio.alert_rule` (one alert-rule change, events.v1 1.7.0), `markets.refresh` (one quote round now if credits allow, events.v1 1.9.0), `ping` (no payload). Answers are `{"ok": true, ...}` or `{"ok": false, "code", "message"?}` with codes `BAD_PASSPHRASE`, `RATE_LIMITED`, `BUSY`, `NOT_AVAILABLE`, `PORTFOLIO_LOCKED`, `IMPORT_INVALID`, `UNKNOWN_IMPORT`, `RULE_INVALID`, `UNKNOWN_RULE`, and `INVALID_MESSAGE` for anything malformed, too long or unknown. The passphrase and the derived key never leave atlas-market's memory and are never logged (D21). The CSV text is held in atlas-market's memory only while it is parsed, and the parsed pending import until it is saved, discarded or 10 minutes pass; neither is logged or written anywhere but the encrypted portfolio file. |
| `atlas-google` socket | `/run/atlas/google.sock` | `atlas-ui` only | Newline JSON, one request per connection; peer identity from `SO_PEERCRED`. Operations: `reauth.start`, `reauth.finish` (the address the browser landed on after consent), `reauth.cancel` (the HUD's Google reconnect, events.v1 1.8.0), `reauth.status` (read-only: a flow's state; atlas-ui asks it only for a flow that can finish on its own, i.e. on the Mac dev server), `ping` (no payload). Answers are `{"ok": true, ...}` or `{"ok": false, "code", "message"?}` with codes `REAUTH_INVALID`, `UNKNOWN_FLOW`, `EXPIRED`, `GOOGLE_REFUSED`, `ACCOUNT_CHANGED`, `RATE_LIMITED`, `NOT_AVAILABLE`, and `INVALID_MESSAGE` for anything malformed, too long or unknown. atlas-ui checks the device and consumes the step-up token on `core.sock` (`stepup.consume`) before forwarding `reauth.finish`; the token never reaches atlas-google. The pasted address, the code, the PKCE verifier and the tokens stay in atlas-google's memory and are never logged. No loopback redirect listener on the Pi (the Mac dev server only). atlas-google may also call `alert.publish` on `core.sock`, for `GOOGLE_REAUTH_DUE` only. |
| `atlas-mcp` socket | `/run/atlas/mcp.sock` | `atlas-core` only | Newline JSON, one request per connection; peer identity from `SO_PEERCRED`. Operations: `ping`, `list_tools`, `call_tool` (`name` + JSON `args`). Answers are `{"ok": true, ...}` or `{"ok": false, "code", "message"?}` with codes `UNKNOWN_TOOL`, `INVALID_ARGS`, `RATE_LIMITED`, `NOT_AVAILABLE`, `INVALID_MESSAGE`. Tool results are ATLAS-owned structured fields or enqueue acknowledgements; never raw provider prose or web page bodies. The one exception is `news.headlines` (since 1.25.0; args: one `ticker`): at most 10 `items` of `title`, `link`, `source` and `published_at`. They are untrusted text for the post template of an approved news job, never for the planner. Config allowlist: `/etc/atlas/mcp.json`. |
| `atlas-health` socket | `/run/atlas/health.sock` | `atlas-ui` only | Newline JSON, one request per connection; peer identity from `SO_PEERCRED`. Operations: `ping`, `reauth.start` / `reauth.finish` / `reauth.cancel` / `reauth.status` (each takes `vendor`: `withings` \| `oura`). Answers mirror `google.sock` codes plus `UNKNOWN_VENDOR`. atlas-ui consumes the step-up token on `core.sock` before `reauth.finish`; tokens never reach the HUD. No loopback redirect listener on the Pi. |
| `atlas-executor` socket | `/run/atlas/executor.sock` | `atlas-core` only | Accepts signed approval records + payloads. Since 1.23.0 also `owner.dm` (`recipient_id`, `content`, `notice`) for a fixed notice or an auto-safe reply to the allowlisted owner DM only. The executor re-reads `/etc/atlas/discord-owner.json` and refuses any other recipient. |
| `atlas-audit` socket | `/run/atlas/audit.sock` | every Pi service that writes audit records | `actor` is taken from `SO_PEERCRED`, never from the record body. Operations: `append` (every client), `outcome_unknown` (`atlas-core` and `atlas-executor`), `status` (`atlas-core`: chain state from atlas-audit's own periodic verification, 24 h record and egress counts, last verify, checkpoint and egress-heartbeat times; counts and timestamps only, never record content), `heartbeat` (`atlas-egress`: kept in memory, never written). Any other operation, or a peer not listed for it, gets `FORBIDDEN` or `BAD_REQUEST`. |
| `atlas-egress` CONNECT proxy | one loopback port **per caller** (table below) | the caller named for that port | The port identifies the caller: nftables lets only that caller's `skuid` connect to it (TCP has no `SO_PEERCRED`). Per-caller hostname allowlist; SNI must equal the CONNECT host. |
| `atlas-egress` research API | `/run/atlas/egress-research.sock` | `atlas-research` only | Search and fetch, budgets and provenance enforced here (§2.13). |
| `atlas-fallback` inference | `/run/atlas/fallback.sock` | `atlas-core` only | |
| SearXNG | `127.0.0.1:8888` | `atlas-egress` only (enforced by nftables `skuid`) | JSON format on, limiter off (§2.13). |
| WireGuard `wg0` | UDP `51820` on both hosts | Pi ↔ desktop | Pi `10.77.0.1`, desktop `10.77.0.2`. |
| LM Studio API | `10.77.0.2:1234` | `atlas-core`, from `10.77.0.1` only | API token required (§2.8). |
| `atlas-hostd` | `10.77.0.2:8770` | `atlas-core`, from `10.77.0.1` only | See `hostd.v1.yaml`. |
| `atlas-hostd` helper | desktop `127.0.0.1:8771` | `atlas-hostd-helper` | Loopback only. |
| SSH | Pi `:22` | the home LAN (`LAN_CIDR`); only the admin's key can log in (the development Mac, §7.0) | Key-only; the key has a passphrase. Deploys use this path. |
| Mock event server (dev only) | `127.0.0.1:8765` | HUD dev server | Never deployed. |

**CONNECT proxy ports** (all on `127.0.0.1`, owned by `atlas-egress`):

| Port | Only this user may connect |
|---|---|
| 3131 | `atlas-google` |
| 3132 | `atlas-discord` |
| 3133 | `atlas-executor` |
| 3134 | `atlas-panels` |
| 3135 | `atlas-market` |
| 3136 | `atlas-search` |
| 3137 | `atlas-mcp` |
| 3138 | `atlas-health` |

Each service gets `HTTPS_PROXY=http://127.0.0.1:<its port>` in its unit, and nftables drops loopback connections to that port from any other `skuid`.

Unix sockets live in `/run/atlas/` (tmpfs), created by systemd socket units with mode `0660`, so only members of the socket's group can connect. Clients get membership per unit with `SupplementaryGroups=`, never with `usermod`.

| Socket | Group | Members |
|---|---|---|
| `core.sock` | `atlas-core-clients` | the `atlas-core` clients listed above |
| `audit.sock` | `atlas-audit-clients` | every Pi service that writes audit records (`atlas-search` is not a member: SearXNG writes none; PC-5) |
| `executor.sock` | `atlas-core` | `atlas-core` only |
| `fallback.sock` | `atlas-core` | `atlas-core` only |
| `egress-research.sock` | `atlas-research` | `atlas-research` only |
| `voice.sock` | `atlas-ui` | `atlas-ui` only |
| `market.sock` | `atlas-ui` | `atlas-ui` only |
| `google.sock` | `atlas-ui` | `atlas-ui` only |
| `mcp.sock` | `atlas-core` | `atlas-core` only |
| `health.sock` | `atlas-ui` | `atlas-ui` only |

A group named `atlas-<consumer>` is used only for a socket with exactly one client, and then contains only that user. Sockets with several clients get an `atlas-<service>-clients` group.

## 3. Internet egress allowlist (per caller)

nftables on the Pi: `output` policy **drop**. Only `meta skuid atlas-egress` may open TCP 443 (and 80 for research) to non-private addresses. Everything else gets loopback, the LAN resolver (DNS) and NTP, the WireGuard peer and the WoL broadcast only (§5.2).

Hostnames each caller may reach **through `atlas-egress`**:

| Caller | Mode | Allowed hosts | Status |
|---|---|---|---|
| `atlas-google` | CONNECT | `gmail.googleapis.com`, `oauth2.googleapis.com`, `www.googleapis.com` (Calendar API v3) | Initial; final set from Phase 4 packet capture |
| `atlas-discord` | CONNECT | `discord.com`, `gateway.discord.gg` | Initial; final set from Phase 4 capture |
| `atlas-executor` | CONNECT | `gmail.googleapis.com`, `oauth2.googleapis.com`, `discord.com` | Phase 6 |
| `atlas-panels` | CONNECT | `api.open-meteo.com` | Fixed URL template (§2.15) |
| `atlas-mcp` | CONNECT | `api.open-meteo.com`, `feeds.finance.yahoo.com` | Same Open-Meteo host as panels, for the ATLAS-owned weather tool; one fixed feed URL per ticker for approved news jobs (since 1.25.0) |
| `atlas-health` | CONNECT | `wbsapi.withings.net`, `api.ouraring.com`, `api.hevyapp.com` | Withings/Oura token exchange + daily summaries (browser consent off-Pi); Hevy personal API (read-only last workout) |
| `atlas-market` | CONNECT | `api.twelvedata.com` | Provider per D19; switching provider changes this row |
| `atlas-search` | CONNECT | `cse.google.com`, `en.wikipedia.org`, `search.brave.com`, `www.bing.com`, `www.google.com` | Phase 5 (ADR 0005: `brave`, `google cse`, `bing`, `wikipedia`) |
| `atlas-research` | research API | Any public host, subject to the denylist, provenance rules, budgets and the private-address block (§2.13) | Phase 5 |
| all other services | — | **none** | |

The OAuth consent flow itself (weekly re-authorization) runs in the user's browser, not through the Pi's egress. Only the code exchange (`oauth2.googleapis.com`) goes out through the proxy.

**Desktop:** LM Studio, llmster, `llama-server` and `atlas-hostd` are blocked outbound by Windows Defender Firewall program rules, except in user-triggered maintenance mode (§5.1).

## 4. Secrets (systemd-creds, one set per service)

Credential names are the `LoadCredentialEncrypted=` IDs. A service can read only its own.

| Service | Credentials |
|---|---|
| `atlas-core` | `lmstudio-api-token`, `approval-signing-key` (Ed25519 private; the public key is in `atlas-executor`'s config) |
| `atlas-ui` | `tls-key`, `device-token-key` (HMAC key for device tokens), `stepup-pin-hash` (Argon2id) |
| `atlas-audit` | `audit-checkpoint-key` (Ed25519 private), `audit-segment-master-key` (wraps per-segment data keys for crypto-shredding) |
| `atlas-google` | `google-oauth-client`, `google-read-refresh-token` (`gmail.readonly` + `calendar.readonly`) |
| `atlas-discord` | `discord-reader-bot-token` |
| `atlas-executor` | `google-oauth-client`, `google-send-refresh-token` (`gmail.send`), `discord-poster-bot-token` |
| `atlas-market` | `twelvedata-api-key`. The portfolio key is **not** a credential: it is derived from the passphrase and held in RAM only (D21). |
| `atlas-health` | `withings-oauth-client`, `withings-refresh-token`, `oura-oauth-client`, `oura-refresh-token`, `hevy-api-key` |
| `atlas-backup` | `backup-repo-password` (restic repository password; the owner keeps a paper copy offline) |
| `atlas-egress`, `atlas-voice`, `atlas-research`, `atlas-search`, `atlas-panels`, `atlas-mcp`, `atlas-fallback`, `atlas-kiosk` | none |

The WireGuard private key is owned by root (`systemd-networkd`), not by any ATLAS service. The nightly backup runs as `atlas-backup` from a timer and writes only to a USB drive that root (`atlas-backup-mount.service`) mounts at `/mnt/atlas-backup` for the length of the run (ADR 0002). Its repository password is a credential on the Pi plus a paper copy offline; it never enters a Claude Code session.

`atlas-ui`'s certificate is signed by the ATLAS local CA, which is created on the Pi and keeps **no private key**: the CA key signs the one server certificate and is then deleted, so a stolen card can't mint certificates that the owner's devices trust. Renewal makes a new CA and a new certificate, and each device trusts the new CA once. The CA's name constraints permit exactly those names. Adding or changing `PI_UI_NAME` is a renewal (`gen-ui-keys.sh --renew-tls`): a new CA, trusted once per device. The CA certificate and the server certificate are public and live in `/etc/atlas/tls/` (root-owned, world-readable); only the server key is a credential (`tls-key`).

## 5. Per-unit sandbox baseline

Every Pi unit starts from this baseline and relaxes only what it needs (documented in the unit file):

```ini
DynamicUser=no
User=atlas-<name>
NoNewPrivileges=yes
ProtectSystem=strict
ProtectHome=yes
PrivateTmp=yes
PrivateDevices=yes            # atlas-voice relaxes this for audio devices
ProtectKernelTunables=yes
ProtectKernelModules=yes
ProtectControlGroups=yes
RestrictNamespaces=yes
RestrictSUIDSGID=yes
LockPersonality=yes
MemoryDenyWriteExecute=yes    # relaxed for services that load ONNX/llama.cpp JITs, if measured necessary
SystemCallFilter=@system-service
SystemCallArchitectures=native
IPAddressDeny=any             # atlas-egress: IPAddressAllow=any; atlas-ui: LAN + loopback; see "Address-family relaxations"
RestrictAddressFamilies=AF_UNIX   # see "Address-family relaxations"
StateDirectory=atlas/<name>   # on the data partition, /var/lib/atlas/<name>
```

`atlas-research` adds `PrivateNetwork=yes`. `atlas-backup` adds `PrivateNetwork=yes` and `ReadWritePaths=/mnt/atlas-backup`; its `StateDirectory` holds only a one-line status file of the last run. `atlas-voice` and `atlas-fallback` set `MemoryMax=` from the §3.1 budgets.

**Address-family relaxations** (the only services that may have IP address families; tests pin this list):

| Service | Adds | `IPAddressAllow=` |
|---|---|---|
| `atlas-egress` | `AF_INET AF_INET6` | `any` |
| `atlas-ui` | `AF_INET AF_INET6` | LAN + loopback |
| `atlas-google`, `atlas-discord`, `atlas-executor`, `atlas-panels`, `atlas-mcp`, `atlas-health`, `atlas-market`, `atlas-search` | `AF_INET` | `localhost` (their `HTTPS_PROXY` port only; nftables enforces the port) |
| `atlas-core` | `AF_INET` | `localhost`, `10.77.0.2` (LM Studio, `atlas-hostd`), the LAN broadcast address (Wake-on-LAN) |
| `atlas-kiosk` | `AF_INET` | `localhost` (`https://127.0.0.1`) |

**Capabilities:** `atlas-audit` gets `CAP_LINUX_IMMUTABLE` (`chattr +a` on the active segment, `+i` when sealed); `atlas-ui` gets `CAP_NET_BIND_SERVICE`; `atlas-backup` gets `CAP_DAC_READ_SEARCH` (read every file it backs up, write none). No other service gets a capability.

## 6. Code location and releases (§7.0, Development environment)

- ATLAS code lives on the data partition as versioned releases: `/var/lib/atlas/releases/<version>/`, with `/var/lib/atlas/current` a symlink to the active one. Deploys don't need the read-only root turned off.
- Releases are owned by `root`, mode `0755`/`0644`, and are read-only to every service (`ProtectSystem=strict` already enforces this; only each service's `StateDirectory` is writable).
- A release holds `backend/`, `contracts/`, `deploy/`, `venv/<service>/` and `hud/`. `hud/` is the built HUD: static files built on the admin device from the committed `frontend/hud` (`npm ci --ignore-scripts`, `npm run build`), served read-only by `atlas-ui` from `/var/lib/atlas/current/hud`. There is no Node on the Pi. `atlas-release` accepts `hud/` like the other entries: regular files and directories only.
- Unit files start code through the symlink (`ExecStart=/var/lib/atlas/current/...`), never through a versioned path.
- A deploy copies a new release over SSH from the admin device, then switches the symlink and restarts units. Rollback switches the symlink back. Keep the last 3 releases.
- Reserved names under `/var/lib/atlas/`; no service may be named after them:
  - `releases`: the versioned releases;
  - `current`: symlink to the active release;
  - `previous`: symlink to the release `current` last replaced, for rollback;
  - `incoming`: upload staging for deploys, owned by the admin account;
  - `credentials`: `LoadCredentialEncrypted=` files, root-only, `credentials/<service>/<name>.cred`;
  - `logs`: persistent logs, written only by root. `logs/journal` is journald's store, bind-mounted at `/var/log/journal` and capped at 256 MB and 30 days (PLAN §2.7). No service gets write access; services log to stdout/stderr.
- Each service's runtime dependencies are installed into its release from a lock resolved for Linux `aarch64`, Python 3.13, with `--require-hashes`.
