# Security Policy

## Supported Versions

| Version | Supported |
|---|---|
| `main` / `0.1.x` | Yes |

## Reporting a Vulnerability

Please **do not** open a public GitHub issue for security vulnerabilities.

Instead, report security issues privately through your organization's security contact or via the repository's private security advisory channel (GitHub **Security → Advisories → Report a vulnerability**). Include:

- A description of the issue and affected component (`dd-app`, `dd-api`, `mcp`, `dd-sync-worker`, or Kubernetes manifests).
- Steps to reproduce or a minimal proof of concept.
- Potential impact (e.g., authorization bypass, injection, token validation, secret exposure).

We aim to acknowledge reports within 2 business days and provide remediation guidance or a patch as quickly as possible.

## Security Architecture Summary

- **Push-down RBAC & UC Reconciliation**: Every catalog query joins `permissions_cache` inside the SQL engine filtered by the caller's Microsoft Entra ID groups (`SELECT_ALL_USERS` sentinel for public tables, gated behind `ALLOW_UC_ACCOUNT_USERS_GRANT=false` during sync). `scripts/sync_metadata.py` reconciles inherited catalog/schema/table privileges (`USE CATALOG`, `USE SCHEMA`, `SELECT`, `BROWSE`) and maps UC principals to Entra OIDs via `principal_mappings`.
- **Per-Session MSAL Isolation (`src/auth.py`)**: Streamlit sessions each maintain an isolated `msal.SerializableTokenCache` in `st.session_state["_msal_token_cache"]`. Silent token refresh matches accounts strictly by `home_account_id` or `oid` (no `accounts[0]` fallback), busts the OID Graph cache, and re-resolves group memberships.
- **API & MCP Authentication (`src/api/auth.py`)**: `dd-api` requires Microsoft Entra ID Bearer JWTs validated with pinned `RS256`, `asyncio.Lock`-guarded JWKS caching with single-retry `kid` rotation, and OAuth2 On-Behalf-Of (`urn:ietf:params:oauth:grant-type:jwt-bearer`) for Graph groups overage (never forwarding API-audience JWTs to Graph, never caching errors). MCP authentication is enforced in dedicated ASGI middleware (`_MCPAuthMiddleware`) independent of FastAPI dependency injection.
- **Scoped Admin RBAC (`src/api/routers/admin.py`)**: Admin endpoints enforce `operations_viewer`, `service_operator`, `brand_administrator`, `access_approver`, or `admin` roles, require `X-Target-Environment` (`HTTP 409` on mismatch) and `Idempotency-Key` on mutations, echo `X-Correlation-ID`, and sanitize audit payloads.
- **Metadata Write & External URL Hardening**: `save_table_metadata()` (`src/audit.py`) verifies table-level access (`get_authorized_table_names`) for non-admins and bumps the Redis cache epoch (`bump_cache_epoch()`). Graph pagination (`src/auth_graph.py`, `src/api/auth.py`) enforces `https://graph.microsoft.com/` origin checks, and pipeline callers (`src/pipelines.py`) validate and URL-encode all ADF/ADO path segments.
- **CORS, Redis Auth/TLS & Mock Auth Guard**: `ALLOWED_ORIGINS` defaults to `[]` outside `ENVIRONMENT=development`. Redis enforces `--requirepass` from Secret (`REDIS_PASSWORD`) with optional TLS (`REDIS_TLS_CA_FILE`). `app.py` refuses to start if `ENABLE_MOCK_AUTH=true` is set outside `ENVIRONMENT=development`.
- **CI Security Gates**: `.github/workflows/ci.yml` enforces blocking `pip-audit --desc` and `bandit -r src -ll -q` SAST checks, with transitive floors pinned in `constraints.txt`. See [`docs/security/ITSG-33-dependency-security-review.md`](docs/security/ITSG-33-dependency-security-review.md) for the full dependency security assessment.
