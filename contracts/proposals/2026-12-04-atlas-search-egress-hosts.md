# Proposal: `atlas-search` egress allowlist hosts in `contracts/services.md`

**Date:** 2026-12-04
**Targets:** `contracts/services.md` (§3)
**Bump:** PATCH (`1.9.0` → `1.9.1`)
**Status:** Approved 2026-12-04 (ADR 0005 approved by the owner)

## Motivation

`contracts/services.md` §3 currently leaves the `atlas-search` CONNECT allowlist as prose ("Enabled SearXNG engine hosts only (3–5 engines + Wikipedia)"). `backend/tests/test_egress_config.py` requires `backend/atlas/egress/allowlist.json` to match the literal hostnames in `contracts/services.md` §3.

ADR 0005 fixes the four measured engines for the Pi (`brave`, `google cse`, `bing`, `wikipedia`) at pinned SearXNG commit `e734a72f5e87de5ab424006fb40b745c93dc9bbe`. Inspecting those engine modules and running SearXNG through `atlas-egress`'s CONNECT proxy in the ARM64 VM confirmed the exact five hostnames contacted at runtime:

- `brave`: `search.brave.com`
- `google cse`: `www.google.com` (`_cse_token()` fetches `/cse/cse.js`), `cse.google.com` (`element/v1`)
- `bing`: `www.bing.com`
- `wikipedia`: `en.wikipedia.org` (`default_lang: "en"`, REST summary API)

## Proposed Change

In `contracts/services.md` §3, replace the `atlas-search` `Allowed hosts` cell with the five literal hostnames:

- `cse.google.com`
- `en.wikipedia.org`
- `search.brave.com`
- `www.bing.com`
- `www.google.com`

## Security Properties Preserved

- `atlas-search` continues to send all outbound traffic through `atlas-egress` port 3136 (loopback-only, SNI-checked, ECH-refused, no IP literals).
- `atlas-egress`'s `integration_hosts()` exempts only `atlas-search`'s `*.wikipedia.org` host (`en.wikipedia.org`) so `atlas-research` can still fetch Wikipedia articles as sources, while keeping `search.brave.com`, `www.bing.com`, `www.google.com`, and `cse.google.com` on the research denylist (FI-11).
