# Common Platform Standardization — Independent Security & Testing Review

**Date:** 2026-12-02  
**Branch:** `feat/common-platform` (all 5 repositories)  
**Reviewer Role:** `@sec-test-guardian` (Security & Testing Coverage Guardian)  
**Status:** Historical review of the baseline revisions below. Production security approval is pending for the release images and staging configuration. The [current deployment gates](joint-test-runbook.md#phase-47-deployment-gates) track the remaining evidence.

---

## 1. Executive Summary

This report documents the independent Phase 7 security audit, architectural boundary verification, static/AST scan, Helm schema validation, EN/FR locale parity audit, and pytest coverage gate across all five standardized Common Platform repositories:

| Repository | Audited Commit (`feat/common-platform`) | Pytest Gate | Line Coverage | Additional Checks |
| :--- | :--- | :--- | :--- | :--- |
| `data-platform-common` | `0988260` | **34 passed, 2 skipped** | **85%** (2,305 stmts, 347 miss) | Schema, AST, EN/FR parity PASS |
| `table-data-api` | `b6842a1` | **33 passed, 2 skipped** | **90%** (2,108 stmts, 208 miss) | `check_openapi_compat.py` **PASS** (19 paths vs `openapi/v1.json`), Schema, AST PASS |
| `admin-console` | `2c9e44d` | **45 passed, 2 skipped** | **87%** (2,111 stmts, 284 miss) | Includes **7/7** `tests/test_cross_app_integration.py`, Schema, AST, EN/FR (`191` keys) PASS |
| `dataportal` | `11b6abb` | **79 passed, 0 failed, 0 skipped** | **92%** (3,276 stmts, 276 miss) | Schema, AST, EN/FR (`406` keys) PASS |
| `datadictionnary-joint-demo` | `370b010` (pre-Phase 7 doc commit) | **1404 passed, 1 skipped** | **91%** (6,610 stmts, 578 miss) | `scripts/auto_ci.py` **PASS**, HTML docs sync clean, Schema, AST, EN/FR (`508` keys) PASS |

Across the full 5-repo platform, **1,595 tests passed**, **0 tests failed**, and **7 tests skipped** solely where optional local binaries (`helm` CLI / `redis-server` via `REDIS_SERVER_BIN`) were absent in the local environment.

---

## 2. Cross-Repo Static, AST, Dependency & Packaging Hygiene

Automated static and AST scans ran across all five repositories on `feat/common-platform`:

| Check | Scope | Result |
| :--- | :--- | :--- |
| Legacy/Banned Runtime Symbols | `python-jose`, `requests` (runtime imports), `sqlite3` runtime app stores, `PostgresUserDataAdapter` / `postgres_adapter`, `build_frontend.mjs` / `package.json` / `react-dom` / `node_modules`, `ALLOWED_ORIGINS=["*"]`, process-global MSAL caches | **0 hits** across all 5 repositories |
| Legacy Infrastructure Removal | Raw `k8s/` manifests and Node/React `frontend/` directories | **Absent (`False`)** across all 5 repositories |
| Python AST Security Scan | `eval`, `exec`, `pickle.load`/`loads`, unsafe `yaml.load`, `os.system`, `subprocess.*(..., shell=True)` across `packages/` and `src/` | **0 AST findings** across all 5 repositories |
| Helm Schema Validation | `values.schema.json` validated against `values.yaml` in `platform-app`, `table-data-api`, `admin-console`, `data-portal`, and `data-dictionary` | **VALID** in all 5 charts |
| EN/FR Locale Parity | `assert_locale_parity` across `platform-ui`, `admin-console`, `dataportal`, and `datadictionnary-joint-demo` | **PASS** in all 4 UI/locale suites |

*(Note: `datadictionnary-joint-demo/src/sync/daemon.py:38` retains only a docstring note referencing `python-dotenv` with zero runtime import.)*

---

## 3. Security Controls & Boundary Verification Matrix

### 3.1 Identity, Session Isolation & OIDC Hardening
- **Per-session MSAL Redis isolation & OIDC state (`platform-core`, `dataportal`, `datadictionnary-joint-demo`)**:
  - `BrowserAuth` (`platform_core/browser_auth.py`) and `RedisMSALSessionManager` (`datadictionnary-joint-demo/src/auth.py`) isolate MSAL token caches per session in Redis rather than process-global memory.
  - Authorization-code flows use PKCE, OIDC `nonce`, `__Host-` prefixed cookies in HTTPS deployments (or `secure=get_environment() != "development"` in `admin-console`), constant-time `hmac.compare_digest` state/nonce comparisons, and `sanitize_return_to` to block open redirects.
  - `dataportal` enforces CSRF verification (`403`) on `logout` and triggers `sign_out_current_user()` to revoke the Redis session state.
- **JWT Verification (`platform_core/auth.py`, app auth modules)**:
  - Exclusively uses `PyJWT` with `algorithms=["RS256"]`, validating `iss`, `aud`, `exp`, `tid`, and dynamic `kid` JWKS refresh (zero `python-jose`).
  - `table-data-api` (`src/auth.py`) enforces Entra Conditional Access `acrs` checks plus delegated OBO and workload federation (`TableData.Read`, `TableData.Admin`, `TableData.Workload.Read`).

### 3.2 SSRF, SQL Injection, Path Traversal & Audit Sanitization
- **Microsoft Graph Pagination SSRF (`platform_core`, `datadictionnary-joint-demo/src/auth_graph.py`)**:
  - `@odata.nextLink` values are strictly validated to begin with `https://graph.microsoft.com/`, capped at 50 pages, and fail closed without caching error responses.
- **Data Warehouse & Filter AST SQLi Defense (`platform_core/outbox.py`, `table-data-api`)**:
  - `DatabricksSQLWarehouseSink` validates table/column identifiers against `^[a-zA-Z_][a-zA-Z0-9_]*$` and uses parameterized `?` bindings.
  - `table-data-api` compiles row filters via a typed, parameterized filter AST (`compile_parameterized_where`) and rejects arbitrary expressions.
- **Table Data API Governance Boundaries (`table-data-api`)**:
  - Row filters and PII column masking (`mask_value`) are applied consistently alongside HMAC-SHA256 cursors (`src/cursors.py`) bound to caller identity, query signature, and expiry.
  - `PUT /api/v1/admin/grants` fails closed (`403`) outside dev+synthetic modes.
  - Export artifact reads enforce `_resolve_safe_artifact_path` directory containment (`src/exports.py`, `src/routers/exports.py`).
- **Dictionary `SELECT` vs `BROWSE` Preview Guard (`datadictionnary-joint-demo`)**:
  - Data preview (`src/ui/cards/detail.py`, `src/db/queries.py`) enforces `get_select_authorized_table_names` so users holding only `BROWSE` metadata visibility cannot preview row data without `SELECT` authorization.
- **Secret & Row Redaction (`platform_core/admin.py`, `admin-console`)**:
  - `sanitize_audit_details` strips secrets, bearer tokens, and raw row values from audit records.
  - `admin-console` UI surfaces sanitized error messages with zero raw `{exc}` tracebacks rendered in `st.error`.

### 3.3 Write-Behind Storage, Idempotency & Cross-App Isolation
- **Redis Write-Behind Overlay & RO DuckDB Snapshots**:
  - `WriteBehindStore` + `ReadOnlyDuckDBManager` + `PlatformSyncWorker` (`platform_core`) coordinate multi-replica overlay reads/writes, `stream:pending_sync` delivery, `XACK` PEL verification, DLQ replay (`retry_sync_job` in `datadictionnary-joint-demo/src/sync/write_behind_worker.py`), and `SnapshotOutOfDate` automatic reload (`admin_audit` in `dataportal` and `datadictionnary-joint-demo`).
- **Environment & Idempotency Guards (`platform_core`, `admin-console`, `dataportal`, `table-data-api`)**:
  - `admin-console` validates `X-Target-Environment` (`409` on mismatch against dynamic `_default_environment_name()`), enforces RBAC (`403`), and uses atomic Redis `nx=True` + `compare_and_set` (`IdempotencyGuard.execute` / `execute_idempotent_async`) returning `409` on conflicting idempotency payload reuse.

### 3.4 Helm Library Chart & Kubernetes Security Posture
- **Shared Library Chart (`data-platform-common/charts/platform-app`)**:
  - Enforces non-root containers, `capabilities.drop: ["ALL"]`, `readOnlyRootFilesystem: true`, `automountServiceAccountToken: false`, no `envFrom` secret dumps, `enableMockAuth=false` and `redis.tls.enabled=true` in staging/prod schemas, `redis.auth.enabled=true`, `redis.persistence.appendonly=true`, and `syncWorker.replicas: 1`.
  - Consumer charts enforce component-scoped NetworkPolicies (`denyIngress: true` on `sync-worker` pods; port-scoped `allowedIngressComponents` on internal APIs such as `admin-console-api:8010` reachable only from `ui` and `dataportal` `api:8000` mapped via `extraIngressPaths`), `ReadWriteMany` shared volumes where multi-replica access is required (`table-data-api`, `admin-console`), and `whitelist-source-range` on `datadictionnary-joint-demo` `api-ingress.yaml`.

---

## 4. Detailed Coverage Breakdown by Repository

### 4.1 `data-platform-common` (`0988260`) — **85% total** (34 passed, 2 skipped)
- **High-coverage security modules**: `browser_auth.py` (**100%**), `admin.py` (**98%**), `middleware.py` (**98%**), `config.py` (**97%**), `outbox.py` (**94%**), `theme.py` (**91%**), `preferences.py` (**89%**), `auth.py` (**88%**), `tokens.py` (**87%**), `i18n.py` (**85%**), `db.py` (**82%**), `http_client.py` (**80%**), `sync_worker.py` (**79%**), `redis_client.py` (**76%**), `chrome.py` (**74%**).
- **Skips**: `test_helm_and_workflows.py` (no local `helm` CLI), `test_live_redis.py` (`REDIS_SERVER_BIN` unset).

### 4.2 `table-data-api` (`b6842a1`) — **90% total** (33 passed, 2 skipped + OpenAPI compat PASS)
- **High-coverage security modules**: `routers/exports.py` (**100%**), `routers/tables.py` (**99%**), `main.py` (**97%**), `governance.py` (**95%**), `routers/management.py` (**95%**), `auth.py` (**90%**), `store.py` (**90%**), `routers/health.py` (**88%**), `config.py` (**87%**), `cursors.py` (**87%**), `exports.py` (**86%**), `warehouse.py` (**86%**), `worker.py` (**79%**).
- **Contract compatibility**: `scripts/check_openapi_compat.py` verified **19 paths** against `openapi/v1.json`.
- **Skips**: `test_phase2_runtime.py` (no local `redis-server` / `helm` CLI).

### 4.3 `admin-console` (`2c9e44d`) — **87% total** (45 passed, 2 skipped)
- **Cross-app & multi-replica E2E**: **7/7** passed in `tests/test_cross_app_integration.py` (Admin Console <-> Portal <-> Dictionary API <-> Table Data API over `httpx.ASGITransport` + full Replica 1 -> Replica 2 -> `PlatformSyncWorker` -> RO DuckDB snapshot rebuild -> fresh pod rehydration).
- **Module breakdown**: `correlation.py` (**100%**), `models.py` (**100%**), `routers/overview.py` (**100%**), `http_client.py` (**97%**), `main.py` (**97%**), `ui/overview.py` (**96%**), `routers/health.py` (**95%**), `worker.py` (**92%**), `platform_auth.py` (**91%**), `routers/actions.py` (**89%**), `routers/auth_router.py` (**88%**), `auth.py` (**87%**), `config.py` (**87%**), `store.py` (**87%**), `ui/client.py` (**86%**), `ui/governance.py` (**84%**), `services/aggregator.py` (**82%**), `services/dispatcher.py` (**82%**), `ui/audit.py` (**77%**), `ui/operations.py` (**76%**), `ui/branding.py` (**71%**).
- **Skips**: `test_phase3_runtime.py` (no local `redis-server` / `helm` CLI).

### 4.4 `dataportal` (`11b6abb`) — **92% total** (79 passed, 0 failed, 0 skipped)
- **Module breakdown**: `main.py` (**100%**), `models.py` (**100%**), `routers/health.py` (**100%**), `services/pbi_sync.py` (**100%**), `ui/assistant.py` (**100%**), `ui/i18n.py` (**100%**), `routers/portal.py` (**98%**), `routers/admin.py` (**96%**), `db.py` (**95%**), `platform_auth.py` (**95%**), `routers/auth_router.py` (**94%**), `services/analytics.py` (**94%**), `sync_worker.py` (**94%**), `ui/chrome.py` (**94%**), `routers/brand.py` (**93%**), `auth.py` (**91%**), `config.py` (**90%**), `services/branding.py` (**90%**), `services/demo_handoff.py` (**90%**), `services/dd_client.py` (**88%**), `ui/search.py` (**87%**), `services/admin_audit.py` (**86%**), `ui/admin.py` (**85%**), `ui/overview.py` (**85%**), `services/assistant.py` (**83%**), `ui/workspaces.py` (**82%**), `services/session_store.py` (**80%**), `ui/state.py` (**78%**).

### 4.5 `datadictionnary-joint-demo` (`370b010` baseline) — **91% total** (1404 passed, 1 skipped)
- **CI gate (`scripts/auto_ci.py`)**: **1404 passed, 1 skipped** (`test_optional_helm_lint_when_helm_installed` — no local `helm` CLI), `md_to_html.py` sync clean.
- **High-coverage core/security modules**: `api/main.py` (**100%**), `auth_graph.py` (**100%**), `mcp_server/server.py` (**100%**), `semantic.py` (**100%**), `sync/dr_resync.py` (**100%**), `i18n.py` (**99%**), `sync/push.py` (**99%**), `pipelines.py` (**98%**), `ui/header.py` (**98%**), `db/duckdb_adapter.py` (**97%**), `analytics.py` (**96%**), `config.py` (**95%**), `db/queries.py` (**93%**), `api/auth.py` (**92%**), `personalization.py` (**92%**), `api/routers/browser_auth.py` (**91%**), `platform_auth.py` (**90%**), `ui/cards/detail.py` (**90%**), `comments.py` (**89%**), `cms.py` (**88%**), `audit.py` (**86%**), `api/queries.py` (**85%**), `ui/css.py` (**84%**), `auth.py` (**83%**), `db/write_behind.py` (**83%**), `sync/write_behind_worker.py` (**81%**), `notifications.py` (**81%**), `api/routers/admin.py` (**80%**), `cache/redis_cache.py` (**76%**), `sync/daemon.py` (**75%**), `demo/handoff.py` (**23%**, synthetic demo helper).

---

## 5. Findings Caught & Resolved During Phases 1–6 Audits

All security boundaries and coverage issues surfaced during Phase 1–6 Guardian audits were resolved by repository owners and re-verified on `feat/common-platform`:
1. **`table-data-api`**: Locked `PUT /api/v1/admin/grants` behind dev+synthetic guard (`403` fail-closed), enforced `_resolve_safe_artifact_path` export traversal containment, removed placeholder IDs and enforced `REQUIRE_MFA_AMR: "true"` in prod Helm `values.yaml`, and switched shared export PVC to `ReadWriteMany`.
2. **`admin-console`**: Replaced `IdempotencyGuard` / Redis writes with atomic `nx=True` + `compare_and_set`, fixed cookie `secure` flag and dynamic `_default_environment_name()`, scrubbed raw exception text (`{exc}`) from `st.error` UI output, scoped `$api` NetworkPolicy (`allowedIngressComponents: ["ui"]`) and `sync-worker` (`denyIngress: true`), corrected `ADMIN_CONSOLE_API_URL`, and added `ReadWriteMany`.
3. **`dataportal`**: Added CSRF validation (`403`) + `sign_out_current_user()` Redis session revocation on logout, fixed `SnapshotOutOfDate` auto-reload on `list_admin_audit`, scoped `api` NetworkPolicy port `8000` + `/api` `extraIngressPaths`, and added tests raising suite coverage to **92%**.
4. **`datadictionnary-joint-demo`**: Fixed `SnapshotOutOfDate` audit reload consistency, added DLQ replay coverage in `retry_sync_job`, enforced `sync-worker` `denyIngress: true` and `api-ingress.yaml` CIDR `whitelist-source-range`, and verified constant-time OIDC checks and `SELECT`-vs-`BROWSE` preview isolation.

---

## 6. Remaining Environment & Live-Cloud Verification Caveats

The following checks could not be executed in the local sandbox and must complete in CI / staging before production cutover (tracked under *Remaining live-cloud staging sign-off* in [`TODO.md`](../TODO.md)):
1. **Local CLI/Binary Skips**: `helm` (`helm lint` / `helm template`) and `redis-server` (`REDIS_SERVER_BIN` AOF restart persistence tests) were unavailable locally, producing the 7 skipped tests noted above.
2. **SAST / Dependency Scanners**: `ruff`, `bandit`, and blocking `pip-audit` are configured in the reusable GitHub Actions workflow (`.github/workflows/ci.yml`) rather than installed in the local `.venv311` interpreter.
3. **Live-Cloud Infrastructure Sign-Off**:
   - Entra ID tenant app registrations, MFA Conditional Access policies, and live OIDC/OBO token exchanges.
   - Live Databricks SQL warehouse execution with Unity Catalog row filters and column masks.
   - Live Azure APIM gateway import (`openapi-import.yaml` + `policy-table-data-api.xml`) and Developer Portal sign-in.
   - Live Kubernetes cluster rollout (`helm install` / `upgrade` / `rollback`), Redis HA failover, and digest-pinned image verification.

---

## 7. Follow-Up December 2026 Vulnerability Scan & Hardening Addendum

An updated five-repository security audit and remediation pass was completed on `2026-12-14` on `feat/common-platform`. See [December 2026 Vulnerability Scan & Remediation Report](security/vulnerability-scan-and-remediation-2026-12.md) for the full High/Medium/Low finding register, regression test additions, and remaining CI operational follow-ups (external GitHub Action SHA pinning and connected PyPI `pip-audit --strict`).
