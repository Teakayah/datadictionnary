# Engineering TODO

Living backlog from the senior-developer audit (2026-05-07). Each item is
self-contained — pick any one and ask Claude to implement it.

Status legend: `[ ]` open · `[~]` in progress · `[x]` done

---

## Next steps & Release Status

### Shared client experience

Data Dictionary, Data Portal, Admin Console and Table Data API share one
product standard. Clients should experience a fast, lightweight, easy to use,
convenient and useful platform. Apply these expectations to feature design,
implementation, and regression reviews.

| Expectation | Acceptance criteria |
| --- | --- |
| Fast | Prepare shared dependencies and connections before readiness. Measure first-visit and repeat journeys on the agreed client environment. Use the existing search targets of 500 ms to visible input, 250 ms to first results, and 150 ms to subsequent results at p95. Establish equivalent budgets for Overview, monitoring, navigation and API operations. |
| Lightweight | Fetch and render only the information needed for the current task. Bound results and use pagination, on-demand detail, and partial refreshes. Track transferred bytes, memory, CPU and service calls as well as latency. |
| Easy to use | Keep navigation, terminology, branding, accessibility and English/French behavior consistent through shared platform components. Use recognizable controls, clear loading and error states, and keyboard-accessible workflows. |
| Convenient | Preserve deep links, shared sign-in and theme preferences across apps. Make common actions easy to find and complete. Keep context intact during refreshes and avoid unnecessary prompts. |
| Useful | Prioritize the information and actions relevant to the user's role. Give clear catalog definitions and previews, actionable diagnostics for operators, and predictable API documentation and onboarding for developers. |
| Secure and reliable | Keep authorization current, communications encrypted, and deployment suitable for the internal network. Allow performance improvements only when permission isolation, data freshness and auditability remain intact. |

**Next work in priority order**

1. Finish the first-visit and landing-page optimizations for Portal and
   Dictionary, including the compact Overview catalog request below.
2. Apply the launch trace and resource measurements to Admin Console and the
   Table Data API developer experience.
3. Exercise common client journeys rather than isolated widgets. Include
   sign-in and navigation between applications, search to preview, favorites,
   API onboarding and operator diagnosis in English and French.
4. Compare performance at realistic catalog sizes and concurrency on a stable
   runner. After agreeing on baselines, use regression checks to protect the
   shared experience.

### Search performance across Data Dictionary and Data Portal

- [ ] **Dictionary repeat searches** — Profile the cost of rechecking permissions and ranking on repeated terms. In a local 2,400-table Chromium run, alternating two terms took a median 98 ms after fragment adoption versus 84 ms before. Investigate reusing rankings only when the current authorized set, catalog generation and metadata revisions still match. Require a regression test for access revoked between identical searches.
- [x] **Incremental autocomplete** — Replace Dictionary’s full list of authorized table names with bounded, permission-filtered suggestions as the user types. Preserve free-text search, keyboard selection and direct links. Test duplicate names, persona changes and revoked access. Keep Dictionary as the search authority for Portal.
- [x] **Partial page refresh and lazy loading** — Isolate Dictionary filters, bookmarks and comments, Portal favorites, workspace and admin controls, and Admin Console monitoring. Load lineage and related tables on demand. Recheck session context before partial refreshes.
- [x] **Workspace authorization cost** — Check the deduplicated table names linked from visible dashboards in batches of up to 100. Reevaluate current catalog grants and hide links if Dictionary is unavailable.
- [x] **Search observability and CI** — Record separate suggestion and submitted search latencies with a five-sample joint Chromium benchmark. Publish browser timings and aggregate service events in the joint deployment artifact.
- [x] **Shared Python startup preparation** — Preload page definitions, role-neutral UI assets, storage handles and API schemas before accepting traffic. Warm the versioned public brand-response cache in Redis. Continue client-specific authorization and rendering per session.
- [ ] **Portal launch overview** — Replace the full authorized catalog fetch on Overview with a compact server-side count and authorized summaries for visible links, pins, recents, and the reference shelf. Measure first-visit and repeat render at 50,000 tables. Verify access revocation and shelf parity.
- [ ] **Search performance budgets in CI** — Collect a baseline on a stable runner before enforcing p95 thresholds. Compare query plans before adding indexes.
- [~] **Catalog scale tests** — Paired Finance browser runs passed search and pagination checks at 2,400, 10,000 and 50,000 tables. Still measure Admin, time pagination, record memory use and verify expected result sets for each persona.
- [ ] **Windows VM deployment check** — Rebuild the joint Docker demo from both checkouts on a clean VM. Run `python scripts/performance/search_browser.py --check` from Dictionary before visiting Overview, then repeat on warm services. Record hardware, image revisions, startup time and browser timings. Target under 500 ms for input visibility, 250 ms for first results and 150 ms for subsequent results.

### Table Data API Publishing, Catalog Entra ID Permissions, Daily Query Cache & Admin Console Rework

End-to-end redesign of Table Data API publishing, catalog-driven Entra ID authorization, daily refresh query caching with Blue/Green pre-warming, and the unified Admin Console `02 Data APIs` hub across `data-platform-common`, `datadictionnary`, `table-data-api`, and `admin-console`.

- [x] **Phase 1 — Foundation, Bug Fixes, Catalog Entra ID Sync & Policy Schema**
  Verified across all 4 repos: `data-platform-common` (`59 passed, 2 skipped`), `datadictionnary` (`59 passed` across API/admin suites), `table-data-api` (`46 passed, 3 skipped` + OpenAPI compatibility PASSED for 19 paths), `admin-console` (`56 passed, 3 skipped`).
  - [x] **`admin-console` bug fixes & BFF proxies:**
    - [x] Fix `None.None.None` dataset policy rendering in `src/ui/governance.py` by reading `catalog_name`, `schema_name`, `table_name`, and `approval_status` from `DatasetPolicyResponse`.
    - [x] Fix Developer Onboarding bar and missing Swagger button in `src/ui/governance.py` to support live `swagger_ui_url` and `entra_auth.{delegated_scope, workload_app_role}` alongside the fallback payload in `src/routers/actions_governance.py`.
    - [x] Add `PUT /api/v1/console/table-api/datasets/{dataset_id}` partial-update proxy in `src/routers/actions_governance.py`, forward `scope` on `GET/PUT /api/v1/console/table-api/quotas`, and add Data Dictionary catalog/permissions read proxies (`GET /api/v1/console/dictionary/tables` and `GET /api/v1/console/dictionary/tables/{catalog}/{schema}/{table}/permissions`).
  - [x] **`data-platform-common` shared Entra ID groups resolver:**
    - [x] Extract `resolve_entra_groups` (inline JWT `groups` claim + `_claim_names.groups` → Microsoft Graph OBO / client-credentials `getMemberObjects` with `@odata.nextLink` origin validation, pagination cap, Redis caching, and fail-closed `[]` fallback) and a shared Redis group-cache invalidation helper into `platform_core.auth`.
  - [x] **`datadictionnary` catalog metadata & `SELECT`-permissions admin endpoints:**
    - [x] Add scoped admin endpoints `GET /api/v1/admin/catalog/tables` and `GET /api/v1/admin/catalog/tables/{catalog}/{schema}/{table}/permissions` returning metadata (`description`, `steward_email`, `domain`, `dq_score`, columns with types & PII hints) and strictly `SELECT` / `ALL PRIVILEGES` / `ALL_PRIVILEGES` principals from `permissions_cache` (plus separate `browse_only_principals` count/info for UI transparency, supporting both demo mode and DuckDB/UC cache).
  - [x] **`table-data-api` schema extensions & fail-closed Entra ID enforcement:**
    - [x] Extend `DatasetPolicyCreateRequest`, `DatasetPolicyUpdateRequest`, `DatasetPolicyResponse` (`src/schemas/management.py`) and store (`src/store_governance.py`, `src/store.py`, `src/store_seed.py`) with Entra ID permission fields (`permission_mode: catalog_sync | catalog_subset`, `allowed_entra_groups`, `permissions_synced_at`) and cache/warmup fields (`cache_enabled`, `cache_ttl_seconds`, `cache_scope: caller_private | group_shared`, `stale_while_revalidate_seconds`, `cache_max_entry_bytes`, `warmup_enabled`, `warmup_max_pages`, `warmup_queries`, `auto_warm_top_n`).
    - [x] Align validation bounds across `DatasetPolicyCreateRequest`, `DatasetPolicyUpdateRequest`, and `admin-console` `DatasetPolicyPayload` (`description`, `steward_email`, consistent `max_page_size`, `>= 0` export limits).
    - [x] Extract `groups: tuple[str, ...]` onto `CallerIdentity` in `src/auth.py` (inline JWT + shared Graph overage resolver + realistic groups on `_MOCK_CALLERS`).
    - [x] Enforce fail-closed Entra ID group intersection (`caller.groups ∩ policy.allowed_entra_groups` or `SELECT_ALL_USERS`, empty `allowed_entra_groups` always denied) in `GET /api/v1/tables` (discovery filtering) and `GovernanceService.resolve_and_authorize_dataset` (before OBO/warehouse execution for `/query` and `/exports`, retaining Databricks OBO + UC RLS/masking as defense-in-depth).

- [x] **Phase 2 — Permission-Safe Query Cache, Daily Atomic Pre-Warming & Cache Telemetry (`table-data-api`)**
  Verified in `table-data-api` (`50 passed, 3 skipped` + OpenAPI compatibility PASSED for 23 paths) and `admin-console` (`56 passed, 3 skipped`):
  - [x] Implement Redis query-result cache (`src/query_cache.py`) keyed by `(dataset_id, active_epoch, scope_key, query_fingerprint, offset)`:
    - [x] Default `caller_private` for `restricted` / `confidential` datasets; key `group_shared` by matched Entra `SELECT` group hash.
    - [x] Enforce **mandatory automatic downgrade to `caller_private`** whenever `applied_row_filters` or `masked_columns` are non-empty so RLS/masking can never leak across callers.
    - [x] Enforce `cache_max_entry_bytes` (`X-Cache: BYPASS`), optional `stale_while_revalidate_seconds` (`X-Cache: STALE` + async background refresh), single-flight stampede coalescing (N concurrent misses → 1 SQL Warehouse query), signed cursor compatibility, `X-Cache` / `X-Cache-Age` / `X-Cache-TTL` response headers, and `cache_status` (`hit_warmed` | `hit_ondemand` | `miss` | `stale` | `bypass`) in audit events.
  - [x] Implement daily-refresh **Blue/Green staged-epoch atomic pre-warming**:
    - [x] Support `active_epoch` + `staging_epoch` with 24–26h TTL overlap buffer and automatic epoch bump on dataset policy, revocation, or permission sync changes.
    - [x] Support pinned warmup queries (`warmup_max_pages` + typed `FilterCondition` presets) and opt-in bounded Top-N hot query shape tracking (normalized `(columns, filters, page_size)` shapes only — zero row data or PII).
    - [x] Expose `POST /api/v1/admin/cache/refresh`, `POST /api/v1/admin/datasets/{dataset_id}/cache/warm`, `POST /api/v1/admin/datasets/{dataset_id}/cache/invalidate`, and `GET /api/v1/admin/datasets/{dataset_id}/cache/hot-queries`.
    - [x] Wire background warmup runner and progress/heartbeats into `src/worker.py`, including an RLS guard blocking shared pre-warming on `caller_private` / RLS-filtered datasets.
  - [x] Extend `src/monitoring.py` and `GET /api/v1/admin/status` with per-dataset and global cache telemetry:
    - [x] Track hit rate (%), `hit_warmed` vs. `hit_ondemand` vs. `miss` / `stale` / `bypass` / `coalesced` counts, Hit p95 vs. Miss p95 latency, warehouse queries avoided, estimated cache footprint, warmup coverage (%), and last daily refresh status.
    - [x] Add `cache_hit_rate_low`, `cache_backend_bypass`, and `warmup_failed` alerts to `evaluate_alerts` and Admin Console browser notifications.

- [x] **Phase 3 — Reworked Admin Console (`02 Data APIs` Hub & Guided "Publish Table API" Wizard)**
  Verified in `admin-console` (`56 passed, 3 skipped`), EN/FR locale parity (`412` keys), WCAG CSS widget audit passing, and `platform-ui/editorial.css` untouched (`26,701` bytes). *(Preflight action button wired in Phase 4 alongside the backend endpoint.)*
  - [x] Restructure `admin-console/app.py` navigation into **`02 Data APIs`** (unified 4-sub-tab hub preserving `?view=api_monitor` deep-links) and **`05 Access Requests`** (Portal workspace/dashboard approvals only), move Table Data API Export Jobs from `03 Operations` into `02 Data APIs → Cache & Monitoring`, and add Overview quick-jump links + pre-filtered `06 Audit` deep-links.
  - [x] Build 3-step Dictionary-backed **Publish Table API** wizard (`src/ui/data_apis_wizard.py`):
    - [x] **Step 1 — Select Source Table:** Catalog search & table/column picker (with manual fallback), column data types & PII hints, and live display of inherited Entra ID `SELECT` groups plus excluded `BROWSE`-only group count.
    - [x] **Step 2 — Access, Daily Cache & Guardrail Policy:** Choose Entra permission mode (`catalog_sync` vs. `catalog_subset`), apply 1-click presets (*Daily Reference/Gold 24h + warmup*, *Daily Operational 24h + auto-warm*, *Restricted Read-Only*, *High-Volume Batch*), configure pinned warmup queries / Top-N auto-warm, and select initial lifecycle state (`approved` vs. `pending`).
    - [x] **Step 3 — Consumers, Verify & Handoff:** Multi-select Managed Workloads, optional dev synthetic UC grant preview, inline Preflight summary, and Ready-to-Use Handoff Card (endpoint URL, Swagger link, delegated `curl`, workload Python, and post-ETL refresh webhook `curl`).
  - [x] Build all 4 **`02 Data APIs`** sub-tabs using `platform-ui` editorial tables, KPI strips, and status badges (maintaining 100% EN/FR parity, WCAG AA contrast, and `editorial.css <= 30,000` bytes untouched):
    - [x] **Published APIs:** KPI strip, search & status/permission-mode filters, and row actions for inline Approve/Revoke, Edit, Warm Now, Purge Cache, Copy Snippets, and View Audit *(Preflight action wired in Phase 4)*.
    - [x] **Consumers & Quotas:** Managed Workloads editorial table with multi-select dataset bindings, soft Suspend/Reactivate toggle vs. explicit Delete, and Global + per-workload `scope` quota management.
    - [x] **Cache & Monitoring:** Daily Refresh & Warmup KPI strip (refresh/warm triggers + webhook snippet), Warehouse Offload KPIs, 15m/60m hit-rate & Hit-vs-Miss p95 trend charts, per-dataset cache & traffic table, active/recent Export Jobs + cancel controls, and Recent Request Errors with correlation ID lookup.
    - [x] **Gateway & Onboarding:** Fixed live Developer Onboarding panel + APIM contract/readiness summary.

- [x] **Phase 4 — Preflight Verification, Permission Drift Sync, Cache Advisor & APIM Hardening**
  Verified in `table-data-api` (`55 passed, 3 skipped`, `check_openapi_compat.py` PASSED for 25 paths, `apim_publish_check.py` PASSED) and `admin-console` (`61 passed, 3 skipped`, EN/FR parity OK: 439 keys, `editorial.css` untouched at `26,701` bytes).
  - [x] Implement `POST /api/v1/admin/datasets/{dataset_id}/preflight` in `table-data-api` (`src/routers/management_preflight.py`, verifying policy approval, table & `allowed_columns` existence, `>= 1` synced Entra ID `SELECT` group or `SELECT_ALL_USERS`, workload `uc_principal` catalog alignment, cache/warmup config validity, and dry-run query execution) + BFF proxy in `admin-console`.
  - [x] Implement `POST /api/v1/admin/datasets/sync-permissions` in `table-data-api` + BFF proxy in `admin-console` to pull latest `SELECT` principals from `datadictionnary`, compute diffs, invalidate changed dataset epochs, and record audit events.
  - [x] Build the **Cache Optimization Advisor** panel (`src/ui/cache_advisor.py`) inside `02 Data APIs → Cache & Monitoring` flagging low hit rates (<25%) on high-traffic tables, oversized cache bypasses, high warehouse miss latencies, unpinned hot queries (with 1-click **Pin to Daily Warmup**), and catalog Entra ID permission drift (with 1-click **Sync Permissions Now**), plus inline Preflight buttons in Published APIs and the Publish Wizard.
  - [x] Update `table-data-api/apim/policy-table-data-api.xml` to expose `X-Cache`, `X-Cache-Age`, and `X-Cache-TTL` headers, regenerate `apim/table-data-v1.openapi.json` and `openapi/v1.json`, and add `scripts/apim_publish_check.py`.

- [x] **Phase 5 — Comprehensive Testing, Security Verification & Quality Gates**
  All 4 repositories pass after final code/refactoring edits: `data-platform-common` (`59 passed, 2 skipped`), `datadictionnary` (`1,422 passed, 63 skipped`), `table-data-api` (`55 passed, 3 skipped`, `check_openapi_compat.py` PASSED for 25 paths, `apim_publish_check.py` PASSED), and `admin-console` (`62 passed, 3 skipped`, EN/FR parity OK: `439` keys). Local McCabe AST complexity scan confirms `CC < 30` across all newly added/refactored production functions, `py_compile` passed, and `platform-ui/assets/editorial.css` remains untouched (`26,701` bytes <= 30,000). *(Note: `ruff` and `bandit` CLI binaries are not installed in `.venv311` in this local environment; CI runs both via GitHub Actions.)*
  - [x] **`data-platform-common`:** Unit & integration tests for shared `resolve_entra_groups` (inline claims, Graph OBO & client-credentials overage, `@odata.nextLink` origin validation, page cap, Redis cache hit/flush, fail-closed `[]` fallback).
  - [x] **`datadictionnary`:** API tests for `GET /api/v1/admin/catalog/tables` & `/permissions` verifying strict `SELECT` / `ALL PRIVILEGES` vs. `BROWSE`-only exclusion, admin RBAC, and demo + DuckDB execution modes.
  - [x] **`table-data-api`:** Tests covering Entra ID discovery filtering & fail-closed `403` (`catalog_sync`, `catalog_subset`, empty groups, `SELECT_ALL_USERS`, Graph overage, workload `uc_principal`), query cache security & correctness (`caller_private`, `group_shared`, automatic RLS/masking downgrade preventing cross-user leaks, `X-Cache*` headers, byte cap bypass, SWR, single-flight stampede coalescing, cursor safety, O(1) epoch invalidation), daily Blue/Green atomic pre-warming (pinned + Top-N hot queries, worker execution, RLS warmup guard, webhook RBAC/idempotency), preflight, permission sync, per-dataset cache telemetry, cache/warmup alerts, and OpenAPI/APIM contract checks.
  - [x] **`admin-console` & cross-app integration:** BFF proxy contract tests; Streamlit `AppTest` UI & accessibility tests for `02 Data APIs` (all 4 sub-tabs), 3-step Publish wizard (including Dictionary outage fallback), `05 Access Requests`, `?view=api_monitor` deep-link backwards compatibility, `None.None.None` & Onboarding Swagger regressions, and 100% EN/FR locale parity; end-to-end 3-app ASGI integration test (`tests/test_cross_app_integration.py::test_cross_app_catalog_publish_entra_warmup_cache_hit_and_monitor`) covering Catalog lookup → Publish Table API → Entra ID enforcement → Daily Refresh & Warmup → Cached Query Hit → Cache Monitor metrics.
  - [x] **Cross-repo quality gates:** Verified `pytest` (0 failures across all 4 repos), AST cyclomatic complexity checks (`CC < 30` on all new/refactored production functions), `py_compile`, and `platform-ui` `editorial.css` size (`26,701 <= 30,000` bytes).

- [x] **Phase 6 — End-to-End Documentation & Operational Runbooks**
  - [x] Author `table-data-api/docs/adr-004-catalog-entra-permissions-and-daily-query-cache.md` documenting the Entra ID defense-in-depth permission layer, RLS-safe cache scoping & auto-downgrade, and daily Blue/Green pre-warming architecture.
  - [x] Update `table-data-api/docs/developer-guide.md` (Entra ID group prerequisites, `X-Cache*` headers, daily freshness semantics, updated `curl` examples), `table-data-api/apim/README.md` (`X-Cache` header forwarding & `scripts/apim_publish_check.py`), and `table-data-api/docs/azure-monitor-alerts.kql` + `apim/gateway-diagnostics.kql` (cache hit-rate & warmup failure alerts).
  - [x] Update `admin-console/README.md`, `ARCHITECTURE.md`, and `DEPLOYMENT.md` (`02 Data APIs` hub, `05 Access Requests`, Publish wizard, Preflight, Permission Sync, Cache Advisor) and add an **ETL / Daily Refresh Webhook Integration Guide** (Databricks Workflows / Azure Data Factory / Airflow calling `POST /api/v1/admin/cache/refresh` + cache/warmup alert troubleshooting).
  - [x] Update `data-platform-common/README.md` & `ARCHITECTURE.md` (shared Entra ID group resolution), `datadictionnary/docs/joint-test-runbook.md`, and `datadictionnary/TODO.md` with verified implementation evidence, test counts, and live staging sign-off gates.

### Curated Consumer API v1.1, Smart Daily Cache Automation & Discovery-to-API Self-Service

Refinement of what is curated and exposed through Table Data API (`GET /schema`, controlled sorting, PK record lookup, bounded aggregates, APIM v1.1 consumer contract), smart daily cache automation (`ETag`/`304`, canonical key normalization, DQ gate, background Entra ID permission & schema drift sync, `warmup_overdue` & compute savings), and self-service discovery-to-API UX in Data Dictionary and Data Portal.

- [x] **Phase 1 — Curated Dataset Policy & Refined Consumer API Capabilities (`table-data-api`)**
  Verified in `table-data-api` (`65 passed, 3 skipped`, `check_openapi_compat.py` PASSED for 29 paths).
  - [x] **Curated policy schema & catalog guardrails:** Extend `DatasetPolicyCreateRequest`, `DatasetPolicyUpdateRequest`, `DatasetPolicyResponse` (`src/schemas/management.py`), store persistence (`src/store_governance.py`, `src/store_seed.py`), and `admin-console` (`src/models.py`) with curation fields: `query_mode` (`flexible | curated_presets_only`), `curated_presets`, `forced_filters` (mandatory predicate AST merged server-side), `primary_key_column`, `sortable_columns`, `allow_sorting`, `allow_pk_lookup`, `allow_aggregates`, `require_dq_pass`, `deprecation_status` (`active | deprecated`), and `sunset_at`.
  - [x] **Curate publishable catalog assets:** Update `POST /api/v1/admin/datasets` and `src/routers/management_preflight.py` to validate curation settings (`primary_key_column` and `sortable_columns` inside `allowed_columns`, valid `forced_filters`/`curated_presets` AST, PII-stripped defaults when publishing), enforce optional `require_dq_pass` certification gate, and verify `GET /schema` metadata consistency.
  - [x] **Refined consumer endpoints (`src/routers/tables.py`, `src/routers/tables_curation.py`, `src/warehouse.py`):**
    - [x] Add `GET /api/v1/tables/{catalog}/{schema}/{table}/schema` returning approved column names, types, nullable/PII flags, `primary_key_column`, `sortable_columns`, `curated_presets`, capabilities (`allow_sorting`, `allow_pk_lookup`, `allow_aggregates`), and `query_mode` (respecting fail-closed Entra ID authorization).
    - [x] Enhance `POST /api/v1/tables/{catalog}/{schema}/{table}/query` with parameterized `order_by` (validated strictly against approved `sortable_columns` when `allow_sorting=True`), optional `preset_name` execution, server-merged `forced_filters`, rejection (`400`/`403`) of ad-hoc shapes when `query_mode=curated_presets_only`, and RFC `Deprecation` / `Sunset` HTTP headers when deprecated.
    - [x] Add `GET /api/v1/tables/{catalog}/{schema}/{table}/records/{record_id}` primary-key lookup (when `allow_pk_lookup=True` and `primary_key_column` configured), enforcing `allowed_columns`, `forced_filters`, Entra ID groups, and Databricks OBO/UC RLS + masking.
    - [x] Add `POST /api/v1/tables/{catalog}/{schema}/{table}/aggregate` supporting bounded parameterized metrics (`count`, `sum`, `avg`, `min`, `max`) over approved columns and capped `group_by` cardinality (when `allow_aggregates=True`), merged with `forced_filters` and UC RLS.

- [x] **Phase 2 — Smart Daily Cache, `ETag`/`304`, Automated Drift Sync & Freshness Alerts (`table-data-api`)**
  Verified in `table-data-api` (`69 passed, 3 skipped`, `check_openapi_compat.py` PASSED for 29 paths).
  - [x] **Canonical cache normalization:** Sort projected `columns`, `filters`, and `order_by` canonically in `src/cursors.py` / `src/query_cache.py` before computing `query_fingerprint`, and re-project rows in the caller's requested column order on cache hits; extend caching cleanly to `/query`, `/records/{record_id}`, and `/aggregate` while strictly preserving mandatory automatic downgrade to `caller_private` on any non-empty `applied_row_filters` or `masked_columns`.
  - [x] **Conditional HTTP (`ETag` / `304 Not Modified`) & freshness headers:** Emit deterministic `ETag` (`W/"<dataset_id>:e<epoch>:<scope_hash>:<fp>:<offset>"`) and `X-Data-Freshness` headers on cached/queryable consumer responses, and return `304 Not Modified` (zero body download, zero warehouse call) when `If-None-Match` matches the caller's active `ETag`.
  - [x] **Daily DQ cutover gate & compute-savings telemetry:** Integrate optional `require_dq_pass` into `POST /api/v1/admin/cache/refresh` and `warm_dataset` (checking catalog DQ status before flipping `staging_epoch → active_epoch`; if DQ failed, retain yesterday's verified `active_epoch` with `status: "held_dq_failed"`), and track estimated SQL Warehouse compute-seconds / DBU cost avoided per dataset in `src/monitoring.py`.
  - [x] **Scheduled permission/schema drift automation & overdue alerts:** Add configurable background loop in `src/worker.py` (`PERMISSION_SYNC_INTERVAL_SECONDS`) to periodically run catalog Entra ID permission sync (with `O(1)` epoch invalidation on change) and detect upstream schema drift (`allowed_columns` or `warmup_queries` columns dropped/missing); add `warmup_overdue` (> 26h without completed daily refresh) and `schema_drift_detected` alerts to `evaluate_alerts` and browser notifications.

- [x] **Phase 3 — Refined APIM Consumer Contract & Gateway Hardening (`table-data-api`)**
  Verified in `table-data-api` (`69 passed, 3 skipped`, `apim_publish_check.py` PASSED for 5 consumer operations and 10 CORS exposed headers).
  - [x] Update `scripts/export_apim_openapi.py` to publish the refined 5-operation consumer contract (`list-tables`, `get-table-schema`, `query-table`, `get-table-record`, `aggregate-table`) with complete `ETag`, `X-Data-Freshness`, `Deprecation`, `Sunset`, and `X-Cache*` header definitions, keeping management, health, and async export routes excluded from APIM.
  - [x] Update `apim/policy-table-data-api.xml` to permit `If-None-Match` in CORS `allowed-headers` and expose `ETag`, `X-Data-Freshness`, `Deprecation`, and `Sunset` in CORS `expose-headers` while preserving `Cache-Control: no-store`.
  - [x] Regenerate `openapi/v1.json` and `apim/table-data-v1.openapi.json`, and update `tests/test_apim_contract.py` + `scripts/apim_publish_check.py` to validate all 5 consumer operations and extended headers.

- [x] **Phase 4 — Admin Console Curation Controls & Interactive "Try Query" Sandbox (`admin-console`)**
  Verified in `admin-console` (`67 passed, 3 skipped`, `editorial.css` untouched at `26,701` bytes).
  - [x] Update 3-step Publish Wizard (`src/ui/data_apis_wizard.py`) and Edit Policy (`src/ui/data_apis.py`) to configure curation & lifecycle controls: DQ-pass/certified requirement (`require_dq_pass`), `query_mode` (`flexible` vs `curated_presets_only`), `forced_filters`, `curated_presets`, `primary_key_column` / `allow_pk_lookup`, `sortable_columns` / `allow_sorting`, `allow_aggregates`, and `deprecation_status` / `sunset_at`.
  - [x] Add BFF endpoint `POST /api/v1/console/table-api/datasets/{dataset_id}/try-query` and interactive `LIMIT 5` **"Try Query" sandbox** in Wizard Step 3 / Published APIs displaying live sample rows, masked columns, active row filters, `X-Cache`, `ETag`, and latency.
  - [x] Upgrade **Cache Optimization Advisor** (`src/ui/cache_advisor.py`) and **Cache & Monitoring** (`src/ui/api_monitor.py`) with Schema Drift warnings, `warmup_overdue` / DQ-held indicators, and estimated Warehouse Compute / DBU Savings KPIs while preserving 100% EN/FR locale parity (`locale/{en,fr}.json`), WCAG CSS widget coverage, and `platform-ui/assets/editorial.css <= 30,000` bytes untouched.

- [x] **Phase 5 — Discovery-to-API Self-Service UX (`datadictionnary`, `dataportal`, `admin-console`, `table-data-api`)**
  Verified across `table-data-api` (`70 passed, 3 skipped`, `apim_publish_check.py` PASSED), `datadictionnary` (`1424 passed, 63 skipped`), and `dataportal` (`96 passed`).
  - [x] Add Entra-authorized published-API lookup helper/endpoint (showing only `approved` datasets whose Entra ID `SELECT` groups match the caller, plus capabilities, `X-Data-Freshness`, and deprecation status) consumable by `datadictionnary` and `dataportal`.
  - [x] Surface an **API Available** badge and quick-handoff snippet drawer (`curl`, Python, `/schema`, PK/aggregate availability) inside `datadictionnary` (`src/pages/search.py`, `src/pages/catalog.py`) and `dataportal` (`src/ui/dialogs.py`, `src/ui/cards.py`).
  - [x] Add a self-service **"Request API Publication"** action on unpublished `SELECT`-authorized tables in `datadictionnary` and `dataportal` (routing to `table-data-api` / `admin-console` as an auditable `pending` dataset draft requiring Steward approval before going live).

- [x] **Phase 6 — Comprehensive Testing, Security Verification, Quality Gates & Documentation**
  Verified across all 5 repos: `data-platform-common` (`59 passed, 2 skipped`), `table-data-api` (`70 passed, 3 skipped`, `check_openapi_compat.py` 30 paths PASSED, `apim_publish_check.py` PASSED), `datadictionnary` (`1424 passed, 63 skipped`), `dataportal` (`96 passed`), `admin-console` (`68 passed, 3 skipped` including cross-app ASGI E2E); `py_compile`, v1.1 AST `CC < 30` (145 files), EN/FR locale parity, and `editorial.css` (`26,701` bytes untouched) all PASSED.
  - [x] **Tests across all 5 repos:** Expand unit, security, APIM/OpenAPI contract, UI (`AppTest` + WCAG + EN/FR parity), and cross-app ASGI integration coverage for `order_by` SQL-injection/column-allowlist rejection, `forced_filters`, `curated_presets_only` enforcement, PK lookup & aggregate bounds/RLS, canonical cache key hit sharing, `ETag`/`304`, DQ-held epoch protection, background permission/schema drift sync, `warmup_overdue` alert, Admin Console "Try Query", and Data Dictionary / Data Portal "API Available" + "Request API" end-to-end flows.
  - [x] **Quality gates:** Run full `pytest -q` across all 5 repos (0 failures), `check_openapi_compat.py` + `apim_publish_check.py`, AST McCabe complexity scan (`CC < 30`), `py_compile`, EN/FR locale parity, and verify `platform-ui/assets/editorial.css <= 30,000` bytes untouched.
  - [x] **Documentation & runbooks:** Author `table-data-api/docs/adr-005-curated-consumer-api-and-cache-automation.md`, update `table-data-api/docs/developer-guide.md`, `apim/README.md`, `azure-monitor-alerts.kql`, `gateway-diagnostics.kql`, `admin-console/{README,ARCHITECTURE,DEPLOYMENT}.md`, `datadictionnary/docs/joint-test-runbook.md`, and `dataportal` docs.
- [x] **Post-v1.1 Bug Audit, Targeted Refactoring, Coverage Completion & Documentation Pass**
  Verified across all 5 repos (`editorial.css` untouched at `26,701` bytes; `check_openapi_compat.py` 31 paths PASSED; `apim_publish_check.py` PASSED):
  - `data-platform-common`: **66 passed, 2 skipped** (**86%** total coverage) — extracted TTL-cached `platform_core.table_api_client`, closed `0%` gap in `platform_ui/notifications.py` (`100%`) and boosted `notifications.py` (`100%`), `preferences.py` (`100%`), `table_api_client.py` (`97%`).
  - `table-data-api`: **80 passed, 3 skipped** (**92%** total coverage) — split `warehouse.py` into `warehouse_{sql,synthetic,databricks}.py` + `tables_conditional.py` + `cache_warmup.py`, added `POST /api/v1/admin/datasets/{dataset_id}/try-query`, wired live Databricks `/aggregate`, blocked UC-masked `order_by` (`403`), enforced fail-closed DQ cutover gate (`held_dq_failed` on `None`/non-`PASS`), added default `DATA_DICTIONARY_URL` drift sync polling, recorded audit trails on cache hits/`304`s, honored `preset_name` in `flexible` mode, and hardened `/publication-requests`.
  - `admin-console`: **73 passed, 3 skipped** (**87%** total coverage) — extracted `actions_table_api_ops.py` & `data_apis_sandbox.py`, routed Try Query to `/api/v1/admin/datasets/{dataset_id}/try-query` + `console_audit_log`, propagated Step 1 `chosen_cols` into Step 2 curation pickers, and added `AppTest` + BFF coverage across `data_apis.py` (`87%`), `data_apis_sandbox.py` (`95%`), `audit.py` (`92%`), and `actions_table_api_ops.py` (`93%`).
  - `datadictionnary`: **1428 passed, 63 skipped** (**92%** total coverage) — delegated `table_api_client.py` to `platform_core.table_api_client`, forwarded caller bearer tokens, restricted self-service requests to `SELECT`-level grants, and boosted `redis_cache.py` (`86%`) & `demo/handoff.py` (`87%`).
  - `dataportal`: **100 passed** (**92%** total coverage) — delegated `table_api_client.py`, wired caller bearer tokens + Guided Helper **API Available** badges (`assistant_results.py`), and covered `admin_audit.py` (`92%`) & `dialogs.py` (`91%`).

### Remaining live-cloud staging sign-off (open)

Local application tests and rendering checks are recorded below. The following live staging gates require the release images and provisioned infrastructure. See the [deployment gates](docs/joint-test-runbook.md#phase-47-deployment-gates).

- [ ] **Entra ID tenant app registrations & live OIDC staging proof.**
  Register dedicated production/staging Entra apps for Data Portal, Data Dictionary, Table Data API (`TableData.Read`, `TableData.Admin`, and `TableData.Workload.Read`), and Internal Admin Console (`operations_viewer`, `service_operator`, `brand_administrator`, `access_approver`, `admin`). Enforce MFA through Conditional Access and run live browser/API SSO, logout, claims challenges, and JWKS/OBO flows.
- [ ] **Live Databricks SQL warehouse with Unity Catalog row filters and column masks.**
  Execute live delegated OBO and managed-identity queries via `table-data-api` (`DatabricksStatementExecutor`) against a staging Unity Catalog table protected by row filters and column masks, confirming `BROWSE` vs `SELECT` isolation and live grant revocation.
- [ ] **Live Azure API Management (APIM) gateway and Developer Portal.**
  Import `table-data-api/apim/openapi-import.yaml`, apply `table-data-api/apim/policy-table-data-api.xml`, configure Entra developer portal sign-in, and validate throttling and onboarding approvals through Admin Console.
- [ ] **Live Kubernetes cluster rollout, Redis HA, and digest-pinned CD.**
  Run `helm install` / `helm upgrade` / `helm rollback` across `data-platform-common/charts/platform-app` consumer charts (`charts/data-dictionary/`, `dataportal/charts/data-portal/`, `table-data-api/charts/table-data-api/`, and `admin-console/charts/admin-console/`) on the target cluster, verify multi-replica Redis overlay + `PlatformSyncWorker` + RO DuckDB snapshot rebuild failover, and run `bandit` / blocking `pip-audit` / image digest scans in GitHub Actions.

### Common Platform Standardization (`feat/common-platform` per repo)

Standardize all four applications onto one Python 3.11 + Streamlit + FastAPI + Entra ID (MSAL) + mandatory Redis (per-app write overlays and outbox streams) + read-only DuckDB + SQL Data Warehouse write-back platform with a shared Helm library chart and reusable CI/CD (see [common-platform-standardization-plan.md](docs/common-platform-standardization-plan.md)):

- [x] **Phase 1 — Create `data-platform-common`** (`platform-core`, `platform-ui`, `platform-constraints.txt`, `charts/platform-app`, reusable GitHub Actions workflows).
  Verified locally on `feat/common-platform` (`0988260`): **34 passed, 2 skipped** (`test_live_redis.py` AOF restart / `helm` CLI skipped where binaries are absent), including Redis overlay drain & snapshot rehydration, per-user `ThemePreferenceStore`, `AdminAuditStore`, `IdempotencyGuard`, and Helm consumer rendering. Ruff, Bandit, dependency audit, and GitHub Actions workflow validation passed. Follow the [staging pilot runbook](docs/joint-test-runbook.md#shared-entra-authentication-pilot) for the live Entra and permission checks tracked separately above.
- [x] **Phase 2 — Standardize `table-data-api`** onto `platform-core`, Redis + RO DuckDB + warehouse outbox, `charts/platform-app`, and reusable CI/CD (drop runtime SQLite, `python-jose`, `pydantic-settings`, raw `k8s/`).
  Verified locally on `feat/common-platform` (`b6842a1`): **33 passed, 2 skipped** (`redis-server` / `helm` CLI absent) + `scripts/check_openapi_compat.py` **PASSED** (19 OpenAPI paths against `openapi/v1.json`). Includes fail-closed `PUT /api/v1/admin/grants` gate, export artifact path containment, hardened production `values.yaml`, real-Redis replica coordination, idempotent SQLite backup importer, and shared Helm rendering.
- [x] **Phase 3 — Standardize `admin-console`** onto Streamlit (`platform-ui`), `platform-core`, Redis + warehouse audit outbox, `charts/platform-app`, and reusable CI/CD (drop Node/React/`build_frontend.mjs`, runtime SQLite, `python-jose`, raw `k8s/`).
  Verified locally on `feat/common-platform` (`2c9e44d`): **45 passed, 2 skipped** (`redis-server` / `helm` CLI absent), including all 7 four-app cross-app & multi-replica ASGI integration tests (`tests/test_cross_app_integration.py`), Streamlit `AppTest` UI & EN/FR parity (`191` keys), sanitized UI errors, scoped `admin-console-api` NetworkPolicy, and shared Helm rendering.
- [x] **Phase 4 — Standardize Portal.** Streamlit and FastAPI share Redis-backed write-behind and read-only snapshots. The singleton worker owns snapshot publication. The Portal UI acquires a delegated Dictionary token through the shared Entra adapter.
- [x] **Phase 5 — Standardize Dictionary.** Dictionary owns a separate Redis stream, overlay and DLQ. The worker includes Admin audit records in snapshots. Retry checks that the failed operation is still the current revision.
- [ ] **Phase 6 — Complete deployment validation.** The four-app Kubernetes rehearsal passed on December 2, 2026 with locally built images and synthetic data. All four apps passed Helm install, configuration upgrade, rollback, and recovery checks. Verify install, upgrade across approved digests, rollback, and storage recovery on staging. Collect rollout evidence for all four images.
- [ ] **Phase 7 — Obtain security sign-off.** Review the Phase 7 evidence alongside the current staging run. Scan the four application images, validate live Entra/Unity Catalog/APIM permissions, and obtain security approval for those release digests.

Use the [deployment gates](docs/joint-test-runbook.md#phase-47-deployment-gates) to finish the rollout and update the evidence.

### Post-demo delivery order (implemented; verified locally with synthetic/ASGI suites)

Use the [implementation plan](docs/post-demo-implementation-plan.md), [architecture diagrams](docs/post-demo-architecture-diagrams.md), and [test runbook](docs/joint-test-runbook.md) as the baseline. Portal, Dictionary, Table Data API, and Admin Console remain independent repositories linked locally via [`compose.full-platform.yml`](compose.full-platform.yml).

- [x] **Reconcile the TODO against the shared demo branches and make joint CI runnable.**
  Evidence: Updated [`TODO.md`](TODO.md), [`docs/joint-test-runbook.md`](docs/joint-test-runbook.md), [`compose.full-platform.yml`](compose.full-platform.yml), [`compose.environments.yaml`](compose.environments.yaml), and [`.github/workflows/joint-deployment.yml`](.github/workflows/joint-deployment.yml) (`PORTAL_READ_TOKEN` pre-flight check + JUnit/summary artifacts). Verified via `scripts/auto_ci.py`.
- [x] **Review the production architecture and record decisions.**
  Evidence: Authored [`docs/adr-008-production-sso-and-identity-boundary.md`](docs/adr-008-production-sso-and-identity-boundary.md), [`docs/adr-009-table-data-api-and-export-policy.md`](docs/adr-009-table-data-api-and-export-policy.md), [`docs/adr-010-admin-console-and-brand-governance.md`](docs/adr-010-admin-console-and-brand-governance.md), [`docs/adr-011-mutable-storage-ha-migration.md`](docs/adr-011-mutable-storage-ha-migration.md), plus `dataportal/docs/decisions/ADR-007-*.md` & `ADR-008-*.md`, `table-data-api/docs/adr-001..003-*.md`, and `admin-console/docs/adr-001-private-admin-console-boundaries.md`.
- [x] **Complete Portal English and French coverage.**
  Evidence: Canonical `dataportal/locale/{en,fr}.json` (406 keys, 0 missing) compiled via `dataportal/scripts/build_frontend.mjs` into `frontend/src/generated_messages.ts`; all TSX components audited; verified in `dataportal/tests/test_accessibility_and_i18n.py` and `dataportal/tests/test_ui_e2e.py`.
- [x] **Implement production Entra single sign-on between Portal and Dictionary.**
  Evidence: `dataportal/src/auth.py`, `dataportal/src/routers/auth_router.py`, `dataportal/src/services/session_store.py`; `datadictionnary-joint-demo/src/auth.py`, `src/api/auth.py`, `src/auth_graph.py`. Verified in `dataportal/tests/test_services_and_security.py` and `datadictionnary-joint-demo/tests/test_auth.py`, `tests/test_api_auth.py` (live tenant staging sign-off tracked above).
- [x] **Add company branding and dark mode in Portal Admin.**
  Evidence: `dataportal/src/services/branding.py`, `dataportal/src/routers/brand.py`, `dataportal/src/routers/admin.py`, `dataportal/frontend/src/components/AdminBranding.tsx`, `dataportal/frontend/public/{colors_and_type,portal}.css`, plus consumer adapters in `datadictionnary-joint-demo/src/ui/{css,header}.py` and `admin-console/frontend/src/components/BrandingStudio.tsx`. Verified in `dataportal/tests/test_branding_and_admin_api.py`, `dataportal/tests/test_accessibility_and_i18n.py`, and `admin-console/tests/test_cross_app_integration.py`.
- [x] **Prove user and managed-workload authorization for the separate Table Data API.**
  Evidence: `table-data-api/src/auth.py`, `src/governance.py`, `src/warehouse.py` (`DatabricksStatementExecutor` + `SyntheticUnityCatalogExecutor`), `table-data-api/tests/test_auth_and_security.py`, `tests/test_queries_and_cursors.py` (live Databricks UC staging sign-off tracked above).
- [x] **Build the separate, horizontally scalable Table Data API.**
  Evidence: Standalone `/Users/nicolasleclerc/github/table-data-api` (`src/main.py`, `src/routers/{tables,exports,management,health}.py`, `src/cursors.py`, `src/exports.py`, `src/worker.py`, `src/store.py`, `openapi/v1.json`, `scripts/check_openapi_compat.py`, `charts/table-data-api/`, `k8s/`). Verified via `tests/` and `scripts/check_openapi_compat.py`.
- [x] **Build an internal Admin Console for the three apps.**
  Evidence: Standalone `/Users/nicolasleclerc/github/admin-console` (`src/main.py`, `src/auth.py`, `src/services/aggregator.py`, `src/routers/overview.py`, `environments.example.yaml`, `frontend/src/components/{OverviewPanel,Header,SignInView}.tsx`). Verified via `tests/test_overview_and_outage.py`, `tests/test_ui_e2e_a11y.py`, and `tests/test_cross_app_integration.py`.
- [x] **Connect approved controls to the Admin Console.**
  Evidence: `admin-console/src/services/dispatcher.py`, `src/routers/actions.py`, `dataportal/src/routers/admin.py`, `datadictionnary-joint-demo/src/api/routers/admin.py`, `table-data-api/src/routers/management.py`. Verified via `admin-console/tests/test_actions_and_contracts.py` and `admin-console/tests/test_cross_app_integration.py`.
- [x] **Set up API developer onboarding.**
  Evidence: `table-data-api/src/routers/management.py` (`/api/v1/developer/onboarding` + Swagger PKCE), `table-data-api/apim/{openapi-import.yaml,policy-table-data-api.xml,README.md}`, `docs/adr-003-apim-developer-onboarding.md`, `admin-console/frontend/src/components/GovernancePanel.tsx`. Verified in `table-data-api/tests/test_openapi_and_onboarding.py` (live APIM portal sign-off tracked above).

### Before live Entra ID + Unity Catalog production

- [x] **Use Redis and a dedicated warehouse schema for mutable state.**
  The Dictionary API and UI mount their snapshot read-only. The singleton worker drains writes into the warehouse and publishes replacement snapshots. The deployment runbook describes how to reconcile existing state before migrating queues.

- [x] **Partition MSAL token cache per session (`src/auth.py`).**
  Evidence: Replaced shared `@st.cache_resource` MSAL token cache with per-session `msal.SerializableTokenCache` in `st.session_state["_msal_token_cache"]` (preserving `get_msal_app()`), strict `home_account_id`/`oid` lookup in `_try_silent_refresh()` with OID cache bust + group re-resolution, deep-link state preservation, and `sign_out()` cache clearing. Verified in `tests/test_auth.py`.

- [x] **Reconcile Entra Group OIDs with Unity Catalog grants and inherited privileges (`scripts/sync_metadata.py`).**
  Evidence: Added `principal_mappings` table, `load_principal_mappings()` (`ENTRA_UC_PRINCIPAL_MAP_PATH` / `ENTRA_UC_PRINCIPAL_MAP_JSON`), and `reconcile_permissions()` across catalog, schema, and table preserving `SELECT` vs `BROWSE` and gating `account users` behind `ALLOW_UC_ACCOUNT_USERS_GRANT=false`. Verified in `tests/test_sync_metadata.py`.

- [x] **Harden Data Preview against privilege & row-filter/column-mask bypass (`src/ui/cards/detail.py`).**
  Evidence: Added `get_select_authorized_table_names(groups)` in `src/db/queries.py` (strictly `SELECT` / `ALL PRIVILEGES` / `ALL_PRIVILEGES`, blocking `BROWSE`-only escalation) and updated `render_data_sample()` in `src/ui/cards/detail.py` to require `SELECT` authorization and gate non-demo live preview behind `ENABLE_LIVE_DATA_PREVIEW=true` + caller-scoped `TABLE_DATA_API_URL`. Verified in `tests/test_data_preview_security.py`.

- [x] **Fix live API/MCP Entra groups overage and JWKS rotation (`src/api/auth.py`).**
  Evidence: Added `asyncio.Lock`-guarded `_get_jwks(force_refresh=True)` on unseen `kid`, OAuth2 On-Behalf-Of (`urn:ietf:params:oauth:grant-type:jwt-bearer`) / `client_credentials` Graph lookup with `https://graph.microsoft.com/` `@odata.nextLink` validation (50-page cap), fail-closed error handling (never caching failures in Redis), and scoped admin roles. Verified in `tests/test_api_auth.py`.

### Security hardening before ITSG-33 / production sign-off

- [x] **Tighten API CORS and Redis transport/auth defaults.**
  Evidence: `src/api/main.py` defaults `ALLOWED_ORIGINS` to `[]` outside `development`; `charts/data-dictionary/` and `k8s/{configmap,deployment-redis,secret}.yaml` enforce Secret-backed Redis `--requirepass` and TLS options. Verified in `tests/test_api_main.py` and `tests/test_security_ha_manifests.py`.

- [x] **Enforce permission filtering on metadata write targets.**
  Evidence: `save_table_metadata()` in `src/audit.py` verifies `table_full_name` is in `get_authorized_table_names(...)` unless `is_admin()` (raising `PermissionError` otherwise). Verified in `tests/test_audit.py`.

- [x] **Harden Graph pagination and pipeline URL parameters.**
  Evidence: `src/auth_graph.py` validates `next_url.startswith("https://graph.microsoft.com/")` before sending Bearer tokens; `src/pipelines.py` validates & URL-encodes all ADF/ADO path segments; `_overrides_tables()` routing verified. Verified in `tests/test_auth_graph.py` and `tests/test_pipelines.py`.

- [x] **Normalize Redis cache keys and invalidate API/MCP cache on metadata writes.**
  Evidence: Sorted/deduplicated `user.groups` and incorporated `get_cache_epoch()` across `src/cache/redis_cache.py`, `src/mcp_server/server.py`, and `src/api/routers/{tables,search,lineage}.py`; `bump_cache_epoch()` called on metadata/business-name writes in `src/audit.py` and cache flush in `src/api/routers/admin.py`. Verified in `tests/test_cache.py` and `tests/test_admin_api.py`.

- [x] **Promote CI `pip-audit` to blocking.**
  Evidence: Updated `.github/workflows/ci.yml` (`continue-on-error: false` on `dependency-audit` + added `bandit -r src -ll -q`), aligned with `dataportal`, `table-data-api`, and `admin-console` CI workflows. Verified in `tests/test_security_ha_manifests.py`.

### Remaining UX & product enhancements

- [x] **Finish shareable deep-link URLs (`?tab=search&table=...`).**
  Evidence: `app.py`, `src/pages/search.py`, `src/pages/catalog.py`, `src/pages/glossary.py`, `src/ui/cards/discovery.py`, `src/ui/header.py`, and `src/auth.py` persist/restore authorized `?tab=search&table=...` across reruns and OIDC callback while denying unauthorized deep links without metadata leakage. Verified in `tests/test_ux_backlog.py` and `tests/test_auth.py`.

- [x] **Unify metadata + friendly-name editing and surface field-level validation errors.**
  Evidence: `src/pages/search.py` passes raw unescaped `steward_email`; `src/ui/cards/detail.py` consolidates editing into `render_unified_table_editor` (preserving `render_table_metadata_editor` & `render_table_business_name_editor` exports) and surfaces field-level validation errors directly in dialogs. Verified in `tests/test_detail.py` and `tests/test_ux_backlog.py`.

- [x] **Back business glossary search with a real UC/DuckDB table.**
  Evidence: Added `get_glossary_terms()` in `src/db/queries.py` querying `{CATALOG_CACHE}.{SCHEMA_CACHE}.glossary_terms` in non-demo mode (with `_DEMO_GLOSSARY` fallback strictly gated to `is_demo_mode()`) and wired `search_all_metadata()` + `src/pages/glossary.py`. Verified in `tests/test_db_queries.py` and `tests/test_glossary_edge.py`.

- [x] **Search pagination and catalog/schema/DQ facet filters.**
  Evidence: `src/pages/search.py` and `src/db/queries.py` replace the 50-row cap with configurable pagination (`25`/`50`/`100`, Prev/Next) and Catalog, Schema, and DQ Completeness Grade (`A`/`B`/`C`/`D`) facet filters. Verified in `tests/test_ui_search_query.py` and `tests/test_ux_backlog.py`.

- [x] **UI polish & air-gapped font hosting.**
  Evidence: Guarded `MutationObserver` in `src/ui/header.py` (`window.__ddHeaderObserver`), rendered dynamic `{CATALOG_CACHE}.{SCHEMA_CACHE}` in `render_footer()`, removed UI emojis in `src/pages/{catalog,search}.py` and `src/ui/cards/{discovery,detail}.py`, added `AIRGAPPED_MODE=true` + `assets/fonts/fonts.css`, and maintained 100% `locale/{en,fr}.json` parity (508 keys). Verified in `tests/test_ux_backlog.py` and `tests/test_catalog.py`.

### Completed items

- [x] **Share the demo personas and catalog across both apps** on the joint demo branches.
  The demo uses the five Dictionary personas, the shared 2,400-table catalog, and authorized
  links from Portal. The demo session handoff and French shelf fix are also implemented
  there. Production SSO and joint release verification are tracked above.
- [x] **Docs bundle rebuild**: `docs/data-dictionary-docs.html` (SPA bundle) and `docs/data-dictionary-docs.pdf` are rebuilt (commit 2c36fb9).
- [x] **Semantic search production hardening**: Wired `DATABRICKS_EMBEDDING_ENDPOINT`, added `ENABLE_SEMANTIC_SEARCH` env gate, and validated DuckDB VSS (commit 564614d).
- [x] **Search analytics alerts**: Enqueued a Health-dashboard notification for zero-result queries that persist for > 7 days (Localized in commit fb38cf8).
- [x] **Review**: Perform a detailed technical and editorial review of the [Recommendation Engine](docs/feature-recommendation-engine.html) documentation and implementation.
- [x] **Deployment**: Deploy the updated Kubernetes manifests to apply new security labels and hardened configurations. (Automated via CI/CD on push to main)
- [x] **Helm CD pipeline migration**: Migrated [`.github/workflows/deploy.yml`](.github/workflows/deploy.yml) and [`azure-pipelines.yml`](azure-pipelines.yml) to deploy [`charts/data-dictionary/`](charts/data-dictionary/) (never applying placeholder `k8s/secret.yaml`), and enabled strict Helm validation + `push`-triggered Docker/Compose validation in [`.github/workflows/ci.yml`](.github/workflows/ci.yml).

---

## Recent fixes (2026-05-20)

- [x] **Circular import** (`src/db/queries.py` ↔ `src/semantic.py`): Phase 2 scaffold added a module-level `from src.semantic import semantic_search` in `queries.py` while `semantic.py` already imported `run_query` from `queries.py`. Broke import collection for 10 test files. Fixed by making the import lazy (inside `search_all_metadata`).
- [x] **Analytics storage crash on admin page**: `get_analytics_storage()` was missing the `_duckdb_available()` guard present on all other storage factories — called `DuckDBAnalyticsStorage` with an empty `USER_DATA_PATH` in test/demo environments. Fixed by adding `or not _duckdb_available()` to the factory condition.
- [x] **Test count drift** (`test_sync_metadata`): Phase 2 added `tables_embedding_cache` (1 new TRUNCATE, 1 new `executemany` from `MockEmbeddingEngine`). Updated execute count 10→11, executemany count 5→6, setup_cache_tables DDL count 11→12.
- [x] **Mermaid diagrams overwritten**: The Phase 2 scaffold commit (`67ee293`) overwrote `docs/architecture.html` and `docs/runbook-sync-worker.html`, stripping the rendered system-architecture, daemon-cycle flowchart, and pod-topology diagrams. Restored from commit `afd0f5a`.
- [x] **Discovery tab locale reset**: Switching EN↔FR was silently resetting the active Discovery sub-tab to "New & Notable" because `discovery_active_tab` stored a translated label string that no longer matched after locale change. Fixed by remapping via the locale-independent `_disc_tab_idx` index.

---

## Quick wins (done)

- [x] Replace deprecated `datetime.utcnow()` → `datetime.now(UTC)` (commit bc4df2c)
- [x] Pin runtime deps and declare `requests` (commit bc4df2c)
- [x] Refuse to start with `ENABLE_MOCK_AUTH=true` outside `ENVIRONMENT=development` (commit bc4df2c)
- [x] Split `MAX_BUSINESS_NAME_LEN` (255) and `MAX_DEFINITION_LEN` (2000) (commit bc4df2c)
- [x] Stop re-firing the viewport-height JS call after first capture (commit bc4df2c)
- [x] Whitelist identifiers + email-validate steward in `src/sync/push.py` (commit bc4df2c)

---

## Phase 2: Advanced Features & Automation

### E1. Hybrid Semantic Search
- [x] **Embedding Engine**: Implement a real embedding backend (using Databricks Model Serving).
- [x] **Indexing**: Update `scripts/sync_metadata.py` to calculate embeddings during nightly crawl.
- [x] **VSS Search**: Implement `semantic_search` logic in `src/semantic.py`.
- [x] **Hybrid Fusion**: Update `src/db/queries.py` to a hybrid execution structure.

### E2. Documentation Automation
- [x] **CI Enforcement**: Finalize CI step to ensure `md_to_html.py` has been run.
- [x] **Incremental Updates**: MD5-based incremental updates in `md_to_html.py`.

### E3. Search Analytics & Gap Analysis
- [x] **Admin Dashboard Integration**: Real-time "Search Gaps" table in the Admin Insights tab.
- [x] **Automated Alerts**: Enqueue a notification in the Health dashboard for persistent gaps.
- [ ] **Email Digest (Optional)**: Weekly summary to stewards of the most common unresolved searches.

---

## Bigger investments (open)

### 1. Sidecar sync worker — kills DuckDB shared-connection concurrency bugs

**Status:** done (branch `feat/sidecar-sync-worker`).

- `src/sync/daemon.py` runs standalone (`python -m src.sync.daemon`) with
  `--once`, `--healthz-port`, `--log-level` flags.
- `src/sync/daemon_db.py::DaemonConn` opens a process-local DuckDB
  connection. The shared `@st.cache_resource` singleton is no longer used
  outside Streamlit.
- DR resync extracted into `src/sync/dr_resync.run_dr_resync(conn,
  status_setter)` so it can be unit-tested with a fake conn and a patched
  `_databricks_query`.
- Stale-row recovery: rows in `'syncing'` for >`SYNC_STALE_ROW_S` (default
  300s) are flipped back to `'pending'` at the top of every cycle.
- `/healthz` HTTP listener (default port 8765) returns 200 if a heartbeat
  was written within `SYNC_HEALTHZ_TIMEOUT_S`, else 503.
- New `k8s/deployment-sync-worker.yaml` (`replicas: 1`, `Recreate` strategy)
  shares the `dd-data` PVC with `dd-app`.
- `Dockerfile` now copies `src/` (was missing — separate latent bug fixed
  inline) and exposes 8765.
- `_start_sync_worker_thread` and the duplicate state in `src/ui/cards.py`
  are gone; the admin sync panel reads status via
  `src.sync.worker.read_dr_resync_status()`.
- `tests/test_sync_daemon.py` adds 18 tests covering DaemonConn, status
  upsert, stale-row recovery, healthz 200/503, DR resync (skip / pull /
  error), injected-conn drain, single-cycle integration.
- Schema fix: `user_data.pending_sync.last_attempt_at` was referenced in
  push.py but never created — `_initialize_schema` now declares it AND
  runs `ALTER TABLE … ADD COLUMN IF NOT EXISTS` for migration.

### 2. Entra ID groups overage handling

**Status:** done (branch `feat/entra-groups-overage`).

- `src/auth_graph.py` — `has_groups_overage(claims)` and
  `fetch_member_groups(access_token, user_oid)` calling
  `POST /v1.0/me/getMemberObjects {"securityEnabledOnly": true}`. Follows
  `@odata.nextLink` pagination, capped at 50 pages.
- Process-level cache keyed on user OID, 1h TTL, lock-protected. Chosen
  over `@st.cache_data` because the latter is session-scoped (one Graph
  call per browser tab).
- `src/auth.py::_resolve_user_groups` is the single decision point: inline
  groups → use them; overage → fetch via Graph; neither → `[]` (logged
  INFO so a tenant misconfig is visible).
- Failure mode: any error (5xx, 403, network) returns `[]` and logs a
  WARNING. Fail-closed — never silently grants wider access.
- `src/config.py::SCOPE` documented inline so future readers know
  `User.Read` is load-bearing.
- `tests/test_auth_graph.py` — 19 tests covering overage detection,
  pagination, 5xx / 403 / network errors, cache hit/miss, empty-OID path,
  and the three branches of `_resolve_user_groups`.

**Out of scope (still open):** ~~SSO logout / silent re-auth on group
membership change.~~ Done — see follow-up below.

**Follow-up: group-cache refresh tool** (done):
- ``src.auth_graph.clear_groups_cache(user_oid=None)`` — drops one or
  every cached entry.
- ``src.auth._clear_auth_session`` clears the user's cache entry, so
  signing out then back in actually picks up new Entra group changes
  (was previously stale for up to 1h).
- ``check_auth`` busts the cache for the new user_oid on every fresh
  OIDC code-exchange before resolving groups.
- Admin page has a "§ Group permissions cache → Flush groups cache"
  section (locale strings: ``admin.groups_cache_*``). Flushes
  process-wide; every active user re-fetches on their next render.

### 3. Split `src/ui/cards.py` (was 1,083 lines)

**Status:** done (branch `feat/cards-split`).

Final layout, all files <400 lines. New code should import from the specific submodule (e.g. `from src.ui.cards.discovery import render_discovery`).

**Out of scope (deferred):** DONE. All callers (``app.py``, ``src/pages/catalog.py``, ``src/pages/search.py``, ``tests/test_admin.py``) migrated to direct submodule imports and the compatibility shim was removed (commit 6565a44).

### 4. Storage abstraction — collapse demo / DuckDB / Databricks branching

**Status:** done.

- Per-entity storage backends live under `src/storage/` and collapse the
  demo / DuckDB branching that used to be duplicated across `cms.py`,
  `pipelines.py`, `personalization.py`, and `audit.py`.
- `table_metadata_overrides` integrated into core search and catalog
  queries in `src/db/queries.py`, providing immediate feedback for
  user-authored descriptions and steward updates.
- `src/pages/search.py` migrated to `BusinessNameOverrideStorage`.

Layout:
```
src/storage/
  __init__.py             factories: get_<entity>_storage()
  cms_storage.py          CMSStorage + 3 concretes (Demo / DuckDB / Fake)
  pipeline_storage.py     PipelineDefStorage + PipelineRunStorage
                          (each with 3 concretes)
  preference_storage.py   PreferenceStorage + SiteSettingStorage
                          (each with 3 concretes)
  audit_storage.py        AuditStorage + BusinessNameOverrideStorage
                          (each with 4 concretes — adds Databricks fallback)
```

Each entity migrated as its own commit, tests stayed green throughout.
Protocol-based design lets test code inject `Fake*Storage` without
inheriting; existing callers unchanged.

---

## Smaller follow-ups (open)

### 5. Defense-in-depth: server-side auth checks on write paths

**Status:** done (branch `feat/auth-checks-and-push-tests`).

- `src/cms.py`            — `create_post`, `delete_post`                 (admin)
- `src/pipelines.py`      — `create_pipeline_def`, `delete_pipeline_def` (admin)
                           — `trigger_pipeline`, `cancel_run`            (pipeline user or admin)
- `src/personalization.py` — `set_editing_enabled`                       (admin)

Each function now raises `PermissionError` at its boundary if the caller
fails the check. Tests verify both: existing call sites set up admin /
pipeline-user context via `patch("src.X.is_admin")`; new rejection-path
tests assert that the underlying storage / backend was never touched
when the check fails.

### 6. Unit tests for `src/sync/push.py`

**Status:** done (branch `feat/auth-checks-and-push-tests`).

`tests/test_sync_push.py` (33 tests):

- **Identifier whitelist** (`_safe_ident`): accepts `[A-Za-z0-9_]+`,
  rejects backticks, dots, semicolons, hyphens, spaces, non-ASCII,
  empty / whitespace-only.
- **3-part name parser** (`_split_full_name`): accepts exactly
  `cat.sch.tbl`, rejects 1 / 2 / 4 / empty parts.
- **Per-sync-type dispatch**: COLUMN_DEF (ALTER COLUMN COMMENT),
  TABLE_DESC (COMMENT ON TABLE), STEWARD (SET TAGS), AUDIT, COMMENT.
- **STEWARD** rejects non-email values (`ValueError`).
- **Unknown sync_type** logs a warning and does not call
  `cursor.execute`. Required adding an explicit `else:` branch in
  `_push_to_databricks` — previously unknown types fell through silently
  and the queue marked rows `done`.
- **Missing credentials** raise `RuntimeError` before any HTTP attempt.

Tests run against the conftest's `databricks.sql` MagicMock via a small
local helper that walks the `with`-block chain
(``connect.return_value.__enter__.return_value.cursor.return_value.__enter__.return_value``)
since the conftest's `get_db_cursor()` is wired for the read-query path.

### 7. Connection pooling for Databricks writes

**Status:** done by removing the path entirely. After #1 (sidecar
daemon) the only intentional Databricks writer is the daemon, which
opens its own ``dbsql.connect`` per cycle. The Streamlit-pod fallback
(``_get_databricks_write_connection`` + ``Databricks*Storage`` classes)
was dead code and was deleted along with the 3 tests that asserted on
its MERGE INTO syntax.

If daemon-side per-cycle reconnection becomes a hotspot, pool there.
That's a separate, smaller change.

- [x] **Drop `GroupMember.Read.All` scope**: Audit confirmed `User.Read` is sufficient for the overage path. Scope removed from `src/config.py` and documented in ADR 006 (commit cb4873e).

---

## Possible explorations (not yet scoped)

### E1. Semantic / hybrid search

**Motivation:** Full-text search fails when business terminology diverges from technical column
names (e.g. searching "revenue" doesn't surface `fct_gross_sales_v2`). Both Gemini and Ollama
independently identified this as the highest-recall enhancement for non-technical users.

**Proposed approach:**
- During nightly sync (`scripts/sync_metadata.py`), generate embeddings for table/column
  descriptions using the Databricks Foundation Models API (`databricks-embeddings-v2`) or
  locally via `all-MiniLM-L6-v2` (sentence-transformers).
- Store vectors in a new `tables_embedding_cache(table_full_name, embedding FLOAT[])` table in
  the catalog DuckDB file using the `vss` extension (`INSTALL vss; LOAD vss`).
- In `src/db/queries.py::search_all_metadata`, run hybrid search: BM25 (current) +
  cosine similarity via `array_cosine_similarity`. Combine scores with a weighted sum.
- Add a `_to_duckdb_sql` translation for the `array_cosine_similarity` call.
- The query-time embedding call (`embed(user_query)`) needs to be fast — consider caching
  the query embedding in `st.session_state` per unique query string.

**Prerequisites / risks:**
- DuckDB `vss` extension is in beta; test against the pinned DuckDB version before committing.
- Embedding generation adds ~5–30 min to the nightly sync depending on table count and model.
- Foundation Models API requires a PAT with `CAN_USE` on a serving endpoint — add to `.env`.
- The 384-dim MiniLM vectors add ~1.5 MB per 1000 tables; acceptable at 800-table scale.

**Acceptance (when this is picked up):**
- [ ] `scripts/sync_metadata.py` generates and stores embeddings; controllable via
      `ENABLE_SEMANTIC_SEARCH=true` env flag.
- [ ] Hybrid search ranks "revenue" above non-matching tables when `fct_gross_sales` has
      "gross revenue" in its description.
- [ ] Search p95 latency stays under 200 ms with vectors enabled (load-test at 300 users).
- [ ] `ENABLE_SEMANTIC_SEARCH` defaults to `false`; existing search path unchanged when off.

---

## Friendly table names (2026-05-29)

Integrate `governance.dictionary.business_names` (bilingual friendly names +
definitions) into the dictionary. UC table is the source of truth; the app
reads on every sync and writes approved edits back via the sidecar.

Configurable via `.env` (table name **and** column names — the source table
will move/rename in the future):

```
BUSINESS_NAMES_TABLE=governance.dictionary.business_names
BUSINESS_NAMES_COL_FULL_NAME=full_name
BUSINESS_NAMES_COL_NAME_EN=friendly_name_eng
BUSINESS_NAMES_COL_NAME_FR=friendly_name_fr
BUSINESS_NAMES_COL_DEF_EN=field_definition_eng
BUSINESS_NAMES_COL_DEF_FR=field_definition_fr
```

- [x] **Env config**: add the six vars above to `.env` / `.env.example` and
      expose them as constants in `src/config.py`.
- [x] **Cache schema**: add `business_name_en`, `business_name_fr`,
      `business_definition_en`, `business_definition_fr` (nullable TEXT) to
      `data_governance.dictionary_cache.tables_metadata`.
      `setup_cache_tables()` adds `ADD COLUMN IF NOT EXISTS` migration.
- [x] **Sync ingest**: in `scripts/sync_metadata.py`, step 2b-bis reads the
      configured UC table and enriches `tables_data` rows on `full_name`.
      Guard against the source table being missing.
- [x] **Locale-aware SELECT helper**: `business_name_expr()` /
      `business_definition_expr()` in `src/db/queries.py` yield
      `COALESCE(business_name_<locale>, table_name)` for the active locale.
- [x] **Search match**: WHERE clause LIKE-matches all four bilingual columns;
      `COALESCE` ensures the friendly name is used as the display name.
- [x] **Table-pane H1**: friendly name renders as H1 with `full_name` as
      mono sub-line; definition shown above technical description.
      Falls back to `full_name` when null.
- [x] **Result cards**: friendly name surfaced on search-result cards;
      technical `full_name` stays the nav key.
- [x] **Edit + admin approval** (two-stage gate):
      - **Propose** — `is_power_user()` gate; non-admins land as
        `pending_approval`.
      - **Approve / reject** — `is_admin()` gate; approval enqueues sidecar
        write-back; rejection discards the override.
      - `save_table_business_name` / `approve_table_business_name` /
        `reject_table_business_name` in `src/audit.py`; admin queue in
        `src/ui/cards/admin.py`; edit dialog in `src/ui/cards/detail.py`.
- [x] **Sidecar write-back**: `TABLE_BUSINESS_NAME` action in
      `src/sync/push.py` runs MERGE INTO the configured UC table using
      env-validated identifiers. Idempotent.
- [x] **Tests**: `tests/test_table_friendly_names.py` — 37 tests covering
      locale helpers, sync JOIN (matched / unmatched / partial / empty
      reference), bilingual WHERE clause, queue action shape, and
      approve/reject lifecycle via `FakeTableBusinessNameOverrideStorage`.
      `src/demo/data.py` `_DEMO_TABLES` gains bilingual columns so
      `DEMO_DATA=true` exercises the friendly-name display path.

**Invariant:** `full_name` stays the only stable identifier. Bookmarks,
permissions, lineage, and audit references never use the friendly name.

---

## Load test follow-ups (2026-06-03)

- [x] **`DuckDBQueryUser` never runs real queries.** `_open_con()` returns `None`
      for all users because `SET search_path = 'dictionary_cache'` fails on a
      direct DuckDB connection — that schema only exists when the file is
      `ATTACH`ed under that name. Fixed: open the working copy as `:memory:` + `ATTACH`
      (matching the main app's connection pattern in `duckdb_adapter.py`) and set
      `USE data_governance.dictionary_cache` on thread cursors so queries resolve.


---

## UI follow-ups (2026-05-29)

- [x] **Discovery tab help tooltip is not bilingual.** `help.discovery_content`
      translated into French in commit b514823; both `locale/en.json` and
      `locale/fr.json` now carry the key. Code already uses `t(...)`.
- [x] **Pipelines and Admin tabs are visible to all users in the top nav.**
      `render_header()` in `src/ui/header.py` already gates both the HTML
      `<a>` links (lines 55–56) and the proxy `st.button` elements (lines
      90–93) on `show_admin` / `show_pipelines`. Confirmed correct.
- [x] **Admin tab crashes** with
      `AttributeError: '_DuckDBConn' object has no attribute 'fetchall_as_pandas'`
      at `src/storage/analytics_storage.py:62`. Fixed: added None guard to
      `_DuckDBCursor.execute()` and routed analytics storage via
      `conn.execute(...).fetchall_as_pandas()` with `conn.open` guard (commit 85b3679).
- [x] **Pipelines and Admin pages are missing the help-tooltip pattern**
      Discovery uses on its controls. Pipelines page has
      `with st.expander(t("help.pipelines_expander"))` (commit b514823);
      admin has per-sub-tab expanders at `help.admin_*_expander` keys.
- [x] **Segmented-control pills elsewhere don't match Discovery's sub-tab
      visual language.** Admin page switched from `st.tabs` to
      `st.segmented_control` in commit b514823; CSS in `assets/design.css`
      applies the pill theme uniformly via `[data-testid="stButtonGroup"]`.

---

## Architecture simplification (over-engineering audit, 2026-06-09)

Six items from a full-codebase complexity audit. Each addresses a pattern
where the implementation cost exceeds the problem being solved. Items are
ordered by impact; OE-6 depends on OE-1.

---

### OE-1. Collapse the storage abstraction layer

- [x] **Collapse storage abstraction** — done. `src/storage/` deleted (1,769 lines); demo/DuckDB branching inlined into `src/cms.py`, `src/pipelines.py`, `src/personalization.py`, `src/audit.py`, `src/notifications.py`, and new `src/analytics.py`. Tests patch `is_demo_mode()` and assert against session state; all `Fake*Storage` classes removed.

  **What to do:**
  - Delete `src/storage/cms_storage.py`, `pipeline_storage.py`, `preference_storage.py`, `audit_storage.py`, `analytics_storage.py`, `notification_storage.py`
  - Simplify `src/storage/__init__.py`: replace the 9 factory functions with the 2 helper lines they delegate to (`_use_demo_backend()`, `_duckdb_available()`), or remove the file entirely and inline the branching in each caller
  - In each caller (`src/cms.py`, `src/pipelines.py`, `src/personalization.py`, `src/audit.py`), replace `get_<entity>_storage()` calls with direct conditional logic:
    ```python
    if is_demo_mode():
        # read/write st.session_state
    else:
        # run DuckDB query
    ```
  - In tests, patch `is_demo_mode()` (or `src.cms.is_demo_mode`) instead of patching `get_cms_storage`. Update all 6 `test_storage_*.py` files accordingly (or defer to OE-6)
  - Delete the 8 `Fake*Storage` classes; tests that use them should instead call the real demo-mode path with `DEMO_DATA=true` or mock `is_demo_mode` directly

  **Why this is safe:** The Protocol-based design was introduced to avoid brittle `_duckdb_available` mocking in tests (ADR 005). That problem is real, but the cure tripled the code per entity. Patching `is_demo_mode()` achieves the same test-isolation goal with no new abstraction.

  **Acceptance:**
  - `src/storage/` is empty or deleted; `src/storage/__init__.py` may remain as a thin compatibility shim during migration but should ultimately disappear
  - `grep -r "Protocol" src/storage/` returns nothing
  - `grep -r "Fake.*Storage" src/ tests/` returns nothing (or only test helpers, not production imports)
  - `python -m pytest tests/ -q --ignore=tests/test_load_smoke.py --ignore=tests/test_wcag_axe.py --ignore=tests/test_nav_render.py` passes green

---

### OE-2. Complete or remove the hybrid semantic search scaffold

- [x] **Resolve semantic search dead code** — finished (Option A): weighted fusion (0.7 keyword / 0.3 semantic) implemented in `search_all_metadata`; semantic-only hits are fetched permission-filtered and appended; tests in `tests/test_semantic.py` assert semantic results change ranking

  **Current state:** `src/db/queries.py::search_all_metadata` (around line 290) ends with:
  ```python
  # For now, we just ensure semantic results are present in the list
  # Future: Implement proper RRF (Reciprocal Rank Fusion)
  return keyword_results
  ```
  `ENABLE_SEMANTIC_SEARCH=true` is wired but the hybrid step always returns the keyword-only results unchanged.

  **What to do — choose one:**

  *Option A — Finish it:* Implement real RRF in `search_all_metadata`. Embed the user query via `get_embedding_engine().embed_text(query)`, run `array_cosine_similarity` against `tables_embedding_cache`, merge with BM25 scores using a weighted sum (start 0.7 BM25 / 0.3 semantic), sort by combined score. Remove the `# Future` comment. Add a test asserting that semantic results influence ranking.

  *Option B — Remove it:* Delete `src/semantic.py`. Remove the `semantic_fns` block and lazy import from `search_all_metadata` in `src/db/queries.py`. Remove `ENABLE_SEMANTIC_SEARCH` from `src/config.py`, `.env.example`, and `k8s/deployment.yaml`. Remove embedding generation from `scripts/nightly_sync.py`. Move to a `feat/semantic-search` branch for future pickup.

  **Acceptance (either option):**
  - No `# Future: Implement proper RRF` comment exists in `main`
  - With Option A: `ENABLE_SEMANTIC_SEARCH=true` causes `search_all_metadata` to return a different-ordered result set than BM25 alone (verifiable with a test using `MockEmbeddingEngine`)
  - With Option B: `grep -r "semantic" src/ scripts/` returns nothing; `ENABLE_SEMANTIC_SEARCH` is gone from all config/env files
  - All tests pass

---

### OE-3. Gate the pipelines feature behind an explicit env flag

- [x] **Make pipelines opt-in** — done. `pipelines_enabled()` in `src/config.py` (reads `ENABLE_PIPELINES`, default false, at call time so tests can monkeypatch); gates `show_pipelines` in `app.py`, `is_pipeline_user()` in `src/auth.py`, and `render_pipelines_page()`. `PIPELINE_*` vars moved to a commented-out optional section in `.env.example`; `networkpolicy-api.yaml` kept (it serves the REST API pod, not pipeline egress).

  **What to do:**
  - Add `ENABLE_PIPELINES: bool = os.getenv("ENABLE_PIPELINES", "false").lower() == "true"` to `src/config.py`
  - In `app.py`, change the `show_pipelines` check from `is_pipeline_user() or is_admin()` to `ENABLE_PIPELINES and (is_pipeline_user() or is_admin())`
  - In `src/auth.py::is_pipeline_user()`, short-circuit: `if not ENABLE_PIPELINES: return False`
  - In `.env.example`, move all `PIPELINE_*` vars to an `# Optional: pipelines feature` section and comment them out
  - Add a note to `CLAUDE.md` under "Pipelines tab": "Disabled by default. Set `ENABLE_PIPELINES=true` to activate."
  - Remove `networkpolicy-api.yaml` if it was added solely for pipeline-backend egress (check annotations)

  **Acceptance:**
  - With `ENABLE_PIPELINES` unset or `false`, the Pipelines tab is invisible regardless of group membership
  - `PIPELINE_SP_TENANT_ID`, `PIPELINE_SP_CLIENT_ID`, `PIPELINE_SP_CLIENT_SECRET` are not required for `streamlit run app.py` to start
  - Existing pipeline tests still pass (they should set `ENABLE_PIPELINES=true` explicitly via mock or env)

---

### OE-4. Consolidate the four Kubernetes NetworkPolicy files

- [x] **Merge NetworkPolicies into one file** — done. `k8s/networkpolicies.yaml` holds all 4 specs (distinct podSelectors verified: dd-app, dd-api, dd-sync, dd-redis); originals deleted; `azure-pipelines.yml` manifest list updated.

  **Files to merge:**
  - `k8s/networkpolicy.yaml` (app pod)
  - `k8s/networkpolicy-api.yaml` (API pod)
  - `k8s/networkpolicy-sync.yaml` (sync worker pod)
  - `k8s/networkpolicy-redis.yaml` (Redis pod)

  **What to do:**
  - Read all 4 files; verify each has a distinct `spec.podSelector`
  - Create `k8s/networkpolicies.yaml` concatenating all 4 specs separated by `---`
  - Delete the 4 original files
  - If `azure-pipelines.yml` or any CI script references the individual files by name, update those references to `networkpolicies.yaml`

  **Acceptance:**
  - `ls k8s/networkpolicy*.yaml` returns only `networkpolicies.yaml`
  - `kubectl apply --dry-run=client -f k8s/networkpolicies.yaml` exits 0 (or `yamllint k8s/networkpolicies.yaml` if kubectl is unavailable)
  - All 4 NetworkPolicy specs are present in the merged file with their original `spec.podSelector` values unchanged

---

### OE-5. Hard-code sync daemon timing constants; keep only port configurable

- [x] **Reduce sync daemon env var surface** — done. The 5 timing values are module constants in `src/sync/daemon.py`; only `SYNC_HEALTHZ_PORT` remains env-configurable. `.env.example`, runbook, and CLAUDE.md updated.

  **Current env vars in `src/sync/daemon.py` (or `src/config.py`):**
  ```
  SYNC_POLL_ACTIVE_S      → keep as constant: 5
  SYNC_POLL_IDLE_S        → keep as constant: 30
  SYNC_DR_EVERY_N         → keep as constant: 20
  SYNC_STALE_ROW_S        → keep as constant: 300
  SYNC_HEALTHZ_PORT       → keep configurable (port conflicts are real)
  SYNC_HEALTHZ_TIMEOUT_S  → keep as constant: 60
  ```

  **What to do:**
  - In `src/sync/daemon.py`, replace the five `int(os.getenv("SYNC_POLL_ACTIVE_S", "5"))` style reads with module-level constants (`_POLL_ACTIVE_S = 5`, etc.)
  - Keep `SYNC_HEALTHZ_PORT = int(os.getenv("SYNC_HEALTHZ_PORT", "8765"))`
  - Remove the 5 timing vars from `src/config.py` if exported there
  - Remove them from `.env.example`
  - In `docs/runbooks/sync-worker.md`, update the "Tunables" section to list only `SYNC_HEALTHZ_PORT`

  **Acceptance:**
  - `grep -r "SYNC_POLL_ACTIVE_S\|SYNC_POLL_IDLE_S\|SYNC_DR_EVERY_N\|SYNC_STALE_ROW_S\|SYNC_HEALTHZ_TIMEOUT_S" src/ .env.example` returns nothing
  - `SYNC_HEALTHZ_PORT` still works (verify the daemon binds to a custom port when the env var is set)
  - `python -m pytest tests/test_sync_daemon.py -q` passes green

---

### OE-6. Delete per-backend storage test files (depends on OE-1)

- [x] **Remove redundant storage test files** — done alongside OE-1. All 7 `tests/test_storage_*.py` files deleted; the zero-result alert cutoff behavior (the only uncovered application-level logic) was ported to `tests/test_analytics.py`.

  **Files to delete:**
  - `tests/test_storage_cms.py`
  - `tests/test_storage_audit.py`
  - `tests/test_storage_analytics.py`
  - `tests/test_storage_notification.py`
  - `tests/test_storage_pipelines.py`
  - `tests/test_storage_preferences.py`

  **Before deleting:** For each file, scan for any test cases that assert application-level behavior (e.g. "expired CMS posts are excluded," "DuckDB preference upsert is idempotent"). If any such cases exist and aren't covered by the higher-level test files (`test_cms.py`, `test_pipelines.py`, `test_admin.py`), port them there first.

  **What to do:**
  - Run `python -m pytest tests/ -q` before and after deletion to confirm no regressions
  - Delete the 6 files
  - Remove any `conftest.py` fixtures used exclusively by these files

  **Acceptance:**
  - All 6 files are gone
  - `python -m pytest tests/ -q --ignore=tests/test_load_smoke.py --ignore=tests/test_wcag_axe.py --ignore=tests/test_nav_render.py` passes with the same or fewer test failures as before
  - No remaining test file imports from `src.storage.cms_storage`, `src.storage.audit_storage`, etc.

---

## How to use this file with Claude

> "Read TODO.md and complete item #3" — picks up the cards.py split.
>
> "Read TODO.md and complete the next open item" — picks the lowest-numbered
> open item.
>
> "Read TODO.md, run the test suite, then complete items #5 and #6 in one PR" —
> bundles the small follow-ups.

Each item's **Acceptance** section is the contract; if Claude can't satisfy
every bullet, it should stop and ask before merging.
