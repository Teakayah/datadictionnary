# ADR 011 — Mutable Storage HA Migration (Superseded: Redis Write-Behind & RO DuckDB Snapshots)

**Status:** Superseded by Common Platform Standard (`data-platform-common` ADR-002)  
**Date:** 2026-12-01  
**Deciders:** Platform and Infrastructure teams

---

## Context

Data Dictionary uses two distinct data planes:
1. **Catalog metadata cache** (`dictionary_cache.duckdb`), rebuilt by `scripts/sync_metadata.py` and snapshot refreshes, queried with push-down SQL RBAC.
2. **Mutable user data** (`audit_log`, `pending_sync`, `user_preferences`, `comments`, `table_metadata_overrides`, `business_name_overrides`, `table_business_name_overrides`, `pipeline_definitions`, `pipeline_runs`, `site_settings`, `search_analytics`, `cms_posts`, `notifications`).

An earlier draft proposed migrating mutable `user_data` to an external managed PostgreSQL database (`PostgresUserDataAdapter` / `USER_DATA_BACKEND=postgres`) to unlock `replicas > 1` for `dd-app` and `dd-api`. However, maintaining a separate PostgreSQL cluster per service duplicated operational overhead, diverged from the rest of the Data Platform (`data-portal`, `table-data-api`, `admin-console`), and failed to share session/cache/overlay primitives across replicas.

## Decision

Supersede the PostgreSQL HA adapter (`src/db/postgres_adapter.py` removed) with the unified **Redis Write-Behind Overlay + Read-Only DuckDB Snapshots + SQL Data Warehouse System of Record** architecture from `data-platform-common` (`platform_core.outbox`, `platform_core.db`, `platform_core.sync_worker`):

1. **Read-Only DuckDB Snapshots (`ReadOnlyDuckDBManager`)**:
   - Every `dd-app` and `dd-api` replica opens the DuckDB snapshot with `read_only=True` (`DUCKDB_READ_ONLY=true`) from the snapshot PVC (`/var/data/snapshots`), eliminating single-writer file lock contention across horizontally scaled pods.
2. **Atomic Redis Write-Behind Overlay (`WriteBehindStore`)**:
   - Mutations write an immediate overlay entry (or `_deleted: true` tombstone) to `overlay:<table>`, append an event to `stream:pending_sync` via `XADD`, and increment `cache_epoch` in a single atomic Redis `pipeline()`.
   - Reads merge RO DuckDB snapshot rows with Redis overlays (`read_merged`), making writes immediately visible across all `dd-app` and `dd-api` replicas without waiting on the SQL Data Warehouse.
3. **Single-Replica Sync Worker (`replicas: 1`)**:
   - A single `sync-worker` deployment (`replicas: 1`, `strategy: Recreate`) drains `stream:pending_sync` via a Redis Stream consumer group (`XREADGROUP`), commits batched idempotent `MERGE INTO` / `DELETE` statements to the Databricks SQL Data Warehouse (the durable system of record), `XACK`s only after warehouse commit (with retry + `stream:pending_sync:dlq` dead-lettering), rebuilds atomic RO DuckDB snapshots, and prunes absorbed Redis overlay entries past the snapshot watermark.
4. **Shared Helm Library Chart & Schema Guards (`charts/data-dictionary/` wrapping `platform-app`)**:
   - Raw `k8s/` manifests and all PostgreSQL values/schema rules are removed.
   - `charts/data-dictionary/values.schema.json` enforces `syncWorker.replicas == 1`, `redis.auth.enabled == true`, `redis.persistence.appendonly == true`, and in `production`: `auth.enableMockAuth == false` and `redis.tls.enabled == true`.
   - Streamlit `dd-app` Ingress enables cookie sticky sessions (`stickySession.enabled: true`) alongside Redis-backed per-session MSAL token caches (`RedisMSALSessionManager`).

## Consequences

- **Positive**:
  - Eliminates PostgreSQL provisioning, schema translation (`_to_postgres_sql`), and `psycopg` dependencies.
  - Enables horizontal scaling (`HPA: 2..N`) for both `dd-app` and `dd-api` with zero DuckDB write-lock contention and ~2 ms local write latency.
  - Unifies Data Dictionary with `data-portal`, `table-data-api`, and `admin-console` on one `platform-core` + `platform-app` operational stack.
- **Negative**:
  - Redis (`TLS + --requirepass + AOF`) is a mandatory shared dependency across multi-replica deployments (`REDIS_URL` / `REDIS_PASSWORD`).
