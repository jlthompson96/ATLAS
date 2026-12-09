# Proposal: audit `credential_rotated` may name `hevy-api-key`

**Date:** 2026-12-09
**Target:** `contracts/audit-record.v1.schema.json` (MINOR: one new enum value that old consumers can ignore). Bump 1.3.0 → 1.4.0.
**Affected:** `atlas-health` (audit `auth` records), `backend/atlas/audit/record.py` (`SERVICE_CREDENTIALS`).
**Status:** Approved by the owner 2026-12-09; applied in audit-record.v1 1.4.0.

## Why

Proposal 2026-12-08-hevy-and-health-reauth gave `atlas-health` the credential `hevy-api-key`. It is in services.md 1.13.0 §4, and `deploy/systemd/atlas-health.service` loads it. The follow-up to the audit schema was missed: its `credential_rotated` subjects for `atlas-health` were never updated.

As a result, `test_audit_record.py::test_service_credentials_match_services_md` fails on `main`, because services.md lists five credentials and the audit table lists four. Rotating the Hevy key also can't be audited.

## Change (when applied)

1. `audit-record.v1.schema.json`, in the `atlas-health` branch of `auth.subject`: add `"hevy-api-key"` to the enum, and bump `x-atlas-schema-revision` to 1.4.0.
2. `backend/atlas/audit/record.py`: add `"hevy-api-key"` to `SERVICE_CREDENTIALS["atlas-health"]`.
3. Add a `CHANGELOG.md` row, and update the revision listed in `CLAUDE.md`.
