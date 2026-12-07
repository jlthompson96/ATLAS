# ADR 0005: SearXNG on the Pi is a native, hash-locked venv built from a pinned commit

- **Status:** Accepted 2026-12-04 (owner approved). **Applied on the Pi 2026-12-07:** `atlas-search` and `atlas-research` are `enable=yes` and active (interactive research live; overnight still open).
- **Date:** 2026-12-04
- **Decision record:** fills in "SearXNG self-hosted" (PLAN §2.13, option B, already chosen) for the Pi. It does not reopen that choice.
- **Contract change:** one, through a proposal. The engine hosts row of `contracts/services.md` §3 must list the hosts as literals.

## Context

Every research request made from the Pi HUD fails with "the research service (atlas-research) is not connected". In `services.conf`:
- `atlas-research` is `enable=no`, and nothing else is missing for it. Its code imports only the standard library, and `atlas-release` already builds it a bare venv.
- `atlas-search`, the private SearXNG, has never existed on the Pi. Its unit is a template, and its `ExecStart` points to `current/searxng/bin/searxng-run`. That path can never exist, because `atlas-release.sh` only accepts the top-level directories `backend contracts deploy hud wheels`.

Facts measured on 2026-12-04:
- **SearXNG publishes no wheel on PyPI.** Upstream installs it from a git checkout. The latest commit was `e734a72f5e87` (2026-12-04), and the Mac's container image is `2026.11.30+ac80ddb03`.
- **Dependencies.** Upstream's `requirements.txt` has 17 pins, 35 packages with their dependencies. All 35 have Linux `aarch64` CPython 3.13 binary wheels: `pip download --only-binary=:all: --platform manylinux2014_aarch64 --python-version 3.13`, 36 MB in total.
- **Compiled packages:** `lxml`, `pyyaml`, `msgspec`, `markupsafe`, `cffi`, `pydantic_core` and `curl_cffi`. `curl_cffi` has replaced `httpx` as SearXNG's HTTP client; it bundles a patched libcurl with BoringSSL.
- **Python.** The upstream container runs Python 3.14. The Pi runs 3.13. Upstream supports 3.10 and later, but check this in the VM.
- **Engines.** The home-IP bake-off of 2026-11-30 chose brave, google cse, bing and wikipedia (`deploy/searxng/settings.yml`). A re-run from the Mac on 2026-12-04 got 3/3 for brave, google cse and bing. Wikipedia was rate-limited at the time.

## Decision

1. **Install natively, in a per-service venv, like every other Pi service.**
   - `backend/requirements-search.lock` holds the 35 dependency pins plus `searxng==<version>`, each with its SHA-256. `relock-pi.sh` writes the dependency pins as it does for other services.
   - `atlas-release` builds `venv/atlas-search` from that lock with its existing code: `--require-hashes --only-binary=:all:`, offline.
   - `ExecStart=/var/lib/atlas/current/venv/atlas-search/bin/python -m searx.webapp`.
2. **The SearXNG wheel is built once per upgrade, in the ARM64 VM, from a pinned commit.**
   - The commit hash and the wheel's SHA-256 go in `deploy/searxng/PIN`. The wheel is pure Python (`py3-none-any`).
   - Build in the VM, not on the Mac, because a build runs upstream code. The VM also rebuilds to cross-check: both hashes must match.
   - `deploy.sh` copies this one local wheel into `wheels/atlas-search/` next to the downloaded ones. The lock checks its hash on the Pi, as for every wheel.
   - An upgrade is its own reviewed change: new commit, rebuilt wheel, relocked dependencies, and the bake-off re-run.
3. **Settings ship in the release.**
   - `deploy/searxng/settings.pi.yml` sits beside the Mac file, and `deploy.sh` adds it to the archive.
   - The unit sets `SEARXNG_SETTINGS_PATH=/var/lib/atlas/current/deploy/searxng/settings.pi.yml`.
   - Settings: bind `127.0.0.1:8888`; `search.formats` includes `json`; limiter off; no Redis or valkey; `outgoing.proxies: all://http://127.0.0.1:3136`; the engines from the bake-off as `keep_only`; image proxy off.
4. **Secret key without a credential.** atlas-search has no `systemd-creds` (services.md §4). An `ExecStartPre` creates `/var/lib/atlas/search/secret_key` once, with 32 random bytes and mode 0600, and the unit passes it as `SEARXNG_SECRET`. SearXNG uses the key only to sign preference cookies, and nobody but atlas-egress talks to this instance.
5. **Engine traffic goes only through the egress proxy.**
   - The `atlas-search` caller in `backend/atlas/egress/allowlist.json` lists the hostnames the enabled engines contact. Get them from the engine modules at the pinned commit, and confirm them in the VM: start with an empty allowlist and read the egress denials in the audit log.
   - Those hosts are added to the services.md §3 row through a proposal.
6. **Wikipedia stays fetchable as a source; the search engines don't.**
   - Today `integration_hosts()` denies research fetches to every caller's allowlisted host. That fits FI-11 ("Nothing ever fetches search engines directly") for brave, bing and google, but it would stop research from reading Wikipedia articles, a main source.
   - So `integration_hosts()` skips the `atlas-search` caller's Wikipedia hosts only (`*.wikipedia.org`). The UW-4 tests gain a case for it.
   - This touches the egress gateway, so it needs the reviewer agent.
7. **Order on the Pi.**
   - `atlas-search` goes to `enable=yes` only in the same release that ships its venv. Otherwise `atlas-release`'s health check rolls the deploy back.
   - `atlas-egress-research.socket` gets enabled by `provision-pi.sh` (today it enables only `<service>.socket`).
   - `atlas-egress.service` gets `ATLAS_SEARX_URL=http://127.0.0.1:8888` and `Wants=`/`After=` for that socket.

## Measured in the VM before the Pi window

- `MemoryDenyWriteExecute=yes` with curl_cffi and lxml loaded. Relax it only if a measurement shows it must be relaxed, and write down why.
- Resident memory of SearXNG after 20 searches, against PLAN §3.1's estimate of 300 MB.
- One search fans out to 4 engines. Check that this stays within the egress proxy's limit of 2 tunnels per second with a burst of 30 (`proxy.py`).
- The bake-off through the proxy.

## Alternatives considered

- **A container (rootless Podman, or the upstream image).** Rejected: it adds a container runtime to the Pi, and the image is unpinned at its Python layer. It also moves the sandbox away from the systemd baseline in services.md §5, which every other service uses.
- **Vendoring the SearXNG source tree into this repository.** Rejected: a large AGPL tree to review on every upgrade, when a pinned commit plus a wheel hash pins the same bytes.
- **Brave Search API (PLAN §2.13 option A).** Rejected in PLAN already: one external company sees every query, and the free tier became metered.

## Consequences

- One more hash-locked lockfile with 35 packages, and a native libcurl (curl_cffi) on the Pi.
- **Licence:** AGPL-3.0. ATLAS runs SearXNG unmodified, privately, and serves it to no one else. The AGPL's source-offer duty applies to modified versions offered to users over a network, so ATLAS owes nothing. If it ever patches SearXNG, keep the patch in this repository.
- **Writes:** about 36 MB of wheels to the microSD on the first deploy, then nothing until the lock changes; R1 reuses the venv.
- Research on the Pi then needs nothing from the Mac. The Mac dev server keeps its Docker SearXNG.
