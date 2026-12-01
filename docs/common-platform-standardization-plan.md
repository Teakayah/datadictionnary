# Common Platform Standardization Plan

This document defines the unified architecture, shared runtime/UI packages, data write-behind topology, dependency baseline, CI/CD pipelines, and phased migration plan across all four applications (**Data Portal**, **Data Dictionary**, **Table Data API**, and **Internal Admin Console**).

---

## 1. Purpose & Core Architectural Principles

1. **Identity & Account Management — 100% Microsoft Entra ID via MSAL**
   - All human and workload identity management remains exclusively in **Microsoft Entra ID**. Zero local user accounts or passwords exist in any app.
   - **MSAL (`msal`) is mandatory** for browser OIDC Authorization Code + PKCE flows, silent token refresh, and Entra On-Behalf-Of (OBO) credential exchange, backed by a **Redis-persisted per-session `SerializableTokenCache`** (never a shared process singleton).
   - FastAPI services validate RS256 Entra ID Bearer tokens against JWKS (`asyncio.Lock` `kid`-miss refresh) using **`PyJWT[crypto]`** (replacing unmaintained `python-jose`), and query Microsoft Graph overage (`@odata.nextLink` restricted to `https://graph.microsoft.com/`) via `httpx`.

2. **Data Philosophy — SQL Data Warehouse = Source of Truth, Mandatory Redis = Shared Operational Layer, Read-Only DuckDB = Local Processing Cache**
   - **SQL Data Warehouse (Databricks / Unity Catalog)** is the durable system of record for all business, governance, branding, preference, comment, policy, and audit data.
   - **Read-Only DuckDB** provides fast local analytical querying, catalog search, lineage traversal, and SQL push-down RBAC joins inside every pod with **zero write-lock contention** (no shared writable DuckDB files across replicas).
   - **Mandatory Redis** (TLS + `--requirepass` + AOF persistence / managed Azure Cache for Redis) acts as the shared operational layer across all horizontally scaled replicas:
     - MSAL per-session token caches & user sessions
     - API/MCP response cache & `cache_epoch` invalidation
     - Rate limits, concurrency quotas, and `Idempotency-Key` deduplication
     - Table Data API async export job queue & job state
     - **Immediate write overlays** (with tombstone markers for deletes) + **`stream:pending_sync`** outbox
   - **Single Background Sync Worker (`replicas: 1`)** drains `stream:pending_sync` via a Redis Consumer Group (`XREADGROUP` → batched idempotent `MERGE INTO` / `DELETE` in the SQL Data Warehouse → `XACK` only after warehouse commit, with Dead-Letter Queue handling), publishes refreshed read-only DuckDB snapshots, and trims absorbed Redis overlays past the snapshot watermark.

3. **UI & API Standard — 100% Python 3.11**
   - **Streamlit** (`platform-ui`) is the single default UI framework across **Data Portal**, **Data Dictionary**, and **Internal Admin Console**.
   - **FastAPI** (`platform-core`) powers all HTTP/MCP APIs (`dataportal` keeps a Streamlit UI + thin FastAPI API matching `datadictionnary`'s `dd-app` + `dd-api` pattern; `table-data-api` stays pure FastAPI + async export worker).
   - Zero Node.js, npm, React, TypeScript, Vite, or custom JS transpilers in runtime or build pipelines.

4. **Packaging & CI/CD Standard**
   - Shared repository **`data-platform-common`** provides `platform-core`, `platform-ui`, `platform-constraints.txt`, the shared Helm library chart (`charts/platform-app`), and reusable GitHub Actions workflows.
   - All four app repositories remain independent Git repositories consuming `data-platform-common`, and duplicate raw `k8s/*.yaml` folders are removed in favor of thin per-app Helm `values.yaml` profiles.

---

## 2. Current State Audit (Why We Are Standardizing)

| Area | Current State Across the 4 Apps | Target Common Platform Standard |
|---|---|---|
| **UI Stack** | 3 setups: Streamlit (Dictionary), React/TS + Vite + offline Node bundler (Portal), offline Node bundler (Admin Console) | **Streamlit (`platform-ui`)** across all 3 UIs; zero Node.js/React/TS |
| **Storage & Write-Back** | Dictionary uses DuckDB + `pending_sync` + optional Postgres HA; Portal queues only 2 events without a drain worker; Table Data API & Admin Console use local SQLite with zero warehouse write-back | **Mandatory Redis** (write overlays + `stream:pending_sync` + sessions/cache/queues) + **RO DuckDB snapshots** + **SQL Data Warehouse** write-back & hydration for all durable tables |
| **Horizontal Scaling** | DuckDB single-writer forces `replicas: 1` on Portal/Dictionary; SQLite restricts Table Data API/Admin Console | **Horizontally scalable replicas (`HPA: 2..N`)** behind Load Balancer (cookie affinity for Streamlit WebSockets; round-robin for stateless FastAPI pods & export workers) |
| **Auth & Plumbing** | 4 separate copies of JWKS validation, `python-jose`, CORS/security headers, `X-Correlation-ID`, `X-Target-Environment`, `Idempotency-Key`, and `/api/v1/admin/*` | **`platform-core`** single tested implementation (`msal` + `PyJWT[crypto]` + `httpx`) |
| **Dependencies** | Drift across 4 `requirements*.txt` (`requests`, `python-jose`, `pydantic-settings`, `python-dotenv`, `streamlit-js-eval`, `streamlit-autorefresh`, dev bloat) | Single **`platform-constraints.txt`** on **Python 3.11** |
| **Kubernetes & CI/CD** | 4 independent Helm charts + 4 duplicate `k8s/` folders + 4 copies of CI/CD workflows | One shared **`charts/platform-app`** Helm library chart + reusable GitHub Actions; zero raw `k8s/` folders |

---

## 3. Architecture Diagrams

### 3.1 Horizontal Scaling & Load-Balancer Topology

```mermaid
flowchart TB
    LB["Load Balancer / HTTPS Ingress<br/>(Cookie affinity for Streamlit WebSockets;<br/>Round-robin for stateless FastAPI APIs)"]

    subgraph Scalable["Horizontally Scalable Replicas (HPA: 2..N)"]
        UI["Streamlit UI Pods<br/>(Portal · Dictionary · Admin Console)"]
        API["Stateless FastAPI Pods<br/>(Portal API · Dictionary API/MCP · Table Data API)"]
        ExpW["Table Data API Export Workers<br/>(HPA: 1..M)"]
    end

    subgraph Shared["Mandatory Shared Operational Layer"]
        Redis["Redis (TLS + --requirepass + AOF)<br/>Sessions/MSAL · Cache · Rate Limits<br/>Idempotency · Write Overlays<br/>Export Queue · stream:pending_sync"]
    end

    subgraph Single["Background Sync Plane (replicas: 1)"]
        Sync["Platform Sync Worker<br/>Drains stream:pending_sync to Warehouse<br/>Publishes fresh RO DuckDB snapshots"]
    end

    WH["SQL Data Warehouse<br/>(Databricks / Unity Catalog)<br/>Durable System of Record"]

    LB --> UI
    LB --> API
    UI --> Redis
    UI -. "Read-only local DuckDB snapshot" .-> UI
    API --> Redis
    API -. "Read-only local DuckDB snapshot" .-> API
    API --> WH
    ExpW --> Redis
    ExpW --> WH
    Sync --> Redis
    Sync --> WH
```

### 3.2 Write-Behind & Redis Read-Through Overlay Flow

```mermaid
sequenceDiagram
    actor User
    participant R1 as Any Replica 1 (UI or API)
    participant R2 as Any Replica 2 (UI or API)
    participant Red as Mandatory Redis (AOF + TLS)
    participant SW as Sync Worker (replicas: 1)
    participant WH as SQL Data Warehouse
    participant Snap as RO DuckDB Snapshot

    User->>R1: Post comment / pin preference / publish brand / approve access
    R1->>Red: Atomic pipeline: write overlay + tombstone + XADD stream:pending_sync + INCR cache_epoch
    R1-->>User: Immediate confirmation (~2 ms, warehouse not woken per click)
    User->>R2: Refresh or query from another replica behind Load Balancer
    R2->>Snap: Read baseline rows from local RO DuckDB
    R2->>Red: Read overlay & tombstones + cache_epoch
    R2-->>User: Merged view (overlay wins; deletes hidden immediately)
    SW->>Red: XREADGROUP stream:pending_sync (batched)
    SW->>WH: Idempotent MERGE INTO / DELETE in CATALOG_CACHE.SCHEMA_CACHE
    WH-->>SW: Commit confirmed
    SW->>Red: XACK (failures retry -> DLQ after max attempts)
    SW->>WH: Periodic snapshot pull
    SW->>Snap: Publish new RO DuckDB snapshot with watermark
    SW->>Red: Prune overlay entries older than snapshot watermark
```

---

## 4. Data Classification Matrix (All 4 Apps)

| Application | Durable Warehouse-Backed Tables (Redis Overlay + `stream:pending_sync` → SQL Warehouse → RO DuckDB Snapshot) | Ephemeral Operational State (Redis-Only, Never Written to Warehouse) |
|---|---|---|
| **Data Dictionary** | `table_metadata_overrides`, `business_name_overrides`, `table_business_name_overrides`, `comments`, `audit_log`, `user_preferences`, `pipeline_definitions`, `pipeline_runs`, `cms_posts`, `site_settings`, `notifications`, `search_analytics` | OIDC/MSAL browser sessions, CSRF tokens, API/MCP response cache (`cache_epoch`), Group OID cache, `idempotency_records` |
| **Data Portal** | `portal_workspaces`, `portal_dashboards`, `portal_permissions`, `portal_announcements`, `portal_preferences`, `access_requests`, `brand_profiles`, `brand_logos`, `user_settings`, `portal_events`, `admin_audit_log` | OIDC/MSAL browser sessions, CSRF tokens, short-lived `idempotency_records`, active brand cache |
| **Table Data API** | `dataset_policies`, `workload_registrations`, `quota_configs`, `export_jobs` (metadata/history), `audit_events` | Active query/export concurrency locks, rate-limit counters, in-flight export queue messages, `idempotency_records`, JWKS cache |
| **Admin Console** | `console_audit_log` | OIDC/MSAL browser sessions, CSRF tokens, cached `service_health_snapshots`, `idempotency_records` |

---

## 5. Standardization Across All 8 Platform Categories

### 5.1 Runtime & Dependency Standard
- **Single Runtime**: **Python 3.11** across `data-platform-common` and all 4 applications.
- **Single Lockfile**: `platform-constraints.txt` installed by all repos (`pip install -c platform-constraints.txt -r requirements.txt`).
- **Core Runtime Packages (Kept)**:
  - `fastapi`, `uvicorn[standard]`, `pydantic` (REST API & schemas)
  - `streamlit` (UI for Portal, Dictionary, Admin Console)
  - `duckdb` (read-only local snapshot processing)
  - `redis` (mandatory operational store, streams, sessions, cache, queues)
  - `httpx` (single HTTP client — sync & async)
  - `msal` + `PyJWT[crypto]` (Entra ID OIDC/OBO + RS256 JWKS validation)
  - `PyYAML` (environment, chart, and config parsing)
  - App-specific only where required: `mcp` + `pandas` (Dictionary API/MCP & tabular processing), `python-multipart` (Portal logo upload), `databricks-sql-connector` / `databricks-sdk` (Dictionary & Sync Worker warehouse execution; Statement Execution REST over `httpx` supported for `table-data-api`).
- **Dependencies Eliminated**:
  - Node.js, npm, React 18, TypeScript, Vite, `scripts/build_frontend.mjs`
  - `sqlite3` custom persistence stores (Table Data API & Admin Console)
  - `PostgresUserDataAdapter` / external PostgreSQL server dependency
  - `python-jose` (replaced by `PyJWT[crypto]`)
  - `requests` (replaced by `httpx`)
  - `pydantic-settings` and `python-dotenv` (replaced by `platform_core.config`)
  - `streamlit-js-eval` and `streamlit-autorefresh` (replaced by native Streamlit `st.fragment(run_every=...)` / standard patterns)
  - Optional dev tools (`locust`, `faker`, `python-pptx`) moved out of default `requirements-dev.txt` into dedicated optional extras (`requirements-load.txt` / `requirements-reports.txt`).

### 5.2 Backend, Auth & Cross-App Contracts (`platform-core`)
- `platform_core.auth`:
  - Fail-closed startup validation (`TENANT_ID`, `API_AUDIENCE` / `CLIENT_ID`, dev mock tokens strictly gated on `ENVIRONMENT=development` + `ENABLE_MOCK_AUTH=true`).
  - Mandatory **MSAL** with **Redis-backed per-session `SerializableTokenCache`** (strict `home_account_id` / `oid` lookup, sanitized `return_to` deep links, RP-initiated Entra logout).
  - **`PyJWT[crypto]`** RS256 JWKS validator (`asyncio.Lock` `kid`-miss refresh), Entra OBO (`urn:ietf:params:oauth:grant-type:jwt-bearer`), Graph overage (`@odata.nextLink` capped at 50 pages & restricted to `https://graph.microsoft.com/`, fail-closed without caching errors).
  - Unified RBAC (`operations_viewer`, `service_operator`, `brand_administrator`, `access_approver`, `api_steward`, `admin` superset) + dev mock persona registry.
- `platform_core.middleware` & `platform_core.admin`:
  - `SecurityHeadersMiddleware` (`nosniff`, `DENY`, `no-store`, strict CSP, production HSTS), strict CORS (`[]` outside `development`), `X-Correlation-ID` propagation, `X-Target-Environment` (`409` mismatch guard), `Idempotency-Key` Redis deduplication, and standardized `GET /api/v1/admin/status` + `GET /api/v1/admin/audit` (never logging secrets, tokens, or row values).
- `platform_core.http`: Shared `httpx` client factory with timeouts, correlation propagation, and `ASGITransport` injection for deterministic cross-app tests.

### 5.3 Frontend / UI, i18n & Theming (`platform-ui` on Streamlit)
- `platform_ui.tokens` & `platform_ui.theme`: Single editorial design system CSS, `System` / `Light` / `Dark` switcher persisted via Redis overlay, WCAG 2.1 AA `contrast_ratio` validator, Portal `GET /api/v1/brand/active` consumer with safe fallback, and `AIRGAPPED_MODE=true` local font CSS.
- `platform_ui.i18n`: Canonical `locale/{en,fr}.json` loader with `fr-CA` date/number formatting and built-in key parity verification.
- `platform_ui.chrome`: Shared accessible header (logo + localized alt text, nav, EN/FR toggle, theme toggle, role badge, sign-out), footer, sign-in view, confirmation modal, empty/denied/stale-status cards, and guarded single-observer JS helpers.

### 5.4 Data, Storage & Horizontal Scaling (`platform_core.redis`, `platform_core.db`, `platform_core.outbox`, `platform_core.sync`)
- **Mandatory Redis** (`REDIS_URL`, TLS, Secret password, AOF persistence) handles all cross-replica mutable overlays, `stream:pending_sync`, sessions/MSAL caches, rate limits, `Idempotency-Key`, and export queues.
- **Read-Only DuckDB** handles fast local SQL/search/RBAC joins per pod with zero write locks.
- **Cold-Warehouse Batching**: Sync Worker (`replicas: 1`) batches `stream:pending_sync` writes into `MERGE INTO` / `DELETE` statements so interactive clicks never wake an auto-suspended Databricks SQL warehouse on every user action.
- **Load Balancing**:
  - Streamlit UI Ingress enables sticky cookie sessions (`affinity: cookie`) for WebSocket stability; Redis-backed MSAL sessions allow seamless failover if a pod scales down or restarts.
  - FastAPI APIs & Table Data API export workers run fully stateless behind round-robin load balancing with independent HPAs.

### 5.5 Testing & Quality Standard
- Uniform `pytest` across `data-platform-common` and all 4 app repos.
- In-memory Redis test fake + temporary RO DuckDB fixtures for fast, hermetic unit and multi-replica overlay tests.
- `streamlit.testing.v1.AppTest` for deterministic UI route, i18n, and RBAC testing without Node builds or TCP port flakiness.
- Playwright + `axe-playwright-python` WCAG 2.1 AA browser checks across Light/Dark & EN/FR.
- Cross-app `httpx.ASGITransport` integration tests + Redis-outbox → SQL-warehouse → RO-DuckDB-rehydration round-trip tests + `check_openapi_compat.py`.

### 5.6 Security & CI/CD Pipelines
- Reusable GitHub Actions (`reusable-python-ci.yml`, `reusable-helm-cd.yml`) in `data-platform-common`:
  1. `ruff check`
  2. `bandit -r src -ll -q` (blocking)
  3. `pip-audit` against `platform-constraints.txt` (blocking)
  4. `pytest` (JUnit XML + coverage) & locale parity checks
  5. `helm lint --strict` & `values.schema.json` security invariants (rejects `enableMockAuth=true` in prod, enforces `replicas: 1` on `sync-worker`, enforces Redis TLS/auth)
  6. Multi-stage non-root Python 3.11 Docker build → **Trivy** scan → GHCR digest push → digest-pinned Helm deploy.

### 5.7 Packaging & Deployment (`charts/platform-app`)
- One shared Helm library chart (`charts/platform-app`) generating hardened `Deployment`, `Service`, `Ingress` (sticky cookie affinity toggle for Streamlit; private ingress/CIDR option for Admin Console), `NetworkPolicy`, `PDB`, `HPA` (for stateless API/UI/worker replicas), `PVC` (for RO DuckDB snapshots & Redis AOF), `ServiceAccount`, `ConfigMap`, and Secret refs (no `envFrom`).
- Remove all 4 duplicate `k8s/*.yaml` folders; keep only thin `Chart.yaml` + `values*.yaml` per app repo.
- Maintain unified `compose.full-platform.yml` with Redis AOF + all 4 apps + Sync Worker.

### 5.8 Documentation & Governance
- Centralize platform ADRs in `data-platform-common/docs/` (Entra/MSAL boundary, Redis write-behind + RO DuckDB + Warehouse SoT, Streamlit + `platform-ui` standardization, shared Helm library chart), keeping app-specific runbooks and `TODO.md` synced.

---

## 6. Phased 6-Phase Execution Plan

| Phase | Scope & Repository | Key Deliverables & Acceptance Criteria |
|---|---|---|
| **Phase 1** | **Create `data-platform-common`** | Build `platform-core` (MSAL + Redis session cache, `PyJWT[crypto]`, middleware, `httpx`, admin contracts, RO DuckDB manager, Redis overlay + `stream:pending_sync` + Sync Worker + DLQ), `platform-ui` (Streamlit theme/brand/i18n/chrome), `platform-constraints.txt`, `charts/platform-app`, and reusable CI/CD workflows; pass full unit + overlay/drain/rehydration tests. |
| **Phase 2** | **Standardize `table-data-api`** | Replace SQLite with Redis overlay/queue + `stream:pending_sync` + RO DuckDB snapshots for policies, workloads, quotas, export history, and audit; adopt `platform-core` auth/middleware/admin + `charts/platform-app` + reusable CI; drop `python-jose`, `pydantic-settings`, and raw `k8s/`. |
| **Phase 3** | **Standardize `admin-console`** | Rebuild UI in **Streamlit (`platform-ui`)**; replace SQLite with Redis + warehouse audit outbox; adopt `platform-core` MSAL/RBAC/dispatcher + `charts/platform-app` + reusable CI; drop Node/React/TS/`build_frontend.mjs`, `python-jose`, and raw `k8s/`. |
| **Phase 4** | **Standardize `dataportal`** | Rebuild UI in **Streamlit (`platform-ui`)** while keeping thin FastAPI API (`/api/v1/brand/*`, `/api/v1/admin/*`, `/health/*`); migrate all durable Portal tables onto Redis overlay + `stream:pending_sync` + RO DuckDB snapshots; adopt `platform-core` MSAL/auth + `charts/platform-app` + reusable CI; drop Node/React/TS/Vite/`build_frontend.mjs`, `python-jose`, and raw `k8s/`. |
| **Phase 5** | **Standardize `datadictionnary-joint-demo`** | Adopt `platform-core` + `platform-ui`; replace writable DuckDB & `PostgresUserDataAdapter` with Redis overlay + `stream:pending_sync` + RO DuckDB snapshots covering all durable tables; replace `requests` with `httpx` and `python-jose` with `PyJWT[crypto]`; adopt `charts/platform-app` + reusable CI; remove raw `k8s/`. |
| **Phase 6** | **End-to-End Verification & Docs** | Verify multi-replica load-balanced behavior, write → Redis overlay → instant cross-replica read → Sync Worker warehouse commit → RO DuckDB snapshot refresh → overlay trim, cross-app ASGI integration, `AppTest` + Playwright/axe WCAG 2.1 AA, OpenAPI compatibility, Helm schema checks, and updated runbooks/`TODO.md`. |
| **Phase 7** | **Independent Security & Testing Review** | Audit all 5 repositories (`feat/common-platform`) for zero legacy auth/storage/Node/raw-`k8s/` leftovers, verify Entra MSAL Redis session isolation, `PyJWT[crypto]` RS256 JWKS, SSRF/SQLi/RBAC/PII masking boundaries, run AST static security checks, close any test coverage gaps, and publish `docs/common-platform-security-testing-review.md`. |

---

## 7. Branching Strategy (`feat/common-platform` per Repo)

Every transitioned repository keeps its existing baseline branch (`main` or `demo/joint-deployment`) intact and executes all standardization work on a dedicated **`feat/common-platform`** branch:

| Repository | Baseline Branch (Untouched) | Transition Branch |
|---|---|---|
| `data-platform-common` | `main` | `feat/common-platform` |
| `table-data-api` | `main` | `feat/common-platform` |
| `admin-console` | `main` | `feat/common-platform` |
| `dataportal` | `demo/joint-deployment` | `feat/common-platform` |
| `datadictionnary-joint-demo` | `demo/joint-deployment` | `feat/common-platform` |
