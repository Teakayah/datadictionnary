# Data Dictionary

Permission-filtered, search-first business data dictionary for Databricks Unity Catalog.

Authenticates against Microsoft Entra ID, reads catalog metadata from a local DuckDB cache rebuilt nightly, and exposes three surfaces: a Streamlit UI for non-technical users, a REST API for programmatic access, and an MCP server for GitHub Copilot / Claude integration — all enforcing the same push-down RBAC so users can never see tables they lack grants on.

---

## Features

- **Search & discovery** — full-text search across catalogs, schemas, tables, columns, and business glossary terms with hybrid BM25 + optional semantic (vector) ranking
- **Push-down RBAC** — every query joins `permissions_cache` filtered by the user's Entra ID groups; unauthorized rows never leave the SQL engine
- **Inline metadata editing** — column business names, table descriptions, stewards; writes queue locally and are pushed to Unity Catalog by a sidecar sync worker
- **Personalisation** — bookmarks and recents per user
- **REST API** — `GET /api/v1/tables`, `/search`, `/lineage`; Entra ID Bearer JWT required
- **MCP server** — Streamable HTTP at `/mcp`; tools for `search_tables`, `get_table_details`, `list_tables`, `get_lineage`; works with GitHub Copilot and Claude Desktop
- **Redis cache** — shared by the REST API and MCP server; gracefully degrades to direct DB when unavailable
- **Admin tooling** — CMS posts, pipeline triggers (Databricks / ADF / ADO), audit log, sync-queue dashboard, group-cache flush

---

## Architecture

```
                        ┌─────────────────────────────────────────┐
                        │          namespace: data-dictionary      │
                        │                                          │
  Browser ──HTTPS──►  Ingress (nginx)                             │
                        │    │                                     │
                        │    ├──:8501──► dd-app  (Streamlit UI)   │
                        │    └──:8080──► dd-api  (REST + MCP)     │
                        │                   │                      │
                        │              dd-redis :6379              │
                        │                                          │
                        │  dd-sync-worker (sidecar, no ingress)   │
                        │         │                                │
                        │    PVC dd-data (DuckDB files)            │
                        └─────────────────────────────────────────┘
                                  │          │
                             :443 HTTPS  :443 HTTPS
                                  │          │
                          Databricks    Entra ID / Graph
                          Unity Catalog
```

Streamlit pods only write locally to DuckDB. The sync worker drains `user_data.pending_sync` to Databricks and pulls late-arriving rows back (DR resync). The REST API and MCP server share a Redis cache and hit Databricks read-only.

See [`ARCHITECTURE.md`](ARCHITECTURE.md) for full data-flow diagrams and [`docs/adr/`](docs/adr/) for decision records.

---

## Quick start

### Local development (no Databricks needed)

```bash
pip install -r requirements.txt -r requirements-dev.txt
cp .env.example .env

ENABLE_MOCK_AUTH=true ENVIRONMENT=development DEMO_DATA=true python -m src.streamlit_app
```

### Showcase with Docker Compose

From a fresh clone, run this with Docker in Linux container mode. On first startup, the app generates a local synthetic catalog with 2,400 tables across four departments and sample rows for **Preview data**.

```bash
docker compose up --build --wait
```

Open [Data Dictionary](http://127.0.0.1:8501) on the machine running Docker. Choose **Admin** to see all 2,400 tables in Search. Sign out and select **Finance**, **Research**, **HR**, or **IT** to show that each persona sees its own tables and any shared tables it can access. The demo requires no Entra ID or Databricks credentials.

Open **Health** to compare documentation coverage by persona. Each department sees its own schema and its 600 tables. The demo Admin persona has grants for all four schemas.
The **Catalog** browser uses the same grants to filter its catalog and schema tree.

#### Joint demo with Data Portal

Put compatible Data Dictionary and Data Portal checkouts in sibling folders, then run this PowerShell command from Dictionary with Docker in Linux container mode.

```powershell
.\scripts\start-joint-demo.ps1
```

Use `-PortalPath` for a checkout stored elsewhere, or `-PortalRef` with a compatible published branch or tag to clone Portal automatically. The launcher builds both applications from their source and seeds the shared 2,400-table catalog once. Open Portal at [localhost:8000](http://localhost:8000) and Dictionary at [localhost:8501](http://localhost:8501). If the standalone Dictionary demo is using port 8501, stop it with `docker compose down` before starting the joint demo.

Sign in once through Portal. Opening Dictionary directly on the same hostname or following a Portal link uses the same persona. If you start in Dictionary, its sign-in link takes you to Portal and returns you to the requested table after you choose a persona. Dictionary checks table access and verifies the demo session with Portal over the internal connection.

To verify catalog parity, search, and table permissions across both apps, run the HTTP smoke test from the Dictionary API container.

```powershell
docker compose -f compose.joint-demo.yml exec -T dd-api python scripts/check_joint_demo.py --portal http://dd-portal:8000 --dictionary-api http://dd-api:8080
```

For a one-release Kubernetes install of both apps, see the [joint Helm deployment guide](charts/joint-deployment/README.md).

If the first startup is still waiting, run `docker compose logs -f dd-app` in a second terminal to see the catalog generation progress.

Use `docker compose stop` to pause the demo and `docker compose start` to reuse the same container and its data. Use `docker compose down` to remove the demo container and reset its data. To start the optional API and Redis development services as well, add `--profile api` before `up`. API docs are at `http://localhost:8080/docs`.

### With real data

```bash
# Fill in DATABRICKS_HOST, DATABRICKS_HTTP_PATH, DATABRICKS_TOKEN,
# TENANT_ID, CLIENT_ID, CLIENT_SECRET, REDIRECT_URI in .env
python scripts/sync_metadata.py   # populate local DuckDB cache
python -m src.streamlit_app
```

### REST API + MCP server

```bash
uvicorn src.api.main:app --host 0.0.0.0 --port 8080
```

Requires `TENANT_ID` and either `CLIENT_ID` or `API_AUDIENCE` in the environment.

#### Connect GitHub Copilot

Add to VS Code `settings.json`:

```json
"github.copilot.chat.mcp.servers": {
  "data-dictionary": {
    "url": "https://datadictionary.internal/mcp",
    "headers": { "Authorization": "Bearer <entra-token>" }
  }
}
```

#### Connect Claude Desktop

```json
{
  "mcpServers": {
    "data-dictionary": {
      "url": "https://datadictionary.internal/mcp",
      "headers": { "Authorization": "Bearer <entra-token>" }
    }
  }
}
```

---

## Testing

```bash
python scripts/auto_ci.py
```

This shared CI entrypoint runs the standard pytest suite, excludes the load-test tooling plus the three live-infra/browser suites, and verifies that generated HTML documentation is in sync. The excluded suites require a live app or Playwright (`playwright install chromium`).

Key test files:

| File | What it covers |
|---|---|
| `tests/test_security.py` | Auth enforcement, JWT algorithm attacks, security headers, CORS, input limits, MCP auth independence |
| `tests/test_api_endpoints.py` | REST endpoint contract, cache hit/miss, 401/404/422 responses |
| `tests/test_api_auth.py` | JWT validation, JWKS caching, groups overage via Graph |
| `tests/test_mcp_server.py` | MCP tools directly, ContextVar injection, depth clamping |
| `tests/test_cache.py` | Redis wrapper, graceful degradation, key stability |

---

## Deployment (Azure DevOps → AKS)

GitHub Actions validation is defined in [`.github/workflows/ci.yml`](.github/workflows/ci.yml); [`.github/workflows/cd.yml`](.github/workflows/cd.yml) handles image publishing, Helm chart deployment, and tagged releases via `data-platform-common` reusable workflows. Azure DevOps runs the matching 3-stage pipeline through [`azure-pipelines.yml`](azure-pipelines.yml):

1. **Test** — `pytest` with JUnit output + Helm chart lint/template validation (`charts/data-dictionary/`)
2. **Build** — multi-stage Docker build and registry push (skipped safely if registry secrets are unset)
3. **Deploy** — `helm upgrade --install` using [`charts/data-dictionary/`](charts/data-dictionary/) with atomic rollout wait

### First-time cluster setup

#### Helm chart (`charts/data-dictionary/`, wrapping `platform-app`)

The chart under [`charts/data-dictionary/`](charts/data-dictionary/) wraps `data-platform-common/charts/platform-app`, packages all workloads, and validates security invariants via [`values.schema.json`](charts/data-dictionary/values.schema.json):

```bash
# Build local platform-app chart dependency
helm dependency build charts/data-dictionary

# Offline showcase (mock auth + demo data)
helm upgrade --install dd-showcase charts/data-dictionary \
  --namespace data-dictionary --create-namespace \
  -f charts/data-dictionary/values-showcase.yaml

# Production (uses externally managed Secret `dd-secrets`, TLS Redis, and RO DuckDB snapshots PVC)
helm upgrade --install data-dictionary charts/data-dictionary \
  --namespace data-dictionary --create-namespace \
  -f charts/data-dictionary/values-prod.yaml \
  --set image.digest=sha256:<release-digest>
```

### Workloads and autoscaling

| Deployment | Min pods | Max pods | Scale trigger |
|---|---|---|---|
| `dd-app` (Streamlit) | 2 | 6 | CPU > 75% (cookie sticky sessions + Redis overlay + RO DuckDB snapshots) |
| `dd-api` (FastAPI) | 2 | 8 | CPU > 65% |
| `dd-sync-worker` | 1 | 1 (singleton) | — |
| `dd-redis` | 1 | 1 (TLS + `--requirepass` + AOF) | — |

### Network policy summary

| Pod | Inbound allowed from | Outbound allowed to |
|---|---|---|
| `dd-app` | `ingress-nginx` namespace only | `:443` + DNS |
| `dd-api` | `ingress-nginx` + intra-namespace pods | `:443`, `dd-redis:6379`, DNS |
| `dd-sync-worker` | none | `:443` + DNS |
| `dd-redis` | intra-namespace pods only | none |

---

## Environment variables

See [`.env.example`](.env.example) for the full reference. Key variables:

| Variable | Required | Description |
|---|---|---|
| `DATABRICKS_HOST` | yes | Databricks workspace URL |
| `DATABRICKS_HTTP_PATH` | yes | SQL Warehouse HTTP path |
| `DATABRICKS_TOKEN` | yes | PAT for nightly sync |
| `TENANT_ID` | yes | Entra ID tenant |
| `CLIENT_ID` | yes | App registration client ID |
| `CLIENT_SECRET` | yes | App registration secret |
| `REDIRECT_URI` | yes | OIDC callback URL |
| `REDIS_URL` | no | `redis://host:6379` — omit to disable cache |
| `API_AUDIENCE` | no | Override JWT audience (defaults to `CLIENT_ID`) |
| `ADMIN_GROUPS` | no | Comma-separated Entra group names for admin access |
| `ENABLE_MOCK_AUTH` | dev only | Skip Entra ID (requires `ENVIRONMENT=development`) |
| `DEMO_DATA` | dev only | Run fully offline with fixture data |
| `TABLE_DATA_API_URL` | no | Optional Table Data API base URL enabling Discovery-to-API badges & requests |

---

## Optional Discovery-to-API Self-Service (`TABLE_DATA_API_URL`)

When `TABLE_DATA_API_URL` is set, [src/services/table_api_client.py](src/services/table_api_client.py) delegates to `platform_core.table_api_client` with a 60 s in-memory TTL cache keyed by `(base_url, sha256(bearer_token))` and forwards the signed-in caller's Entra bearer token (`get_caller_table_api_token()`). **Catalog** ([src/pages/catalog.py](src/pages/catalog.py)) and **Search** ([src/pages/search.py](src/pages/search.py)) surface **API** / **API Available** badges and `curl`/`Python`/`/schema` snippets for approved datasets matching the caller's Entra groups, and offer **Request API Publication** (`POST /api/v1/tables/publication-requests`) on unpublished tables where the caller holds explicit `SELECT`-level grants (`BROWSE`-only grants are excluded).

---

## Repository layout

```
app.py                   Streamlit entry point
src/
  api/                   FastAPI app (REST + MCP)
    main.py              ASGI app, security middleware
    auth.py              Entra ID JWT validation
    routers/             health, tables, search, lineage
  mcp_server/server.py   FastMCP tools
  cache/redis_cache.py   Async Redis wrapper with graceful degradation
  db/                    DuckDB query layer (Streamlit)
  services/              Optional Table Data API discovery client (delegates to platform_core.table_api_client)
  ui/                    Streamlit UI components
  sync/                  Sidecar daemon + push queue
charts/data-dictionary/  Helm v3 wrapper chart over platform-app (Chart.yaml, values*.yaml, values.schema.json)
requirements-extras.txt  Optional load/synthetic-data/report tools (locust, faker, python-pptx)
tests/                   1,400+ unit, UI, security, and integration tests
docs/
  adr/                   Architecture decision records (001–007)
  api/                   API reference
  runbooks/              Ops runbooks
scripts/                 Nightly sync, test data generation, doc builder
azure-pipelines.yml      CI/CD pipeline (Test → Build → Deploy)
Dockerfile               Multi-stage build
```

---

## Documentation

| | |
|---|---|
| [`ARCHITECTURE.md`](ARCHITECTURE.md) | System design, data flows, component responsibilities |
| [`docs/adr/`](docs/adr/) | Architecture decision records |
| [`docs/api/api-reference.md`](docs/api/api-reference.md) | REST + MCP API reference |
| [`docs/runbooks/`](docs/runbooks/) | Sync-worker ops, secret rotation |
| [`design_system/README.md`](design_system/README.md) | UI design system and tokens |
| [`CLAUDE.md`](CLAUDE.md) | Codebase guide for Claude Code sessions |
| [`CONTRIBUTING.md`](CONTRIBUTING.md) | Development workflow, checks, and PR guidelines |
| [`SECURITY.md`](SECURITY.md) | Vulnerability reporting and security architecture |
| [`CHANGELOG.md`](CHANGELOG.md) | Release and change history |

---

## License

See [`LICENSE`](LICENSE).
