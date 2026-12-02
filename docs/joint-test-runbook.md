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
| **Table Data API and workers** | Data API maintainer | `WAREHOUSE_BACKEND=synthetic`, Redis, a temporary DuckDB snapshot, `SyntheticUnityCatalogExecutor`, `openapi/v1.json` | Pytest, OpenAPI compatibility, real-Redis replica coordination, and Helm rendering |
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
/Users/nicolasleclerc/github/datadictionnary/.venv311/bin/python -m pip install -r requirements-dev.txt ../data-platform-common/packages/platform-core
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

The joint Compose file includes the Dictionary and Portal, Table Data API on port 8090, its export and snapshot sync workers, and Admin Console. The API and its workers share a dedicated snapshot volume and use a service-specific Redis namespace.

```bash
cd /Users/nicolasleclerc/github/datadictionnary-joint-demo
docker compose -f compose.full-platform.yml up --build -d
docker compose -f compose.full-platform.yml ps -a
docker compose -f compose.full-platform.yml logs --tail 100 dd-portal dd-api dd-app table-data-api table-data-worker table-data-sync admin-console admin-console-ui admin-console-sync
```

Localhost service endpoints:
- Data Portal: `http://localhost:8000`
- Data Dictionary UI: `http://localhost:8501`
- Data Dictionary API: `http://localhost:8080/docs`
- Table Data API & Swagger: `http://localhost:8090/docs`
- Admin Console Streamlit UI at `http://localhost:8010` and its API at `http://localhost:8011`.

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

### Shared Entra authentication pilot

The three browser apps use `platform-core` when `PLATFORM_AUTH_ENABLED=true`. Check out
`feat/common-platform` in the sibling repositories. Build from the parent directory
with Docker Buildx. In staging, use the resulting images for Portal, Admin Console,
and both the Dictionary UI and API workloads.

```powershell
docker buildx build --load --target platform-auth --build-context platform_common=./data-platform-common -t data-portal:auth-pilot ./dataportal
docker buildx build --load --target platform-auth --build-context platform_common=./data-platform-common -t data-dictionary:auth-pilot ./datadictionnary-joint-demo
docker buildx build --load --target platform-auth --build-context platform_common=./data-platform-common -t admin-console:auth-pilot ./admin-console
docker buildx build --load --build-context platform_common=./data-platform-common -t table-data-api:auth-pilot ./table-data-api
```

- Register the browser apps as confidential web apps with HTTPS callback paths
  `/api/v1/auth/callback`. On the Dictionary origin, route `/api/v1/auth/*` to
  FastAPI and the UI and WebSocket paths to Streamlit. Keep the callback URI,
  browser origin, and ingress route aligned. Enable the shared auth setting on
  both Dictionary workloads. Omit callback query strings from proxy and
  application access logs.
- Set `ENABLE_MOCK_AUTH=false`, the tenant ID, and each app's client ID, secret,
  and public callback URI. Console uses its existing `ADMIN_CONSOLE_*` names.
  Consent the delegated Microsoft Graph permission used to resolve group overage.
  Give each app an authenticated Redis TLS connection via `PLATFORM_AUTH_REDIS_URL`
  and `PLATFORM_AUTH_REDIS_PASSWORD` from its own Secret. Use Redis 6.2 or newer
  for atomic state consumption. Restrict each Redis identity to its own
  `platform:auth:<app-name>:<environment>:<tenant-id>:<client-id>:*` keys.
- Configure Portal's `DD_APP_URL`, `DD_API_URL`, and
  `PLATFORM_AUTH_DICTIONARY_SCOPE` such as `api://<dictionary-api-app-id>/Dictionary.Access`.
  Configure and consent this exact delegated scope. Dictionary validates that
  permission by default. Portal and Dictionary can override their own inbound
  scope names with `PLATFORM_AUTH_API_SCOPE`.
- In the Console environment registry, supply per-environment `role_groups`
  and `delegated_scopes`, and use HTTPS downstream service URLs. Assign the
  Entra app roles for the corresponding environment on the receiving APIs.
  Grant admin consent for the Console's downstream delegated permissions. An
  environment with no applicable group mapping grants no Console actions.
  Apply the organization's Conditional Access policy to the Console and the
  protected downstream resources before enabling the pilot.

```yaml
role_groups:
  operations_viewer: ["<staging-viewers-group-object-id>"]
  service_operator: ["<staging-operators-group-object-id>"]
delegated_scopes:
  portal: api://<staging-portal-api-app-id>/Portal.Access
  dictionary_api: api://<staging-dictionary-api-app-id>/Dictionary.Access
  table_data_api: api://<staging-table-api-app-id>/TableData.Admin
```

- For Table Data API v2 tokens, configure `API_AUDIENCE` as the API client ID and
  `API_SCOPE_URI` as the application ID URI used by Swagger. Require MFA through
  the Entra Conditional Access policy. If using an authentication context, set
  `REQUIRED_AUTH_CONTEXT` to that policy's context ID and set `REQUIRE_MFA_AMR=false`.
  For a separate management policy, configure `REQUIRED_ADMIN_AUTH_CONTEXT`.
  Use a v2 token without the required context to verify a `401` claims challenge,
  then request the context in Entra and retry. Check that a caller without the
  required role still receives `403`.
- Approve machine callers in the API workload registry and grant the app-only
  `TableData.Workload.Read` role. Configure `DATABRICKS_WORKLOAD_CLIENT_IDS` as a
  JSON object mapping each Entra service principal object ID to its Databricks
  service principal client ID. For each mapping, Databricks federation policy
  must match the Entra issuer, API audience, and that workload's subject. Confirm
  `idtyp=app` on the Entra workload token. Give each Databricks principal only
  its required warehouse and Unity Catalog privileges. Live async exports remain
  gated pending delegated execution and current-grant revalidation at download.

Verify the pilot in a fresh browser. Sign in to Portal, open a protected
Dictionary table and confirm the link survives the callback without a second
credential prompt. Sign in to Console as a staging operator, run one allowed
action and confirm its actor and correlation ID downstream, then verify a
production action is denied. Finally, query the same table as a delegated user
and two mapped workloads with different Unity Catalog permissions. Verify that
each receives its own rows and masks and that an unmapped or revoked workload
is denied. The synthetic demo continues to use Portal's one-click personas.
Only the admin persona carries into Admin Console.

Synthetic/in-process verification is complete across all 4 repositories. The following items require live Azure/Databricks infrastructure during staging acceptance:

1. **Entra ID tenant app registrations & Conditional Access:** Separate OIDC/API registrations for Portal, Dictionary, Table Data API (`TableData.Read`, `TableData.Admin`, `TableData.Workload.Read`), and Admin Console (`operations_viewer`, `service_operator`, `brand_administrator`, `access_approver`, `admin`). Verify Conditional Access MFA, claims challenges, JWKS, OBO, and logout with the live tenant.
2. **Live Databricks SQL Warehouse & Unity Catalog:** Verify caller-scoped OBO and managed-identity queries against a live UC table protected by row filters, column masks, `BROWSE` vs `SELECT` differentiation, and live grant revocation.
3. **Live Azure API Management (APIM):** Import `table-data-api/apim/openapi-import.yaml`, apply `apim/policy-table-data-api.xml`, and verify Entra sign-in in the APIM Developer Portal.
4. **Live Kubernetes cluster rollout & SAST/SCA gates:** Run `helm lint`/`helm template`/install/upgrade/rollback, PostgreSQL `user_data` HA multi-replica failover, and CI `bandit` + blocking `pip-audit` + container image digest scans.
