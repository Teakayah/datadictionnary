# Deployment runbook

Operations reference for the `data-dictionary` Kubernetes deployment.

---

## 1. First-time cluster setup

### Helm chart (`charts/data-dictionary/`, wrapping `platform-app`)

All cluster workloads (`dd-app`, `dd-api`, `dd-sync-worker`, `dd-redis`, and nightly `dd-sync` CronJob), ConfigMap/Secret wiring (explicit `env` / `secretKeyRef`, no `envFrom`), sticky-cookie Ingress routes (`/`, `/api`, `/mcp`), NetworkPolicies, HPA/PDB, and PVC for read-only DuckDB snapshots are packaged in [`charts/data-dictionary/`](charts/data-dictionary/), which depends on the shared `platform-app` library chart in `data-platform-common/charts/platform-app`. Configuration is documented in [`charts/data-dictionary/values.yaml`](charts/data-dictionary/values.yaml) and validated on install/upgrade by [`charts/data-dictionary/values.schema.json`](charts/data-dictionary/values.schema.json).

```bash
# Build the local platform-app library chart dependency
helm dependency build charts/data-dictionary

# Offline / disconnected showcase (mock auth + demo data)
helm upgrade --install dd-showcase charts/data-dictionary \
  --namespace data-dictionary --create-namespace \
  -f charts/data-dictionary/values-showcase.yaml

# Production (requires pre-created Secrets `dd-secrets` and `dd-redis-tls` + RWX StorageClass)
helm upgrade --install data-dictionary charts/data-dictionary \
  --namespace data-dictionary --create-namespace \
  -f charts/data-dictionary/values-prod.yaml \
  --set image.digest=sha256:<release-digest>
```

**Two sync paths, intentionally distinct.** `dd-sync-worker` (`python -m src.sync.daemon`, pinned to `replicas: 1` with `Recreate`) is the long-lived in-cluster process that drains pending write-behind mutations (`stream:pending_sync` / `pending_sync`) to Databricks and refreshes read-only DuckDB snapshots. The `dd-sync` CronJob is a separate nightly rebuild of the catalog cache (`scripts/sync_metadata.py` — full re-crawl of Unity Catalog). See [`docs/runbooks/sync-worker.md`](docs/runbooks/sync-worker.md) for operations details.

**Catalog and Health access.** The Catalog tree and Health dashboard require cached catalog, schema, and table access. Run the metadata sync after upgrading an existing deployment to populate `namespace_permissions_cache`. The sync identity needs visibility of the Unity Catalog grants for the catalogs it indexes. Grant principals must match the group IDs in the app's authenticated session.

### Populating secrets

Create the application secret (`dd-secrets`) from literal values (or manage via External Secrets Operator / Azure Key Vault CSI):

```bash
kubectl create secret generic dd-secrets \
  --namespace data-dictionary \
  --from-literal=DATABRICKS_HOST="https://<workspace>.azuredatabricks.net" \
  --from-literal=DATABRICKS_HTTP_PATH="/sql/1.0/warehouses/<id>" \
  --from-literal=DATABRICKS_TOKEN="<pat>" \
  --from-literal=CLIENT_SECRET="<app-registration-secret>" \
  --from-literal=REDIS_PASSWORD="<strong-redis-password>"
```

Create the Redis TLS secret (`dd-redis-tls`) containing `tls.crt`, `tls.key`, and `ca.crt` for production deployments:

```bash
kubectl create secret generic dd-redis-tls \
  --namespace data-dictionary \
  --from-file=tls.crt=tls.crt \
  --from-file=tls.key=tls.key \
  --from-file=ca.crt=ca.crt
```

---

## 2. Updating secrets

Patch a single key without recreating the whole secret:

```bash
kubectl patch secret dd-secrets \
  --namespace data-dictionary \
  --type='json' \
  -p='[{"op":"replace","path":"/data/DATABRICKS_TOKEN","value":"'"$(echo -n '<new-token>' | base64)"'"}]'
```

Trigger a rolling restart so pods pick up the updated Secret:

```bash
kubectl rollout restart deployment/data-dictionary-app deployment/data-dictionary-api -n data-dictionary
```

---

## 3. Triggering a manual metadata sync

Create a one-off Job from the existing CronJob definition:

```bash
kubectl create job --from=cronjob/data-dictionary-sync manual-sync-$(date +%s) \
  -n data-dictionary
```

Watch the job logs and clean up once complete:

```bash
kubectl logs -n data-dictionary -l job-name=manual-sync-<timestamp> -f
kubectl delete job manual-sync-<timestamp> -n data-dictionary
```

---

## 4. Rolling back a deployment

```bash
helm history data-dictionary -n data-dictionary
helm rollback data-dictionary <REVISION> -n data-dictionary --wait --timeout 5m
```

Confirm the rollback completed:

```bash
kubectl rollout status deployment/data-dictionary-app -n data-dictionary
kubectl rollout status deployment/data-dictionary-api -n data-dictionary
```

---

## 5. Scaling manually

Both `dd-app` (Streamlit UI with nginx cookie sticky sessions `DD_AFFINITY`) and `dd-api` (stateless FastAPI/MCP) scale horizontally behind the Ingress, backed by Redis write-behind overlays and read-only DuckDB snapshots (`DUCKDB_READ_ONLY=true`). `dd-sync-worker` MUST remain at `replicas: 1` (enforced by `charts/data-dictionary/values.schema.json` and `platform-app`).

Override HPA replica count temporarily if needed:

```bash
kubectl scale deployment/data-dictionary-api --replicas=4 -n data-dictionary
```

To restore HPA management, re-run `helm upgrade` with `charts/data-dictionary/values-prod.yaml`.

---

## 6. Port-forwarding for local debug

```bash
kubectl port-forward deployment/data-dictionary-app 8501:8501 -n data-dictionary
```

Open `http://localhost:8501` in your browser.

---

## 7. Monitoring

### Health checks

- Streamlit UI: `GET /_stcore/health` (port `8501`)
- FastAPI/MCP API: `GET /health/live` and `GET /health/ready` (port `8080`)
- Sync Worker: `GET /healthz` (port `8765`, 200 when heartbeat age ≤ 60s)

```bash
kubectl logs -n data-dictionary -l app.kubernetes.io/name=data-dictionary -f --max-log-requests=10
kubectl get events -n data-dictionary --sort-by='.lastTimestamp' | tail -30
```

---

## 8. Release process

1. Merge changes to `main`. [`.github/workflows/cd.yml`](.github/workflows/cd.yml) invokes `Teakayah/data-platform-common/.github/workflows/reusable-helm-cd.yml` to lint and schema-validate `charts/data-dictionary/`, build the Python 3.11 multi-stage image, run blocking Trivy HIGH/CRITICAL scans, push to GHCR, and run digest-pinned `helm upgrade --install` when `KUBECONFIG_B64` is configured.
2. When ready to cut a versioned release, tag `main`:

   ```bash
   git tag v1.2.0
   git push origin v1.2.0
   ```

---

## 9. Local development quickstart

```bash
# Install runtime + dev dependencies (plus optional load/reporting extras if needed)
pip install -c constraints.txt -r requirements.txt -r requirements-dev.txt

# Generate a deterministic local synthetic DuckDB catalog
python scripts/generate_test_data.py --seed 42 --out data/test_data.duckdb

# Start full local platform stack (Redis AOF + Dictionary UI/API/Sync Worker + Portal + Table Data API + Admin Console)
docker compose -f compose.full-platform.yml up --build --wait
```

Or run Streamlit directly with mock auth (`ENABLE_MOCK_AUTH=true` + `ENVIRONMENT=development` + `DEMO_DATA=true`):

```bash
ENABLE_MOCK_AUTH=true ENVIRONMENT=development DEMO_DATA=true streamlit run app.py
```

---

## 10. Multi-replica HA (Redis Write-Behind + RO DuckDB Snapshots), Redis Auth/TLS, and UC Principal Mapping

### Redis write-behind overlay & read-only DuckDB snapshots

Web and API pods (`dd-app` and `dd-api`) never open DuckDB in read-write mode across replicas and require **no PostgreSQL database**:

1. **Read-only local snapshots**: `dd-app` and `dd-api` open the published DuckDB snapshot (`DUCKDB_PATH`) with `read_only=True` (`DUCKDB_READ_ONLY=true`) and support atomic snapshot reload.
2. **Atomic Redis write-behind (`overlay:<table>` + `stream:pending_sync`)**: User mutations write immediately to Redis overlays (with `_deleted: true` tombstones for deletes), append to `stream:pending_sync`, and bump `cache_epoch` in a single atomic Redis `pipeline()`.
3. **Cross-replica read merge**: Reads merge the RO DuckDB baseline with Redis overlay entries (overlay wins on key collision; tombstones hide deleted rows immediately across all replicas).
4. **Single-replica Sync Worker (`replicas: 1`)**: Drains `stream:pending_sync` via a Redis consumer group (`XREADGROUP`), commits idempotent `MERGE INTO` / `DELETE` statements to the SQL Data Warehouse, calls `XACK` only post-commit (routing poison events to `stream:pending_sync:dlq`), publishes refreshed RO DuckDB snapshots, and prunes absorbed overlays past the snapshot watermark.

### Redis authentication, TLS, and AOF

- `charts/data-dictionary/values.schema.json` requires `redis.auth.enabled: true` (`existingSecret` + `existingSecretKey`), `redis.persistence.appendonly: true`, and in `production`, `redis.tls.enabled: true` (switching `REDIS_URL` to `rediss://...` and mounting `REDIS_TLS_CA_FILE`).

### Unity Catalog principal mapping & `account users` gating

- Configure `ENTRA_UC_PRINCIPAL_MAP_PATH` or `ENTRA_UC_PRINCIPAL_MAP_JSON` so `scripts/sync_metadata.py` populates `principal_mappings` and translates UC group names to Entra Group Object IDs.
- Broad built-in UC groups (`account users`) are excluded by default (`ALLOW_UC_ACCOUNT_USERS_GRANT=false`).

### Joint Deployment CI (`PORTAL_READ_TOKEN`)

`.github/workflows/joint-deployment.yml` checks out `Teakayah/dataportal` alongside this repository. Configure repository secret `PORTAL_READ_TOKEN` (a fine-grained read-only PAT with `contents:read` on `Teakayah/dataportal`).
