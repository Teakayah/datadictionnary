# Runbook — Sync worker (sidecar)

The sync worker is a long-lived process that drains
`user_data.pending_sync` to Databricks Unity Catalog and runs DR resync
(pulls late-arriving rows from Databricks back into the local user_data
file). It runs in its own pod, separate from the Streamlit app.

| | |
| -- | -- |
| **Entry point** | `python -m src.sync.daemon` |
| **Source** | `src/sync/daemon.py`, `src/sync/daemon_db.py`, `src/sync/dr_resync.py`, `src/sync/push.py`, `platform_core.sync_worker` |
| **Helm chart** | `charts/data-dictionary/` (`templates/sync-worker.yaml` via `platform-app`, `replicas: 1`, `Recreate`) |
| **Image** | Same image as `dd-app`; `command:` is overridden in the Helm template / Compose service. |
| **Healthz** | `GET :8765/healthz` — 200 if heartbeat is fresh, 503 if stale. |
| **State** | Redis write-behind (`overlay:<table>` + `stream:pending_sync`) + RO DuckDB snapshots (`/var/data/snapshots`). |

---

## Architecture in one diagram

```
┌────────────────────────┐      Redis overlay +      ┌────────────────────┐         ┌──────────────┐
│  dd-app / dd-api pods  │      stream:pending_sync  │  dd-sync-worker    │         │  Databricks  │
│  (HPA: 2..N)           │ ────────────────────────▶ │  (replicas: 1)     │ ──────▶ │  SQL Wh / UC │
│                        │                           │  python -m         │ ◀────── │              │
│  RO DuckDB snapshot    │ ◀── snapshot rebuild ──── │  src.sync.daemon   │  pull   │              │
└────────────────────────┘     (watermark prune)     └────────────────────┘  (DR)   └──────────────┘
```

Web and API pods open DuckDB snapshots with `read_only=True` and record user mutations into Redis (`overlay:<table>` + `stream:pending_sync`). The single-replica sync worker drains the stream, commits idempotently to Databricks, rebuilds RO DuckDB snapshots, and prunes absorbed overlay entries.

---

## Operational basics

### Find the pod

```bash
kubectl -n data-dictionary get pods -l app=dd-sync-worker
kubectl -n data-dictionary logs -l app=dd-sync-worker -f
```

Logs use `name=sync_daemon` for daemon-level events and
`name=src.sync.dr_resync` / `name=src.sync.push` for module-level events.

### Probe healthz

From inside the cluster:

```bash
kubectl -n data-dictionary port-forward deploy/dd-sync-worker 8765:8765
curl -s localhost:8765/healthz | jq
# {"status": "ok", "heartbeat_age_s": 4.2}
```

A heartbeat older than `HEALTHZ_TIMEOUT_S` (60s, constant in `src/sync/daemon.py`) returns 503
and the liveness probe will restart the pod.

### Inspect queue state

```bash
kubectl -n data-dictionary exec -it deploy/dd-sync-worker -- \
  python -c "
import duckdb, os
con = duckdb.connect(os.getenv('DUCKDB_PATH').replace('.duckdb', '_user_data.duckdb'))
print(con.execute('''
  SELECT status, count(*) FROM user_data.pending_sync GROUP BY 1 ORDER BY 1
''').fetchall())
print(con.execute('''
  SELECT key, value, updated_at FROM user_data.site_settings
  WHERE key IN ('dr_resync_status', 'worker_heartbeat')
''').fetchall())
"
```

### Run a single cycle (one-shot mode)

Useful for CI, post-deploy flush, or to debug a specific cycle:

```bash
kubectl -n data-dictionary exec -it deploy/dd-sync-worker -- \
  python -m src.sync.daemon --once --healthz-port 0
```

`--healthz-port 0` disables the HTTP listener (avoids port collision when
running ad hoc).

### On-demand sync from the Admin panel

Admins can also trigger a single sync cycle directly from **Admin → § Synchronization status → Sync now** (`_trigger_manual_sync()` in `src/ui/cards/admin.py`). It verifies admin access, local DuckDB availability (disabled in demo mode), and Databricks credentials (`DATABRICKS_HOST`, `DATABRICKS_HTTP_PATH`, `DATABRICKS_TOKEN`), then runs `run_dr_resync()` followed by `_process_sync_queue()` and displays the pushed count and DR status.

---

## Configuration

All configuration is via environment variables (set in `charts/data-dictionary/values.yaml`
`config` / `secrets` or per-pod env; `envFrom` is prohibited). Defaults are sensible — only override if you have a reason.

| Variable | Default | Purpose |
| -- | -- | -- |
| `DUCKDB_PATH` | — (required) | Catalog cache file. The worker derives `USER_DATA_PATH` by replacing `.duckdb` with `_user_data.duckdb`. |
| `DATABRICKS_HOST` / `_HTTP_PATH` / `_TOKEN` | — | Required for write-back AND DR resync. If unset the daemon still runs (drains nothing, DR resync logs `Skipped`). |
| `SYNC_HEALTHZ_PORT` | `8765` | HTTP port for `/healthz`. Set to `0` to disable. |
| `LOG_LEVEL` | `INFO` | Stdlib logging level. `DEBUG` enables verbose cycle logs. |

Timing values (poll intervals, DR resync cadence, stale-row timeout, healthz
heartbeat timeout) are module constants in `src/sync/daemon.py` — they never
needed per-deployment overrides. Change them in code if a deployment truly
requires different cadence.

---

## State written to user_data.site_settings

The daemon writes two keys the UI reads back:

| Key | Value | Owner |
| -- | -- | -- |
| `worker_heartbeat` | ISO-8601 timestamp, refreshed every cycle | sync_daemon |
| `dr_resync_status` | `Idle` / `Checking` / `Syncing <table>` / `Up-to-date` / `Skipped (no Databricks creds)` / `Error: <msg>` | sync_daemon |

The admin "§ Synchronization status" panel reads these via
`src.sync.worker.read_dr_resync_status()` and `read_worker_heartbeat()`.

---

## Common operations

### Restart after a config change

`Recreate` rollout strategy (single writer, no overlap):

```bash
kubectl -n data-dictionary rollout restart deploy/dd-sync-worker
kubectl -n data-dictionary rollout status deploy/dd-sync-worker --timeout=60s
```

### Drain the queue manually

If the worker is failing repeatedly and the queue is backing up, you can
mark all pending rows as `failed` to stop the retry storm and inspect them
out of band:

```sql
UPDATE user_data.pending_sync
   SET status = 'failed',
       last_error = 'manually drained'
 WHERE status IN ('pending', 'syncing');
```

Then fix the underlying issue, re-enqueue from the audit log, and let the
daemon resume.

### Force a DR resync

Either bounce the pod (the first cycle always runs DR resync), or set the
counter to a multiple of `DR_RESYNC_EVERY_N` (constant in `src/sync/daemon.py`)
by waiting it out.

---

## Failure modes

### `/healthz` returns 503 with `heartbeat_age_s: null`

The daemon never wrote a heartbeat. Almost always a startup error —
`DUCKDB_PATH` unset, file permissions on `/data`, or a parse error in the
schema migration. Check the pod logs.

### `/healthz` returns 503 with `heartbeat_age_s: 9999`

The daemon is alive but stuck. Check logs for the most recent
`Daemon cycle error:` entry. If `_recover_stale_rows` is failing the whole
cycle aborts. Common causes: catalog file corruption (rare; check
PVC), or a Databricks auth failure that throws inside DR resync (the
loop catches this but logs ERROR — confirm token freshness).

### `dr_resync_status` stuck on `Error: …`

Read the full error from logs. If transient (network blip), the next
cycle will retry. If persistent (auth, schema mismatch), the daemon is
otherwise healthy — pending_sync drain still happens on every cycle.

### Pending queue grows unbounded

Indicates one of:

1. Databricks creds are wrong or expired → all pushes fail, attempts
   counter increments. After `_SYNC_MAX_ATTEMPTS` (3) rows go to
   `'failed'` and stop retrying.
2. The daemon is crashing every cycle → check liveness probe events.
3. The schema in Databricks doesn't match what the push expects → look at
   `last_error` on a stuck row.

```sql
SELECT sync_type, count(*), max(last_error)
  FROM user_data.pending_sync
 WHERE status IN ('pending', 'failed')
 GROUP BY sync_type;
```

### Multi-replica isolation (Redis write-behind + RO DuckDB)

Web and API replicas (`dd-app` and `dd-api`) open DuckDB snapshots with `read_only=True` and record user mutations into Redis (`overlay:<table>` + `stream:pending_sync`). Only the single-replica sync worker (`replicas: 1`, enforced by `charts/data-dictionary/values.schema.json`) commits batched `MERGE INTO` / `DELETE` statements to the SQL Data Warehouse, rebuilds RO DuckDB snapshots, and prunes absorbed Redis overlay entries. No PostgreSQL database is used.

---

## Related runbooks / ADRs

- ADR 001 — DuckDB as local metadata cache (`docs/adr/001-duckdb-local-cache.md`)
- ADR 002 — Push-down SQL auth (`docs/adr/002-push-down-sql-auth.md`)
- ADR 004 — Sidecar sync worker (`docs/adr/004-sidecar-sync-worker.md`)
- Runbook — Secret rotation (`docs/runbooks/secret-rotation.md`)
