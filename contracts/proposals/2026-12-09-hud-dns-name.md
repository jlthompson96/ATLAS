# Proposal: an optional DNS name for the HUD

**Date:** 2026-12-09
**Target:** `contracts/services.md` §2 (the `atlas-ui` listener row) and §4 (the local CA paragraph). **Bump:** PATCH, 1.15.0 → 1.15.1 (wording; no listener, user, socket, port or credential changes).
**Affected:** `atlas-ui` (Origin list only), `gen-ui-keys.sh`, `provision-pi.sh`, `pi-verify.sh`, `docs/runbooks/ui-on-pi.md`.
**Status:** Approved by Joey on 2026-12-11 as proposed; applied as services.md 1.15.1. The owner asked for it on 2026-12-09 (the HUD as `atlas.home.<owner's domain>`, reached on the LAN and over the owner's home WireGuard VPN).

## What

1. **§2, `atlas-ui` row:** after "TLS from the ATLAS local CA", add: "The certificate names the Pi's LAN address, 127.0.0.1 and localhost, plus the optional `PI_UI_NAME` from the site file. With a name set, `https://<name>` is an allowed Origin too."
2. **§4, the CA paragraph:** add: "The CA's name constraints permit exactly those names. Adding or changing `PI_UI_NAME` is a renewal (`gen-ui-keys.sh --renew-tls`): a new CA, trusted once per device."

## Why

The 2026-11-23 proposal bound the certificate to the IP address because the Pi runs no mDNS. The owner now has a LAN resolver (AdGuard Home on the homelab) that can answer a name under their own domain with the Pi's address. The name needs:

- **no new service on the Pi.** It only changes the certificate's SAN, the CA's name constraints and one more `--origin` for atlas-ui. The Host check (DNS-rebinding defence) already accepts the netloc of any allowed Origin.
- **no public certificate.** TLS still ends on the Pi with the local CA, so the name never appears in Certificate Transparency logs, and no key leaves the Pi. A Traefik-terminated Let's Encrypt name was rejected for that reason, and because it would move TLS off the Pi.

## What does not change

- Listeners (127.0.0.1:443 and the Pi's LAN address :443), `IPAddressAllow`, nftables, egress allowlists and credentials.
- The CA still keeps no private key, and its name constraints still refuse any name the site file doesn't set.
- Without `PI_UI_NAME`, everything behaves exactly as today. `$ATLAS_UI_NAME_ARGS` expands to no arguments, the same pattern as `$ATLAS_CORE_ARGS`.

## Costs

- Device cookies are per origin (`__Host-atlas-device`), so each device pairs once more under the name. Pairing by IP keeps working.
- Each device trusts the renewed CA once.
