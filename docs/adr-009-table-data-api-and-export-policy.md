# ADR 009 — Table Data API and Export Policy

**Status:** Accepted  
**Date:** 2026-12-01  
**Deciders:** Platform, Data Governance, and Security teams

---

## Context

Data Dictionary exposes catalog metadata (`tables`, `columns`, `lineage`, `search`) from the cached metadata plane. Delivering live table rows and full-result exports introduces different security, scaling, and compliance constraints:
- Row-level filters and column-level PII masks in Unity Catalog are evaluated at query time for the calling principal and cannot be safely emulated by the metadata sync principal.
- Synchronous REST requests cannot stream multi-megabyte datasets without exhausting API worker memory or hitting gateway timeouts.
- Metadata previews and API/MCP responses must remain strictly separated from live row extraction and must never log row values, tokens, or credentials.

## Decision

1. **Separate Table Data API service boundary**:
   - Table row queries (`POST /api/v1/tables/{catalog}/{schema}/{table}/query`) and asynchronous full-result exports (`POST /api/v1/exports`) live in a dedicated `table-data-api` service with independent scaling (`api` and `worker` deployments), independent OpenAPI versioning (`/openapi/v1.json`), and Azure APIM integration.
   - Human callers authenticate with Entra delegated tokens (with MFA Conditional Access enforcement) exchanged via OBO for query-time Unity Catalog execution; machine workloads authenticate via Entra managed/federated identities mapped to least-privilege UC principals.
2. **Metadata Preview vs. Export Policy**:
   - Within Data Dictionary, metadata-plane operations (`save_table_metadata`, `dd-api`, MCP tools) enforce `SELECT`/authorized table checks and cache isolation (`tuple(sorted(set(user.groups)))` + Redis cache epoch invalidation on writes).
   - Live row access and exports re-verify active UC grants on every paginated cursor request (HMAC-signed, caller-bound opaque cursors) and on every export status poll and artifact download, revoking downloads (`403`) if grants are withdrawn.
   - Audit records capture `event_id`, `correlation_id`, `actor_email`, `actor_role`, `action`, `resource`, `outcome`, and latency/volume metadata—never row payloads or bearer tokens.

## Consequences

- **Positive**: Metadata-plane sync credentials remain isolated from row data; UC row filters and column masks are enforced natively at query time; long-running exports do not block interactive metadata or portal traffic.
- **Negative**: Requires separate Entra app registration, APIM policy onboarding, and explicit dataset approval policies for exported tables.
