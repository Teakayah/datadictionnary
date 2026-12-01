# ADR 010 — Admin Console and Brand Governance

**Status:** Accepted  
**Date:** 2026-12-01  
**Deciders:** Platform, UX, and Operations teams

---

## Context

Data Portal, Data Dictionary, and Table Data API each manage domain-specific operational state (sync jobs, group caches, dataset policies, brand profiles). Previously, administrative actions lacked a uniform cross-service RBAC contract, environment-mismatch guard, idempotency contract, and correlated audit feed.

## Decision

1. **Scoped Admin Roles**:
   - Standardize five roles across services: `operations_viewer`, `service_operator`, `brand_administrator`, `access_approver`, and `admin` (backward-compatible superset).
   - Roles are extracted from validated Entra JWT `roles` claims plus configured `ADMIN_GROUPS` (and mapped dev sentinel tokens `mock-ops-viewer`, `mock-service-operator`, `mock-brand-admin`, `mock-access-approver`, `mock-admin` exclusively when `ENVIRONMENT=development` and `ENABLE_MOCK_AUTH=true`).
2. **Cross-Service Admin Contract (`/api/v1/admin/*`)**:
   - `GET /api/v1/admin/status` and `GET /api/v1/admin/audit` require `operations_viewer` or higher and return standardized payloads including `service`, `environment`, `status`, `checked_at`, `last_successful_sync_at`, `last_failure`, and `diagnostics_url`.
   - Mutating operations on Data Dictionary (`POST /api/v1/admin/sync/trigger`, `POST /api/v1/admin/sync/retry/{job_id}`, `POST /api/v1/admin/groups-cache/flush`) require `service_operator` or `admin`.
   - **Headers**:
     - `X-Correlation-ID` is accepted (or generated as UUID), echoed in every response header, and persisted on every audit event.
     - `X-Target-Environment` is optional on reads and **required** on mutating actions (`400` if omitted, `409 Conflict` if `!= ENVIRONMENT`).
     - `Idempotency-Key` is supported on mutating actions so retries with the same `(key, actor, action)` return the cached response without re-executing side effects.
3. **Brand Governance**:
   - Data Portal owns the versioned brand profile (`GET /api/v1/brand/active` returning `{version, company_name, logo_url, logo_alt_en, logo_alt_fr, default_theme_mode, light_tokens, dark_tokens, published_by, published_at}`), managed by `brand_administrator` and consumed by Data Dictionary and Admin Console.

## Consequences

- **Positive**: Least-privilege separation between read-only operators, sync operators, brand admins, and access approvers; cross-environment click mistakes blocked with `HTTP 409`; end-to-end correlation across Admin Console and backing services.
- **Negative**: Each service must maintain its scoped `/api/v1/admin/*` router and sanitize audit details so secrets/row data are never surfaced.
