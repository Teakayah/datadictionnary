# Test Runbook for the Full Data Platform (Portal, Dictionary, Table Data API, and Admin Console)

Run each command from the repository named in the section using the shared Python 3.11 virtual environment (`/Users/nicolasleclerc/github/datadictionnary/.venv311/bin/python` locally, or Python 3.11 in CI) and Node.js 22+ for frontend builds. Use synthetic data for local tests and a restricted staging catalog for live Entra ID and Unity Catalog sign-off.

## Recorded Source Revisions

| Repository | Local Path | Branch | Recorded Commit (`git rev-parse --short HEAD`) | Notes |
|---|---|---|---|---|
| **Data Dictionary** | `/Users/nicolasleclerc/github/datadictionnary-joint-demo` | `demo/joint-deployment` | `06159db` (+ local working-tree changes) | Primary checkout at `/Users/nicolasleclerc/github/datadictionnary` (`443a68d`) receives synced docs & `TODO.md` |
| **Data Portal** | `/Users/nicolasleclerc/github/dataportal` | `demo/joint-deployment` | `a4744ee` (+ local working-tree changes) | Frontend built offline via `scripts/build_frontend.mjs` |
| **Table Data API** | `/Users/nicolasleclerc/github/table-data-api` | `main` (`HEAD`) | Initialized repository (no commit yet; working tree ready to commit) | Standalone API + async export worker |
| **Admin Console** | `/Users/nicolasleclerc/github/admin-console` | `main` (`HEAD`) | Initialized repository (no commit yet; working tree ready to commit) | Standalone private BFF + React/TS SPA + cross-app ASGI integration suite |

## Maintainer Ownership & Required Evidence

| Suite | Proposed Maintainer | Fixtures & Prerequisites | Required Evidence |
|---|---|---|---|
| **Portal frontend, API, branding, and accessibility** | Portal maintainer | `ENVIRONMENT=development`, `ENABLE_MOCK_AUTH=true`, `DEMO_DATA=true`, temp `USER_DATA_PATH`, Node.js 22+, Playwright Chromium | `build_frontend.mjs` + `node --check`, pytest results, EN/FR parity (`406` keys), WCAG 2.1 AA light/dark traces |
| **Dictionary authorization, storage HA, UI, and catalog** | Dictionary maintainer | `ENVIRONMENT=development`, `ENABLE_MOCK_AUTH=true`, `DEMO_DATA=true`, `DUCKDB_PATH=:memory:`, `PostgresUserDataAdapter` fakes | `scripts/auto_ci.py` (pytest + `md_to_html.py` sync check), persona & grant matrix, `SELECT` vs `BROWSE` preview guard |
| **Table Data API & export worker** | Data API maintainer | `WAREHOUSE_BACKEND=synthetic`, temp SQLite `STATE_DB_PATH`, `SyntheticUnityCatalogExecutor`, `openapi/v1.json` | Pytest results, `scripts/check_openapi_compat.py`, row-filter/PII-mask/cursor/export/worker/quota & K8s/Helm manifest checks |
| **Admin Console & cross-app integration** | Platform & Console maintainers | `ENVIRONMENTS_CONFIG`, temp `STATE_DB_PATH`, in-process `httpx.ASGITransport` across all 4 FastAPI apps, Playwright Chromium | Pytest results (`test_cross_app_integration.py` + unit/UI/manifest tests), `build_frontend.mjs`, EN/FR parity (`181` keys) |
| **Joint & Full-Platform Compose / K8s** | Platform maintainer | Docker Engine (Linux containers) or Kubernetes cluster + `helm` + `kubectl`, `compose.full-platform.yml` | Source revisions/image digests, Compose/Helm logs, install/upgrade/rollback & smoke test outputs |
| **Live Entra ID & Unity Catalog staging** | Identity & data platform maintainers | Staging Entra tenant app registrations, Databricks SQL Warehouse with UC row filters & masks, Azure APIM | Staging config, principal/dataset matrix, allowed/denied/revoked audit correlation IDs |

---

## 1. Data Portal (`/Users/nicolasleclerc/github/dataportal`)

Build the offline React/TypeScript SPA and generate `frontend/src/generated_messages.ts` from `locale/{en,fr}.json` before running tests:

```bash
cd /Users/nicolasleclerc/github/dataportal
node scripts/build_frontend.mjs && node --check frontend/dist/assets/app.js
/Users/nicolasleclerc/github/datadictionnary/.venv311/bin/python -m pytest tests/ --ignore=tests/test_ui_e2e.py -q
```

To run the full browser E2E suite (requires localhost TCP port binding for `uvicorn` + Playwright Chromium):

```bash
/Users/nicolasleclerc/github/datadictionnary/.venv311/bin/python -m pytest tests/ -q
```

- **Coverage:** Auth/session isolation & OIDC callback safety, RBAC, catalog & access requests, versioned branding & WCAG AA contrast validation, scoped `/api/v1/admin/*` contracts (`X-Correlation-ID`, `X-Target-Environment` `409`, `Idempotency-Key`), bundle size budgets, EN/FR key parity (`406` keys), and Playwright ASGI accessibility & EN/FR/Light/Dark checks (`tests/test_accessibility_and_i18n.py`).
- **Known sandbox caveat:** `tests/test_ui_e2e.py` spawns a live `uvicorn` subprocess on `127.0.0.1` and fails in restricted sandboxes that disallow local TCP port binding (`RuntimeError: Live server did not become ready in time.`). Run it in CI or an unsandboxed host with Chromium installed (`python -m playwright install --with-deps chromium` on Linux).

---

## 2. Data Dictionary (`/Users/nicolasleclerc/github/datadictionnary-joint-demo`)

Run the repository CI wrapper, which runs pytest (excluding load, live-server axe/nav suites) and verifies generated HTML documentation sync:

```bash
cd /Users/nicolasleclerc/github/datadictionnary-joint-demo
/Users/nicolasleclerc/github/datadictionnary/.venv311/bin/python scripts/md_to_html.py
/Users/nicolasleclerc/github/datadictionnary/.venv311/bin/python scripts/auto_ci.py
```

- **Standard pytest command (equivalent to `auto_ci.py`):**

```bash
/Users/nicolasleclerc/github/datadictionnary/.venv311/bin/python -m pytest tests/ --ignore=tests/load --ignore=tests/test_load_smoke.py --ignore=tests/test_wcag_axe.py --ignore=tests/test_nav_render.py -q
```

- **Separate suites:**
  - Browser accessibility & nav render: `.github/workflows/accessibility.yml` (`tests/test_wcag_axe.py`, `tests/test_nav_render.py`) against a running Streamlit server.
  - Load tests: `tests/load/` and `tests/test_load_smoke.py` (keep load benchmarks separate from unit test reports).
- **Coverage:** MSAL per-session token cache isolation & deep-link OIDC restoration, API/MCP JWKS `kid` refresh & OBO Graph overage, UC principal OID reconciliation, `SELECT`-only Data Preview guard, `PostgresUserDataAdapter` HA storage & `SKIP LOCKED` queue tests, scoped `/api/v1/admin/*` endpoints, search pagination/facets, unified editor validation, UC-backed glossary, brand/theme consumer, air-gapped fonts, EN/FR key parity (`508` keys), and Helm/K8s/Redis security validation.

---

## 3. Table Data API (`/Users/nicolasleclerc/github/table-data-api`)

Run the unit/integration test suite and the OpenAPI v1 backwards-compatibility contract check:

```bash
cd /Users/nicolasleclerc/github/table-data-api
/Users/nicolasleclerc/github/datadictionnary/.venv311/bin/python -m pytest tests/ -q
/Users/nicolasleclerc/github/datadictionnary/.venv311/bin/python scripts/check_openapi_compat.py
```

- **Coverage:** Fail-closed startup config, RS256 JWKS `kid`-miss refresh, tenant/issuer/audience/scope/MFA enforcement, Entra OBO & Databricks SQL Statement executor, workload identity mapping, synthetic UC row filters & PII column masks, dynamic grant revocation, parameterized filter AST SQL-injection rejection, HMAC-SHA256 cursor tampering/expiry/ownership & cross-replica pagination, async JSONL/CSV exports + standalone `src.worker` + grant re-verification + TTL cleanup + timeout/cancellation + `429`/`503` backpressure, scoped `/api/v1/admin/*` RBAC/`409`/idempotency/audit correlation, OpenAPI v1 compatibility (`19` paths in `openapi/v1.json`), Swagger PKCE & `/api/v1/developer/onboarding`, and Helm/K8s/APIM validation.

---

## 4. Admin Console & Cross-App Integration (`/Users/nicolasleclerc/github/admin-console`)

Build the offline frontend bundle (compiling `locale/{en,fr}.json` into `frontend/src/generated_messages.ts`) and run all Console unit, UI/a11y, manifest, and cross-app ASGI integration tests:

```bash
cd /Users/nicolasleclerc/github/admin-console
node scripts/build_frontend.mjs && node --check frontend/dist/assets/app.js
/Users/nicolasleclerc/github/datadictionnary/.venv311/bin/python -m pytest tests/ -q
```

- **Cross-app end-to-end suite (`tests/test_cross_app_integration.py`):** Wires all 4 real FastAPI apps (`dataportal`, `datadictionnary-joint-demo`, `table-data-api`, `admin-console`) in-process via `httpx.ASGITransport` with isolated temp databases (zero TCP port binding) and verifies:
  1. Live `/api/v1/admin/status` aggregation across all 3 downstream services.
  2. Partial outage isolation retaining `last_successful_at` on the unavailable panel while healthy panels stay unaffected.
  3. `brand_administrator` preview, publish, and restore flow reflected on Portal `GET /api/v1/brand/active` with matching `X-Correlation-ID` in both audit logs.
  4. `access_approver` Portal access-request approval and Table Data API dataset policy + workload registration with `Idempotency-Key` replay safety and audit correlation.
  5. `service_operator` Portal PBI sync, Dictionary groups-cache flush, and Table Data API export cancellation.
  6. `operations_viewer` `403` denial on all mutating endpoints and `409` rejection on wrong-environment writes (both pre-dispatch and downstream).
- **Standalone CI note:** `tests/test_cross_app_integration.py` skips automatically if sibling repositories are absent in a single-repo CI checkout, while running whenever all 4 repositories are checked out together.

---

## 5. Joint & Full-Platform Docker Compose

### Joint Portal + Dictionary Demo (`compose.joint-demo.yml`)

```powershell
cd C:\path\to\datadictionnary-joint-demo
.\scripts\start-joint-demo.ps1
docker compose -f compose.joint-demo.yml ps -a
docker compose -f compose.joint-demo.yml exec -T dd-api python scripts/check_joint_demo.py --portal http://dd-portal:8000 --dictionary-api http://dd-api:8080
docker compose -f compose.joint-demo.yml exec -T -e DUCKDB_USER_DATA_PATH=/tmp/handoff-test.duckdb dd-app python -m scripts.check_demo_handoff --portal http://dd-portal:8000
python scripts/check_demo_handoff_browser.py --portal http://localhost:8000
```

### Full 4-App Platform Stack (`compose.full-platform.yml`)

Links `dd-seed`, `dd-redis`, `dd-api` (`:8080`), `dd-portal` (`:8000`), `dd-app` (`:8501`), `table-data-api` (`:8090`), `table-data-worker`, and `admin-console` (`:8010`) using `compose.environments.yaml` and non-secret development defaults:

```bash
cd /Users/nicolasleclerc/github/datadictionnary-joint-demo
docker compose -f compose.full-platform.yml up --build -d
docker compose -f compose.full-platform.yml ps -a
docker compose -f compose.full-platform.yml logs --tail 100 dd-portal dd-api dd-app table-data-api table-data-worker admin-console
```

Localhost service endpoints:
- Data Portal: `http://localhost:8000`
- Data Dictionary UI: `http://localhost:8501`
- Data Dictionary API: `http://localhost:8080/docs`
- Table Data API & Swagger: `http://localhost:8090/docs`
- Admin Console: `http://localhost:8010`

---

## 6. Kubernetes & Production Release

- Joint chart guide: `charts/joint-deployment/README.md` (Dictionary + Portal showcase and production profiles).
- Individual charts:
  - Dictionary: `datadictionnary-joint-demo/charts/data-dictionary/` (enforces `userDataBackend=postgres` whenever `replicas > 1`, Redis `--requirepass` + TLS options).
  - Portal: `dataportal/charts/data-portal/`
  - Table Data API: `table-data-api/charts/table-data-api/` (independent `api` & `worker` Deployments, HPAs, PDBs, NetworkPolicy).
  - Admin Console: `admin-console/charts/admin-console/` (private Ingress, private-CIDR NetworkPolicy, non-root `SecurityContext`).
- Verify fresh install, `helm upgrade`, `helm rollback`, and preference persistence across pod restarts in a live cluster before production sign-off.

---

## 7. Remaining Live-Cloud Staging Sign-Off Checklist

Synthetic/in-process verification is complete across all 4 repositories. The following items require live Azure/Databricks infrastructure during staging acceptance:

1. **Entra ID tenant app registrations & Conditional Access:** Separate OIDC/API registrations for Portal, Dictionary, Table Data API (`TableData.Read` + `TableData.Workload.Read`), and Admin Console (`operations_viewer`, `service_operator`, `brand_administrator`, `access_approver`, `admin`), MFA `amr` policy, and live JWKS/OBO/logout verification.
2. **Live Databricks SQL Warehouse & Unity Catalog:** Verify caller-scoped OBO and managed-identity queries against a live UC table protected by row filters, column masks, `BROWSE` vs `SELECT` differentiation, and live grant revocation.
3. **Live Azure API Management (APIM):** Import `table-data-api/apim/openapi-import.yaml`, apply `apim/policy-table-data-api.xml`, and verify Entra sign-in in the APIM Developer Portal.
4. **Live Kubernetes cluster rollout & SAST/SCA gates:** Run `helm lint`/`helm template`/install/upgrade/rollback, PostgreSQL `user_data` HA multi-replica failover, and CI `bandit` + blocking `pip-audit` + container image digest scans.
