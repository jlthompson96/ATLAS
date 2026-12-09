# Proposal: Drop atlas-search from audit writers (PC-5)

**Date:** 2026-12-08  
**Target:** `contracts/services.md` (PATCH).  
**Affected:** `atlas-search` unit, socket-group membership tests.  
**Status:** Approved by the owner via Forward Roadmap R5 (known-issues PC-5).

## Why

`atlas-search` is in `atlas-audit-clients` but SearXNG writes no audit records. A compromised parser could spend the audit budget under its actor. services.md and `test_socket_group_membership_is_exactly_the_permitted_clients` pin the membership.

## Change

- Remove `atlas-search` from the set of audit writers (unit: drop `SupplementaryGroups=atlas-audit-clients`; drop `Requires=atlas-audit.socket` if nothing else needs it).
- Clarify in services.md §2 / socket-group notes that search is not an audit client.
- Bump services.md PATCH → 1.13.1 (or fold into 1.13.0 if applied in the same release as Hevy).

## Out of scope

Changing who may call `audit.sock` beyond removing search.
