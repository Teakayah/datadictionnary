# Test Runbook for the Full Data Platform (Common Platform: Portal, Dictionary, Table Data API, and Admin Console)

Run each command from the repository named in the section using the shared Python 3.11 virtual environment (`/Users/nicolasleclerc/github/datadictionnary/.venv311/bin/python` locally, or Python 3.11 in CI). All four applications standardize on **Python 3.11 + Streamlit (`platform-ui`) + FastAPI (`platform-core`) + Entra ID (MSAL) + Redis (write-behind overlay & `stream:pending_sync`) + Read-Only DuckDB snapshots + SQL Data Warehouse write-back + `charts/platform-app`**. Use synthetic data for local tests and a restricted staging catalog for live Entra ID and Unity Catalog sign-off.

## Recorded Source Revisions & Verification Results (`feat/common-platform`)

| Repository | Local Path | Branch | Recorded Commit (`git rev-parse --short HEAD`) | Verified Gate & Test Count |
|---|---|---|---|---|
| **Common Platform** | `/Users/nicolasleclerc/github/data-platform-common` | `feat/common-platform` | `0988260` | `pytest tests/ -q`: **34 passed, 2 skipped** (`REDIS_SERVER_BIN` / `helm` CLI optional) |
| **Table Data API** | `/Users/nicolasleclerc/github/table-data-api` | `feat/common-platform` | `b6842a1` | `pytest tests/ -q`: **33 passed, 2 skipped** (`redis-server` / `helm` CLI optional) + `check_openapi_compat.py` **PASSED (19 paths)** |
| **Admin Console** | `/Users/nicolasleclerc/github/admin-console` | `feat/common-platform` | `2c9e44d` | `pytest tests/ -q`: **45 passed, 2 skipped** (`redis-server` / `helm` CLI optional; includes **7/7** in `test_cross_app_integration.py`) |
| **Data Portal** | `/Users/nicolasleclerc/github/dataportal` | `feat/common-platform` | `11b6abb` | `pytest tests/ -q`: **79 passed, 0 failed, 0 skipped** |
| **Data Dictionary** | `/Users/nicolasleclerc/github/datadictionnary-joint-demo` | `feat/common-platform` | `713dcf1` (Phase 5 baseline; Phase 6 audit/docs commit on `HEAD`) | `scripts/auto_ci.py`: **1404 passed, 1 skipped** + `md_to_html.py` HTML sync clean (primary checkout `/Users/nicolasleclerc/github/datadictionnary` @ `443a68d` receives synced docs & `TODO.md`) |

## Maintainer Ownership & Required Evidence

| Suite | Proposed Maintainer | Fixtures & Prerequisites | Required Evidence |
|---|---|---|---|
| **Common platform (`platform-core`, `platform-ui`, `charts/platform-app`)** | Platform maintainer | `InMemoryRedisClient` / optional `REDIS_SERVER_BIN`, temp DuckDB snapshots, `InMemoryWarehouseSink`, optional `helm` CLI | Pytest results (`test_write_behind_and_sync_worker.py`, `test_auth_msal_and_jwt.py`, `test_helm_and_workflows.py`), Ruff, Bandit, dependency audit |
| **Portal UI, API, branding, and write-behind** | Portal maintainer | `ENVIRONMENT=development`, `ENABLE_MOCK_AUTH=true`, `DEMO_DATA=true`, `InMemoryRedisClient`, temp `USER_DATA_PATH` RO DuckDB | Pytest results (`AppTest` UI, EN/FR parity `406` keys, WCAG brand contrast, `charts/platform-app` manifest rendering, write-behind + `SnapshotOutOfDate` reload) |
| **Dictionary authorization, write-behind, UI, and catalog** | Dictionary maintainer | `ENVIRONMENT=development`, `ENABLE_MOCK_AUTH=true`, `DEMO_DATA=true`, `DUCKDB_PATH=:memory:`, `DictionaryWriteBehindRuntime` | `scripts/auto_ci.py` (pytest + `md_to_html.py` sync check), persona & grant matrix, `SELECT` vs `BROWSE` preview guard, EN/FR parity (`508` keys) |
| **Table Data API and workers** | Data API maintainer | `WAREHOUSE_BACKEND=synthetic`, `InMemoryRedisClient` / Redis, temp RO DuckDB snapshot, `SyntheticUnityCatalogExecutor`, `openapi/v1.json` | Pytest, OpenAPI compatibility (`19` paths), multi-replica cursor/overlay coordination, `PlatformSyncWorker` + export worker tests, `charts/platform-app` rendering |
| **Admin Console & cross-app integration** | Platform & Console maintainers | `ENVIRONMENTS_CONFIG`, `InMemoryRedisClient`, temp `SNAPSHOT_DB_PATH` RO DuckDB, in-process `httpx.ASGITransport` across all 4 FastAPI apps | Pytest results (`test_cross_app_integration.py` + Streamlit `AppTest` UI/a11y + `charts/platform-app` manifest tests), EN/FR parity (`191` keys) |
| **Joint & Full-Platform Compose / K8s** | Platform maintainer | Docker Engine or Kubernetes cluster + `helm` + `kubectl`, `compose.full-platform.yml`, `charts/platform-app` consumers | Source revisions/image digests, Compose/Helm logs, install/upgrade/rollback & smoke test outputs |
| **Live Entra ID & Unity Catalog staging** | Identity & data platform maintainers | Staging Entra tenant app registrations, Databricks SQL Warehouse with UC row filters & masks, Azure APIM | Staging config, principal/dataset matrix, allowed/denied/revoked audit correlation IDs |

---

## 0. Common Platform (`data-platform-common`)

Verify `platform-core`, `platform-ui`, `platform-constraints.txt`, and `charts/platform-app` consumer rendering:

```bash
cd /Users/nicolasleclerc/github/data-platform-common
/Users/nicolasleclerc/github/datadictionnary/.venv311/bin/python -m pytest tests/ -q
```

- **Coverage:** `WriteBehindStore` + `ReadOnlyDuckDBManager` + `PlatformSyncWorker` (DLQ, concurrent snapshot pruning, `DatabricksSQLWarehouseSink` identifier whitelisting & parameterized SQL), `ThemePreferenceStore`, `AdminAuditStore`, `IdempotencyGuard`, `BrowserAuth` / MSAL PKCE + JWKS validation, `EntraJWTValidator.resolve_entra_groups` + `flush_entra_groups_cache`, `platform_ui` CSS/header/branding helpers, and `charts/platform-app` schema/NetworkPolicy validation.

## 0b. Table Data API Publishing, Entra ID Catalog Permissions & Daily Cache Verification

Run the updated cross-repo unit, contract, and end-to-end integration gates:

```bash
cd /Users/nicolasleclerc/github/table-data-api
/Users/nicolasleclerc/github/datadictionnary/.venv311/bin/python -m pytest -q
/Users/nicolasleclerc/github/datadictionnary/.venv311/bin/python scripts/check_openapi_compat.py
/Users/nicolasleclerc/github/datadictionnary/.venv311/bin/python scripts/apim_publish_check.py

cd /Users/nicolasleclerc/github/admin-console
/Users/nicolasleclerc/github/datadictionnary/.venv311/bin/python -m pytest tests/test_cross_app_integration.py -k test_cross_app_catalog_publish_entra_warmup_cache_hit_and_monitor -q
```

- **Verified 3-app end-to-end flow:** Data Dictionary catalog/SELECT permission lookup (`BROWSE`-only excluded) -> Admin Console dataset publish -> Preflight readiness pass -> Entra ID fail-closed discovery & `403` enforcement -> Daily Blue/Green cache refresh -> Warmed cache `X-Cache: HIT` (zero SQL Warehouse executions) -> `02 Data APIs → Cache & Monitoring` hit-rate & warehouse-offload telemetry.

---

## Phase 4–7 deployment gates

### Windows demo

On the VM, use Docker Compose with Linux containers. Start Portal and Dictionary from the Dictionary checkout with PowerShell.

```powershell
.\scripts\start-joint-demo.ps1
```

The script uses sibling Portal and shared-platform checkouts or clones the matching feature branches if absent and accessible. The first start generates 2,400 sample tables. Portal opens at `http://localhost:8000` and Dictionary opens at `http://localhost:8501`. The joint mock persona session lives in Redis. These bindings are for local access on the VM.

For a fresh four-app setup, run these commands from an empty parent folder on the Windows VM. The first build uses the five matching source branches. Stop any older stack using the same local ports before starting this one.

```powershell
git clone --branch feat/common-platform https://github.com/Teakayah/datadictionnary.git
git clone --branch feat/common-platform https://github.com/Teakayah/dataportal.git
git clone --branch feat/common-platform https://github.com/Teakayah/data-platform-common.git
git clone --branch feat/common-platform https://github.com/Teakayah/table-data-api.git
git clone --branch feat/common-platform https://github.com/Teakayah/admin-console.git
Set-Location datadictionnary
docker compose -f compose.full-platform.yml config -q
docker compose -f compose.full-platform.yml up --build --wait --wait-timeout 600
docker compose -f compose.full-platform.yml ps -a
```

The one-time `dd-seed` and `table-data-snapshot-init` containers should show `Exited (0)`. The snapshot initializer prepares the named volume for the Table Data API sync worker and also repairs ownership on volumes from earlier demo runs. Open [Portal](http://localhost:8000), [Dictionary](http://localhost:8501), [Admin Console](http://localhost:8010), and [Table Data API Swagger](http://localhost:8090/docs) on the VM. Verify catalog access across the five demo personas with:

```powershell
docker compose -f compose.full-platform.yml exec -T dd-api python scripts/check_joint_demo.py --portal http://dd-portal:8000 --dictionary-api http://dd-api:8080
```

### Updating an existing Windows demo

From the parent folder containing the five checkouts, update each source branch
and rebuild the full stack. The commands preserve existing named volumes.

```powershell
$repos = @("data-platform-common", "dataportal", "datadictionnary", "table-data-api", "admin-console")
foreach ($repo in $repos) {
    git -C $repo switch feat/common-platform
    if ($LASTEXITCODE -ne 0) { throw "Could not switch $repo" }
    git -C $repo pull --ff-only origin feat/common-platform
    if ($LASTEXITCODE -ne 0) { throw "Could not update $repo" }
}
Set-Location datadictionnary
docker compose -f compose.full-platform.yml up --build --wait --wait-timeout 600
docker compose -f compose.full-platform.yml ps -a
```

Use the same hostname for all app URLs and stop any different demo stack
occupying the ports. After the stack is healthy, open the UIs directly as
well as through Portal and verify theme, language, persona permissions, and
preview access. If Python with the development dependencies and Chromium is
available on the VM, run the paired browser benchmark from Dictionary.

```powershell
python scripts/performance/search_browser.py --check-fragments --check-workspaces --trace-launch --samples 5
```

### Staging and production release

1. **Publish and verify the release sources.** Publish the matching shared workflow ref and application branches. Set the repository Actions variable `PLATFORM_COMMON_REF` to the same published Shared Platform commit SHA for Dictionary, Portal, Admin Console, and Table Data API. The joint verification workflow also accepts an explicit shared revision and separate companion revisions for testing the release sources together. Set `PLATFORM_COMMON_TOKEN` and `PORTAL_READ_TOKEN` for private checkouts and `GHCR_TOKEN` for the configured release image repositories. Run the per-repo CI, the joint deployment workflow, and the reusable CD build and scan jobs. Record every application image digest. Portal and Dictionary's release verification workflow accepts digests for the exact pair. Table Data API and Admin Console have their own releases.
2. **Supply site values.** Use reviewed Helm overrides for DNS, TLS, network policies, workload identities, storage class, and Secret references. A deploy run in Portal and Dictionary requires `HELM_SITE_VALUES_B64` for the cluster-specific overrides and `KUBE_CONFIG` for cluster access. Use [a maintained Gateway or Ingress controller](https://kubernetes.io/blog/2026/01/29/ingress-nginx-statement/). Disable the built-in Ingress resources if you provide routes separately and permit the gateway namespace and required backend ports in NetworkPolicy. Verify Streamlit WebSocket routing and affinity, HTTPS callbacks on each app's own origin, and private access to administrative routes.
3. **Provision the backing services.** Use durable Redis over TLS with authentication, a no-eviction policy, and backup and recovery. Scope access per application in staging and production. Use a read-write-many snapshot volume for each application that uses replicas. Create each application's durable tables in its own warehouse schema using its `sql/create-sync-tables.sql`. Portal requires `warehouseSync` values for the hostname, HTTP path, catalog, schema and Secret reference. Dictionary requires `WAREHOUSE_SYNC_CATALOG`, `WAREHOUSE_SYNC_SCHEMA` and the Databricks connection secret referenced by the chart. Run the Dictionary metadata sync before testing readiness. Portal requires a real Dictionary HTTPS origin and the delegated `Dictionary.Access` scope in `PLATFORM_AUTH_DICTIONARY_SCOPE`.
4. **Verify the cutover and recovery.** Before moving an existing installation, put writers in maintenance mode, back up the warehouse, snapshots, Redis, and previous pending jobs. Reconcile records in the old shared stream and overlays against the source application and warehouse before retiring the old keys. Validate authorized and denied personas across search, schema health, previews, and data access. In staging, demonstrate two replicas sharing writes, restore from a tested snapshot, and run install, upgrade and rollback while confirming a test pin and audit event survive. Verify the 2,400-table demo startup on the Windows host.
5. **Collect release security evidence.** Attach the blocking dependency and image scans to the release digests. Verify live Entra SSO, MFA and app roles, Unity Catalog grants and masking, workload identity, and APIM developer onboarding and throttling. Collect security-team approval before deploying to production.

### Phase 6 rollout evidence

#### Four-app rehearsal from local source

The rehearsal can run before Shared Platform, Admin Console, and Table Data API have hosted repositories. Place the five checkouts side by side. On Linux or in WSL with a Linux Docker engine and Buildx, install `kind`, `helm`, `kubectl`, Python 3, and Git. From the Dictionary checkout, run:

```bash
bash scripts/rehearse_phase6.sh
```

The runner uses `../dataportal`, `../data-platform-common`, `../table-data-api`, and `../admin-console` by default. Use `PORTAL_SOURCE`, `PLATFORM_COMMON_SOURCE`, `TABLE_DATA_API_SOURCE`, or `ADMIN_CONSOLE_SOURCE` to override the checkout locations. It builds the four application images and deploys the joint release, the Table Data API release, and the Admin Console release to an isolated single-node cluster. It runs the recovery checks, then removes the cluster it created. The runner prints the evidence directory with logs, source revisions, and local image IDs. Use a Docker engine with no existing kind cluster named `joint`.

The companion checks verify that Admin Console can reach all three application APIs. They create a synthetic dataset policy through the Console, reject a viewer's write, check an idempotent replay, and verify that the correlated audit records reach both snapshots. They also complete a Finance export and verify that it preserves row filtering and email masking through restart, upgrade, and rollback. The kind profile uses same-node storage. Staging and production use the existing ReadWriteMany export requirement. [Kubernetes volume access modes](https://kubernetes.io/docs/concepts/storage/persistent-volumes/#access-modes)

On December 2, 2026, the four-app rehearsal passed on a single-node Linux ARM64 kind cluster. All four images built from the local checkouts. The joint release seeded 2,400 tables and matched catalog access for all five personas. The demo sign-in check confirmed Finance access, denied HR access to the Finance table, and rejected reuse of the handoff code. The Portal pin and Dictionary audit event survived the Redis AOF restart, snapshot publication, and rollback. The companion releases preserved their audit records and the masked Finance export through sync-worker restarts and rollback. All three Helm releases exercised a configuration upgrade with their original images. The evidence directory contains `source-revisions.txt`, `image-ids.txt`, `kubernetes-recovery.log`, and `companions-recovery.log`.

Once companion repositories are available, the **Verify joint deployment** workflow runs this extension when both companion repository inputs are supplied. For private checkouts, configure `COMPANIONS_READ_TOKEN`. The default branch push runs the Portal and Dictionary rehearsal.

#### Staging evidence with published images

The application CD workflows attach `platform-release-evidence` after publishing a scanned image. `image.json` identifies the digest and both build source revisions. For a deploy run, `rollout.json` lists the ready Deployments and Pods that use that exact digest. Review the evidence for all four apps. Where a manifest digest resolves to a platform-specific image, the Pod's runtime image ID can differ. The check compares the immutable image reference on the Pod and records the observed runtime ID.

Provide each caller's registry credentials and private source checkout token. Supply `HELM_SITE_VALUES_B64` for all four apps. Portal and Dictionary map `KUBE_CONFIG` to the reusable workflow. Admin Console and Table Data API inherit `KUBECONFIG_B64` directly. Dictionary's manual CD now offers `staging` with the live values profile. For the joint package, select the Dictionary source revision that built the image and supply `portal_ref` and `platform_common_ref` from the image evidence. The package workflow checks those source revisions against the pulled image labels before smoke testing the pair.

The joint deployment workflow rehearses recovery in a disposable, single-node kind cluster with development authentication. It records a fresh Portal pin and a Dictionary audit event with the workers stopped, checks both API replicas, restarts Redis against its AOF volume, and reads both records from the published DuckDB files after restarting the workers. It then runs Helm upgrade and rollback and checks the records again. Download `kubernetes-recovery.log` from `joint-deployment-reports`. The chart upgrade in this rehearsal changes configuration. Repeat install, upgrade between distinct approved image digests, and rollback on the staging cluster to exercise the release images and staging storage.

To recheck the deployed digest independently with read-only Kubernetes access, run the shared-platform verifier from its checkout. Set `STAGING_CONTEXT` to the intended kubeconfig context and `APPROVED_PORTAL_IMAGE` to the full image digest reference from `image.json`. For Portal, run:

```bash
python3 scripts/verify_deployment.py --context "$STAGING_CONTEXT" \
  --namespace data-dictionary --release dd-portal \
  --image "$APPROVED_PORTAL_IMAGE" \
  --components api app sync-worker --output portal-staging-rollout.json
```

Use the release's configured namespace and components for the other apps. Use `api app sync-worker` for Dictionary, `api ui sync-worker` for Admin Console, and `api worker sync-worker` for Table Data API. Keep the image and rollout evidence for the baseline, upgrade, and rollback revisions.

### Local verification of the Phase 4–7 changes

The five application and shared-package suites passed locally, with line coverage ranging from 85% to 91%. The four-app replica test used a single real Redis instance. Helm lint and render passed for each application and both joint profiles. Docker Compose validated the demo definitions and the release override. On local processes, Chromium passed both directions of demo sign-in and shared sign-out using the generated 2,400-table catalog. The joint API check confirmed that all five personas saw the same authorized tables in Portal and Dictionary, and that search and table details enforced access. These runs establish the local evidence for the staging gates above.

## 1. Data Portal (`/Users/nicolasleclerc/github/dataportal`)

Run the standardized Streamlit + FastAPI Portal suite (zero Node/Vite build step):

```bash
cd /Users/nicolasleclerc/github/dataportal
/Users/nicolasleclerc/github/datadictionnary/.venv311/bin/python -m pytest tests/ -q
```

- **Coverage:** `platform_core` auth/session isolation & OIDC callback safety, RBAC, catalog & access requests across all 13 `PORTAL_DURABLE_TABLES` on Redis write-behind + RO DuckDB snapshots + `PlatformSyncWorker`, `SnapshotOutOfDate` auto-reload on `list_admin_audit`, versioned branding & WCAG AA contrast validation, scoped `/api/v1/admin/*` contracts (`X-Correlation-ID`, `X-Target-Environment` `409`, `Idempotency-Key`), Streamlit `AppTest` UI flows (`tests/test_ui_e2e.py`), EN/FR key parity (`406` keys), and `charts/platform-app` Helm rendering.

---

## 2. Data Dictionary (`/Users/nicolasleclerc/github/datadictionnary-joint-demo`)

Run the repository CI wrapper, which runs pytest (excluding load and live-server axe/nav suites) and verifies generated HTML documentation sync:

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
- **Coverage:** MSAL per-session token cache isolation & deep-link OIDC restoration, API/MCP JWKS `kid` refresh & OBO Graph overage, UC principal OID reconciliation, `SELECT`-only Data Preview guard, all 12 durable Dictionary tables + `admin_audit_events` on `DictionaryWriteBehindRuntime` (Redis overlay + `stream:pending_sync` + RO DuckDB snapshots + `PlatformSyncWorker`), scoped `/api/v1/admin/*` endpoints (`SnapshotOutOfDate` reload), search pagination/facets, unified editor validation, UC-backed glossary, `platform_ui` brand/theme consumer, air-gapped fonts, EN/FR key parity (`508` keys), and `charts/platform-app` NetworkPolicy/CIDR/Redis security validation.

---

## 3. Table Data API (`/Users/nicolasleclerc/github/table-data-api`)

Run the unit/integration test suite and the OpenAPI v1 backwards-compatibility contract check:

```bash
cd /Users/nicolasleclerc/github/table-data-api
/Users/nicolasleclerc/github/datadictionnary/.venv311/bin/python -m pytest tests/ -q
/Users/nicolasleclerc/github/datadictionnary/.venv311/bin/python scripts/check_openapi_compat.py
```

- **Coverage:** Fail-closed startup config, RS256 JWKS `kid`-miss refresh, tenant/issuer/audience/scope/MFA enforcement, Entra OBO & Databricks SQL Statement executor, workload identity mapping, synthetic UC row filters & PII column masks, dynamic grant revocation, fail-closed `PUT /api/v1/admin/grants` gate, parameterized filter AST SQL-injection rejection, HMAC-SHA256 cursor tampering/expiry/ownership & cross-replica pagination, Redis write-behind + RO DuckDB snapshot rehydration + `PlatformSyncWorker`, async JSONL/CSV exports + artifact path containment + standalone `src.worker` + `429`/`503` backpressure, scoped `/api/v1/admin/*` RBAC/`409`/idempotency/audit correlation, OpenAPI v1 compatibility (`19` paths in `openapi/v1.json`), Swagger PKCE & `/api/v1/developer/onboarding`, and `charts/platform-app` Helm/APIM validation.

---

## 4. Admin Console & Cross-App Integration (`/Users/nicolasleclerc/github/admin-console`)

Run all Console unit, Streamlit `AppTest` UI/a11y, `charts/platform-app` manifest, and cross-app + multi-replica ASGI integration tests (zero Node build step):

```bash
cd /Users/nicolasleclerc/github/admin-console
/Users/nicolasleclerc/github/datadictionnary/.venv311/bin/python -m pytest tests/ -q
```

- **Cross-app & multi-replica end-to-end suite (`tests/test_cross_app_integration.py`):** Wires all 4 real FastAPI apps (`dataportal`, `datadictionnary-joint-demo`, `table-data-api`, `admin-console`) in-process via `httpx.ASGITransport` + `InMemoryRedisClient` + `ReadOnlyDuckDBManager` + `PlatformSyncWorker` (`InMemoryWarehouseSink`) with isolated temp snapshots (zero TCP port binding) and verifies:
  1. **Demo session handoff:** Admin Console reuses only the `admin` Portal demo session cookie and enforces CSRF on logout.
  2. **Live cross-app overview & partial outage:** `/api/v1/console/overview` aggregates all 3 downstream services and isolates partial outages while retaining `last_successful_at` on the unavailable panel.
  3. **Branding lifecycle:** `brand_administrator` preview, publish, and restore flow reflected on Portal `GET /api/v1/brand/active` with matching `X-Correlation-ID` across audit logs.
  4. **Access & governance approvals:** `access_approver` Portal access-request approval and Table Data API dataset policy + workload registration with `Idempotency-Key` replay safety and audit correlation.
  5. **Operator actions:** `service_operator` Portal PBI sync, Dictionary groups-cache flush, and Table Data API export cancellation.
  6. **RBAC & environment isolation:** `operations_viewer` `403` denial on all mutating endpoints and `409` rejection on wrong-environment writes (both pre-dispatch and downstream).
  7. **Multi-replica write-behind round-trip across all 4 apps:** Write on Replica 1 -> instant merged read on Replica 2 (Redis overlay + RO DuckDB) -> `PlatformSyncWorker` (`InMemoryWarehouseSink`) drains `stream:pending_sync` -> `XACK` clears PEL -> RO DuckDB snapshot rebuild -> Redis overlay pruned -> Replica 2 auto-reloads `SnapshotOutOfDate` -> fresh pod with empty Redis rehydrates cleanly from the RO DuckDB snapshot.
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

The joint Compose file builds all 4 standardized Python 3.11 + Streamlit + FastAPI images with the `platform_common` build context (`../data-platform-common`), backed by shared Redis (`dd-redis`), read-only DuckDB snapshots, and singleton `PlatformSyncWorker` containers (`dd-sync-worker`, `table-data-sync`, `admin-console-sync`, `dd-portal-sync`).

```bash
cd /Users/nicolasleclerc/github/datadictionnary-joint-demo
docker compose -f compose.full-platform.yml up --build -d
docker compose -f compose.full-platform.yml ps -a
docker compose -f compose.full-platform.yml logs --tail 100 dd-portal dd-portal-ui dd-portal-sync dd-api dd-app dd-sync-worker table-data-api table-data-worker table-data-sync admin-console admin-console-ui admin-console-sync
```

Localhost service endpoints:
- Data Portal (Streamlit UI + FastAPI API): `http://localhost:8000`
- Data Dictionary UI: `http://localhost:8501`
- Data Dictionary API: `http://localhost:8080/docs`
- Table Data API & Swagger: `http://localhost:8090/docs`
- Admin Console Streamlit UI at `http://localhost:8010` and its API at `http://localhost:8011`.

---

## 6. Kubernetes & Production Release

- Shared library chart: `data-platform-common/charts/platform-app/` (consumed by all 4 application charts).
- Individual charts:
  - Dictionary: `datadictionnary-joint-demo/charts/data-dictionary/` (Redis write-behind + singleton sync worker + RO DuckDB, NetworkPolicy CIDR/component scoping, Redis `--requirepass` + TLS options).
  - Portal: `dataportal/charts/data-portal/` (Streamlit UI + FastAPI API + singleton sync worker on `charts/platform-app`).
  - Table Data API: `table-data-api/charts/table-data-api/` (`api`, `export-worker`, and `sync-worker` components on `charts/platform-app`, HPAs, PDBs, NetworkPolicy, `REQUIRE_MFA_AMR: "true"`).
  - Admin Console: `admin-console/charts/admin-console/` (private Ingress, scoped `admin-console-api` NetworkPolicy, Streamlit UI + API + singleton sync worker on `charts/platform-app`).
- Verify `helm lint`, `helm template`, fresh install, `helm upgrade`, `helm rollback`, and Redis overlay + RO DuckDB snapshot persistence across pod restarts in a live cluster before production sign-off.

---

## 7. Remaining Live-Cloud Staging Sign-Off Checklist

### Shared Entra authentication pilot

The browser apps use `platform-core` when `PLATFORM_AUTH_ENABLED=true`. Check out `feat/common-platform` in all 5 repositories and build from the parent directory with Docker Buildx (`--build-context platform_common=./data-platform-common`):

```powershell
docker buildx build --load --target platform-auth --build-context platform_common=./data-platform-common -t data-portal:auth-pilot ./dataportal
docker buildx build --load --target platform-auth --build-context platform_common=./data-platform-common -t data-dictionary:auth-pilot ./datadictionnary-joint-demo
docker buildx build --load --target platform-auth --build-context platform_common=./data-platform-common -t admin-console:auth-pilot ./admin-console
docker buildx build --load --build-context platform_common=./data-platform-common -t table-data-api:auth-pilot ./table-data-api
```

- Register the browser apps as confidential web apps with HTTPS callback paths `/api/v1/auth/callback`. On the Dictionary origin, route `/api/v1/auth/*` to FastAPI and the UI and WebSocket paths to Streamlit. Keep the callback URI, browser origin, and ingress route aligned. Enable the shared auth setting on both Dictionary workloads. Omit callback query strings from proxy and application access logs.
- Set `ENABLE_MOCK_AUTH=false`, the tenant ID, and each app's client ID, secret, and public callback URI. Console uses its existing `ADMIN_CONSOLE_*` names. Consent the delegated Microsoft Graph permission used to resolve group overage. Give each app an authenticated Redis TLS connection via `PLATFORM_AUTH_REDIS_URL` and `PLATFORM_AUTH_REDIS_PASSWORD` from its own Secret. Use Redis 6.2 or newer for atomic state consumption. Restrict each Redis identity to its own `platform:auth:<app-name>:<environment>:<tenant-id>:<client-id>:*` keys.
- Configure Portal's `DD_APP_URL`, `DD_API_URL`, and `PLATFORM_AUTH_DICTIONARY_SCOPE` such as `api://<dictionary-api-app-id>/Dictionary.Access`. Configure and consent this exact delegated scope. Dictionary validates that permission by default. Portal and Dictionary can override their own inbound scope names with `PLATFORM_AUTH_API_SCOPE`.
- In the Console environment registry, supply per-environment `role_groups` and `delegated_scopes`, and use HTTPS downstream service URLs. Assign the Entra app roles for the corresponding environment on the receiving APIs. Grant admin consent for the Console's downstream delegated permissions. An environment with no applicable group mapping grants no Console actions. Apply the organization's Conditional Access policy to the Console and the protected downstream resources before enabling the pilot.

```yaml
role_groups:
  operations_viewer: ["<staging-viewers-group-object-id>"]
  service_operator: ["<staging-operators-group-object-id>"]
delegated_scopes:
  portal: api://<staging-portal-api-app-id>/Portal.Access
  dictionary_api: api://<staging-dictionary-api-app-id>/Dictionary.Access
  table_data_api: api://<staging-table-api-app-id>/TableData.Admin
```

- For Table Data API v2 tokens, configure `API_AUDIENCE` as the API client ID and `API_SCOPE_URI` as the application ID URI used by Swagger. Require MFA through the Entra Conditional Access policy. If using an authentication context, set `REQUIRED_AUTH_CONTEXT` to that policy's context ID and set `REQUIRE_MFA_AMR=false`. For a separate management policy, configure `REQUIRED_ADMIN_AUTH_CONTEXT`. Use a v2 token without the required context to verify a `401` claims challenge, then request the context in Entra and retry. Check that a caller without the required role still receives `403`.
- Approve machine callers in the API workload registry and grant the app-only `TableData.Workload.Read` role. Configure `DATABRICKS_WORKLOAD_CLIENT_IDS` as a JSON object mapping each Entra service principal object ID to its Databricks service principal client ID. For each mapping, Databricks federation policy must match the Entra issuer, API audience, and that workload's subject. Confirm `idtyp=app` on the Entra workload token. Give each Databricks principal only its required warehouse and Unity Catalog privileges. Live async exports remain gated pending delegated execution and current-grant revalidation at download.

Verify the pilot in a fresh browser. Sign in to Portal, open a protected Dictionary table and confirm the link survives the callback without a second credential prompt. Sign in to Console as a staging operator, run one allowed action and confirm its actor and correlation ID downstream, then verify a production action is denied. Finally, query the same table as a delegated user and two mapped workloads with different Unity Catalog permissions. Verify that each receives its own rows and masks and that an unmapped or revoked workload is denied. The synthetic demo continues to use Portal's one-click personas. Only the admin persona carries into Admin Console.

## 8. Discovery-to-API Self-Service & Curated Consumer API v1.1 Verification

- Configure `TABLE_DATA_API_URL` in `datadictionnary` and `dataportal` to verify Entra-filtered **API Available** badges, snippet drawers (`/schema`, `/query`, `/records/{id}`, `/aggregate`), and **Request API Publication** (`POST /api/v1/tables/publication-requests`) creating a `pending` draft policy reviewed and tested with Admin Console's `LIMIT 5` **Try Query** sandbox.
- Configure `PERMISSION_SYNC_INTERVAL_SECONDS` (default `3600`s) on `table-data-api` workers to enable automated background schema drift checks and Entra ID group synchronization.

Synthetic/in-process verification is complete across all 5 repositories. The following items require live Azure/Databricks infrastructure during staging acceptance:

1. **Entra ID tenant app registrations & Conditional Access:** Separate OIDC/API registrations for Portal, Dictionary, Table Data API (`TableData.Read`, `TableData.Admin`, `TableData.Workload.Read`), and Admin Console (`operations_viewer`, `service_operator`, `brand_administrator`, `access_approver`, `admin`). Verify Conditional Access MFA, claims challenges, JWKS, OBO, and logout with the live tenant.
2. **Live Databricks SQL Warehouse & Unity Catalog:** Verify caller-scoped OBO and managed-identity queries against a live UC table protected by row filters, column masks, `BROWSE` vs `SELECT` differentiation, and live grant revocation.
3. **Live Azure API Management (APIM):** Import `table-data-api/apim/openapi-import.yaml`, apply `apim/policy-table-data-api.xml`, and verify Entra sign-in in the APIM Developer Portal.
4. **Live Kubernetes cluster rollout & SAST/SCA gates:** Run `helm lint`/`helm template`/install/upgrade/rollback across all `charts/platform-app` consumer charts, Redis overlay + `PlatformSyncWorker` + RO DuckDB failover, and CI `bandit` + blocking `pip-audit` + container image digest scans.
