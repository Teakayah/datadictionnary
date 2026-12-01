# Deployment runbook

Operations reference for the `data-dictionary` Kubernetes deployment.

---

## 1. First-time cluster setup

### Option A — Helm chart (recommended)

All cluster workloads, ConfigMap/Secret wiring, Ingress routes (`/`, `/api`, `/mcp`), NetworkPolicies, HPA/PDB, and the nightly sync CronJob are packaged in `charts/data-dictionary/`. Configuration is documented in [`charts/data-dictionary/values.yaml`](charts/data-dictionary/values.yaml) and validated on install/upgrade by [`charts/data-dictionary/values.schema.json`](charts/data-dictionary/values.schema.json).

```bash
# Offline / disconnected showcase (mock auth + demo data)
helm upgrade --install dd-showcase charts/data-dictionary \
  --namespace data-dictionary --create-namespace \
  -f charts/data-dictionary/values-showcase.yaml

# Production (requires pre-created Secret `dd-secrets` and RWX StorageClass)
helm upgrade --install data-dictionary charts/data-dictionary \
  --namespace data-dictionary --create-namespace \
  -f charts/data-dictionary/values-prod.yaml \
  --set image.tag=<release-tag>
```

### Option B — Raw manifests

Apply manifests in dependency order so each resource exists before the next references it.

```bash
# 1. Namespace — must exist before everything else
kubectl apply -f k8s/namespace.yaml

# 2. Default ServiceAccount (disables automounted token)
kubectl apply -f k8s/serviceaccount.yaml

# 3. Network policies — restrict ingress/egress before workloads start
kubectl apply -f k8s/networkpolicies.yaml

# 4. Resource quota — enforce namespace-level limits
kubectl apply -f k8s/resourcequota.yaml

# 5. Persistent volume claims (DuckDB cache file + Redis cache)
kubectl apply -f k8s/pvc.yaml
kubectl apply -f k8s/pvc-redis.yaml

# 6. Secrets (Databricks creds, Entra ID, GHCR pull secret)
kubectl apply -f k8s/secret.yaml

# 7. ConfigMap (non-sensitive env vars)
kubectl apply -f k8s/configmap.yaml

# 8. Deployments — Redis, Streamlit UI, REST/MCP API, and sidecar sync worker
kubectl apply -f k8s/deployment-redis.yaml
kubectl apply -f k8s/deployment.yaml
kubectl apply -f k8s/deployment-api.yaml
kubectl apply -f k8s/deployment-sync-worker.yaml

# 9. PodDisruptionBudget (keep ≥1 dd-api replica during node drains)
kubectl apply -f k8s/pdb.yaml

# 10. Services
kubectl apply -f k8s/service-redis.yaml
kubectl apply -f k8s/service.yaml
kubectl apply -f k8s/service-api.yaml

# 11. Ingress
kubectl apply -f k8s/ingress.yaml

# 12. Horizontal Pod Autoscaler (dd-api)
kubectl apply -f k8s/hpa.yaml

# 13. CronJob (nightly full catalog rebuild)
kubectl apply -f k8s/cronjob.yaml
```

Or apply everything at once after the first run:

```bash
kubectl apply -f k8s/
```

**Two sync paths, intentionally distinct.** `dd-sync-worker`
(`python -m src.sync.daemon`) is the long-lived in-cluster process that
drains `user_data.pending_sync` to Databricks on a 5–30 s cadence and
runs DR resync every ~10 minutes. The `dd-sync` CronJob is a separate
nightly rebuild of the catalog cache (`scripts/sync_metadata.py` —
full re-crawl of Unity Catalog). They run at different cadences and
solve different problems. See `docs/runbooks/sync-worker.md` for the
daemon's operations runbook (healthz, queue inspection, common failure
modes).

**Catalog and Health access.** The Catalog tree and Health dashboard require
cached catalog, schema, and table access. Run the metadata sync after upgrading
an existing deployment to populate `namespace_permissions_cache`. The sync
identity needs visibility of the Unity Catalog grants for the catalogs it
indexes. Grant principals must match the group IDs in the app's authenticated
session. Both views omit schemas when the required grants are unavailable.

### Populating secrets

Create the application secret from literal values:

```bash
kubectl create secret generic dd-secrets \
  --namespace data-dictionary \
  --from-literal=DATABRICKS_HOST="https://<workspace>.azuredatabricks.net" \
  --from-literal=DATABRICKS_HTTP_PATH="/sql/1.0/warehouses/<id>" \
  --from-literal=DATABRICKS_TOKEN="<pat>" \
  --from-literal=TENANT_ID="<entra-tenant-id>" \
  --from-literal=CLIENT_ID="<app-registration-client-id>" \
  --from-literal=CLIENT_SECRET="<app-registration-secret>" \
  --from-literal=REDIRECT_URI="https://datadictionary.internal/"
```

Create the GHCR image pull secret:

```bash
kubectl create secret docker-registry ghcr-pull-secret \
  --namespace data-dictionary \
  --docker-server=ghcr.io \
  --docker-username=<github-username> \
  --docker-password=<GHCR_TOKEN>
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

Or delete and recreate (causes a brief pod restart):

```bash
kubectl delete secret dd-secrets -n data-dictionary
# Re-run the kubectl create secret ... command from section 1
kubectl rollout restart deployment/dd-app -n data-dictionary
```

---

## 3. Triggering a manual metadata sync

Create a one-off Job from the existing CronJob definition:

```bash
kubectl create job --from=cronjob/dd-sync manual-sync-$(date +%s) \
  -n data-dictionary
```

Watch the job logs:

```bash
kubectl logs -n data-dictionary -l job-name=manual-sync-<timestamp> -f
```

Delete the job once done:

```bash
kubectl delete job manual-sync-<timestamp> -n data-dictionary
```

---

## 4. Rolling back a deployment

Undo to the previous ReplicaSet revision:

```bash
kubectl rollout undo deployment/dd-app -n data-dictionary
```

Undo to a specific revision (list history first):

```bash
kubectl rollout history deployment/dd-app -n data-dictionary
kubectl rollout undo deployment/dd-app -n data-dictionary --to-revision=<N>
```

Confirm the rollback completed:

```bash
kubectl rollout status deployment/dd-app -n data-dictionary
kubectl get pods -n data-dictionary -l app=dd-app
```

The rollback does not affect the CronJob or the DuckDB cache on the PVC. If the metadata in the cache is also suspect, trigger a manual sync after the rollback:

```bash
kubectl create job --from=cronjob/dd-sync post-rollback-sync-$(date +%s) \
  -n data-dictionary
```

---

## 5. Scaling manually

`dd-app` is intentionally kept at `replicas: 1` until mutable `user_data` storage is moved off shared DuckDB files (see `TODO.md`). `dd-api` is stateless/read-only and is autoscaled by `k8s/hpa.yaml`.

Override the `dd-api` HPA and set a fixed replica count:

```bash
kubectl scale deployment/dd-api --replicas=4 -n data-dictionary
```

To re-enable autoscaling after a manual override, patch the HPA min/max or simply delete and re-apply `k8s/hpa.yaml`.

---

## 6. Port-forwarding for local debug

Forward the Streamlit port (default 8501) to localhost:

```bash
kubectl port-forward deployment/dd-app 8501:8501 -n data-dictionary
```

Then open `http://localhost:8501` in your browser. The app runs with whatever env vars are injected into the pod — including real Databricks credentials.

To forward to a specific pod:

```bash
POD=$(kubectl get pod -n data-dictionary -l app=dd-app -o jsonpath='{.items[0].metadata.name}')
kubectl port-forward pod/$POD 8501:8501 -n data-dictionary
```

---

## 7. Monitoring

### Health check

Streamlit exposes a built-in health endpoint:

```
GET /_stcore/health
```

Expected response: `ok` (HTTP 200).

```bash
curl -sf https://data-dictionary.your-domain.com/_stcore/health && echo "healthy"
```

### Load test smoke command

Quick sanity check (requires `hey` or `wrk`):

```bash
# 50 concurrent users, 200 total requests
hey -c 50 -n 200 https://data-dictionary.your-domain.com/_stcore/health
```

### Streaming pod logs

```bash
# All pods matching the app label
kubectl logs -n data-dictionary -l app=dd-app -f --max-log-requests=10

# Single pod, previous container (after a crash)
kubectl logs -n data-dictionary <pod-name> --previous
```

### Events (useful after a failed rollout)

```bash
kubectl get events -n data-dictionary --sort-by='.lastTimestamp' | tail -30
```

---

## 8. Release process

1. Merge all changes to `main`. `.github/workflows/deploy.yml` builds/pushes the `sha-<commit>` image (when `GHCR_TOKEN` is configured), strictly lints and renders `charts/data-dictionary/`, and runs `helm upgrade --install` (when `KUBE_CONFIG` is configured and `dry_run` is not set). You can also trigger `.github/workflows/deploy.yml` manually via **workflow_dispatch** to choose `values-prod.yaml` or `values-showcase.yaml`, supply an existing `image_tag`, or run a Helm render-only `dry_run`.

2. GitHub Actions deployment configuration (all optional until connecting a cluster):
   - **Secrets**: `GHCR_TOKEN` (container registry push token), `KUBE_CONFIG` (base64-encoded kubeconfig).
   - **Repository variables**: `IMAGE_NAME` (default `ghcr.io/org/data-dictionary`), `CONTAINER_REGISTRY` (default `ghcr.io`), `IMAGE_PULL_SECRET`, `HELM_RELEASE` (default `data-dictionary`), `HELM_NAMESPACE` (default `data-dictionary`), `HELM_VALUES_FILE` (default `charts/data-dictionary/values-prod.yaml`), `APP_URL`.

3. When ready to cut a versioned release, tag `main`:

   ```bash
   git tag v1.2.0
   git push origin v1.2.0
   ```

4. The `release` job in GitHub Actions triggers automatically, builds the image tagged `v1.2.0` and `stable` (when `GHCR_TOKEN` is set), and creates a GitHub Release with an auto-generated changelog.

5. Deploy a versioned release image via Helm:

   ```bash
   helm upgrade --install data-dictionary charts/data-dictionary \
     --namespace data-dictionary --create-namespace \
     -f charts/data-dictionary/values-prod.yaml \
     --set image.tag=v1.2.0
   ```

---

## 9. Local development quickstart

This section covers running the app on a laptop without a Kubernetes cluster or Databricks connection.

For a one-command demo with 2,400 synthetic tables and persona sign-in, use the [Docker Compose quickstart](README.md#showcase-with-docker-compose). The steps below cover running Streamlit directly.

### Generate the test dataset

The test dataset is a pre-populated DuckDB file that seeds the app with realistic demo data across four departments.

```bash
python scripts/generate_test_data.py --seed 42 --out data/test_data.duckdb
```

The `--seed 42` flag produces a deterministic dataset (800 tables, four departments: finance, research, hr, it). Use a different seed to vary the data. Add `--with-data` to include sample row data that enables the data preview dialog.

### Configure the local environment

Add the following to your `.env` file (or export as shell variables):

```bash
DUCKDB_PATH=data/test_data.duckdb
ENABLE_MOCK_AUTH=true
ENVIRONMENT=development
DEMO_DATA=false
EDITOR_GROUPS=mock_admin_group,finance_group,research_group,hr_group,it_group
ADMIN_GROUPS=mock_admin_group
```

`DUCKDB_PATH` tells the app to serve all queries from the local file instead of opening a network connection to Databricks.

### Start the app

```bash
streamlit run app.py
```

### Mock authentication

When `ENABLE_MOCK_AUTH=true` and `ENVIRONMENT=development` are set, the sign-in page offers five demo personas.

| Persona | Groups used for catalog permissions | Visible tables |
|--------|----------------|----------------|
| Finance | `finance_group` | Finance and tables shared with Finance |
| Research | `research_group` | Research and tables shared with Research |
| HR | `hr_group` | HR and tables shared with HR |
| IT | `it_group` | IT and tables shared with IT |
| Admin | All four department groups and `mock_admin_group` | All generated tables |

Each persona also sees the tables granted to `SELECT_ALL_USERS`. The app filters catalog queries by the groups assigned to the signed-in persona.

No Databricks credentials are needed for local development. The sync job does not need to run if `DUCKDB_PATH` points to the pre-generated test file.

---

## 10. Multi-replica HA (PostgreSQL), Redis Auth/TLS, and UC Principal Mapping

### PostgreSQL mutable `user_data` backend (`USER_DATA_BACKEND=postgres`)

By default (`USER_DATA_BACKEND=duckdb`), mutable tables (`audit_log`, `pending_sync`, `user_preferences`, `comments`, overrides, pipelines, `site_settings`, `search_analytics`) live in DuckDB and `app.replicas` must stay at `1`.

To scale `dd-app` or `dd-sync-worker` beyond 1 replica:

1. Provision PostgreSQL and supply `POSTGRES_DSN` in the `dd-secrets` Secret (`postgresql://user:pass@host:5432/datadictionary?sslmode=require`).
2. Set `config.userDataBackend: postgres` in Helm values (enforced by `charts/data-dictionary/values.schema.json` whenever `app.replicas > 1` or `replicaCount > 1`).
3. Run `PostgresUserDataAdapter(auto_migrate=True)` or start `dd-sync-worker` — DDL migrations create the `user_data` schema and tables idempotently, and queue draining uses `SELECT ... FOR UPDATE SKIP LOCKED`.

### Redis authentication and TLS

- In-chart Redis enables `--requirepass $(REDIS_PASSWORD)` from `dd-secrets` (`redis.auth.enabled: true`). Set `REDIS_PASSWORD` in `dd-secrets` (do not embed passwords in `ConfigMap` `REDIS_URL`).
- To enable Redis TLS, provide a Secret containing `tls.crt`, `tls.key`, and `ca.crt`, and set `redis.tls.enabled=true` and `redis.tls.existingSecret=<secret-name>`. The chart switches `REDIS_URL` to `rediss://...` and populates `REDIS_TLS_CA_FILE`.

### Unity Catalog principal mapping & `account users` gating

- Configure `ENTRA_UC_PRINCIPAL_MAP_PATH` (mounted JSON file) or `ENTRA_UC_PRINCIPAL_MAP_JSON` so `scripts/sync_metadata.py` populates `principal_mappings` and translates UC group names to Entra Group Object IDs.
- Broad built-in UC groups (`account users`) are excluded by default (`ALLOW_UC_ACCOUNT_USERS_GRANT=false`). Set `ALLOW_UC_ACCOUNT_USERS_GRANT=true` only if intentional organization-wide visibility is desired.

### Joint Deployment CI (`PORTAL_READ_TOKEN`)

`.github/workflows/joint-deployment.yml` checks out `Teakayah/dataportal` alongside this repository. Configure repository secret `PORTAL_READ_TOKEN` (a fine-grained read-only PAT with `contents:read` on `Teakayah/dataportal`) before running the workflow against private repositories.
