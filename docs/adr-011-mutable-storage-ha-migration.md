# ADR 011 — Mutable Storage HA Migration (DuckDB to PostgreSQL)

**Status:** Accepted  
**Date:** 2026-12-01  
**Deciders:** Platform and Infrastructure teams

---

## Context

Data Dictionary uses two distinct data planes:
1. **Read-only catalog cache** (`dictionary_cache.duckdb`), rebuilt nightly by `scripts/sync_metadata.py` and swapped atomically.
2. **Mutable user data** (`user_data`: `audit_log`, `pending_sync`, `user_preferences`, `comments`, `table_metadata_overrides`, `business_name_overrides`, `table_business_name_overrides`, `pipeline_definitions`, `pipeline_runs`, `site_settings`, `search_analytics`, `cms_posts`, `notifications`).

Because DuckDB enforces a single-writer file lock per process, `dd-app` had to remain pinned at `replicas: 1` with `strategyType: Recreate`, and `dd-api` ran with `DUCKDB_READ_ONLY=true` over a shared RWX PVC—preventing true multi-replica HA for write-capable workloads and risking lock contention across workers.

## Decision

1. **Configurable `USER_DATA_BACKEND=duckdb|postgres` (`src/db/postgres_adapter.py`)**:
   - Keep `duckdb` as the zero-infrastructure default for local development, CI, and single-replica showcase deployments.
   - Introduce `PostgresUserDataAdapter` when `USER_DATA_BACKEND=postgres` and `POSTGRES_DSN` are configured, managing idempotent DDL migration for all `user_data` tables, SQL dialect translation (`_to_postgres_sql`), and ACID transactions.
   - Use PostgreSQL `SELECT ... FOR UPDATE SKIP LOCKED` in `claim_pending_sync_batch()` (`src/sync/daemon_db.py` & `src/sync/push.py`) so multiple sync workers can drain `user_data.pending_sync` concurrently without duplicate Databricks pushes or lost rows.
2. **Helm Schema Guard (`charts/data-dictionary/values.schema.json`)**:
   - Reject `app.replicas > 1` or `replicaCount > 1` unless `userDataBackend` is set to `postgres`, preventing accidental multi-replica DuckDB RWX corruption.
3. **Redis Cache Auth & TLS (`charts/data-dictionary/`, `k8s/`, `src/cache/redis_cache.py`)**:
   - Enable Redis `--requirepass $(REDIS_PASSWORD)` backed by Kubernetes Secret (`dd-secrets`), optional TLS (`--tls-port`, `--tls-cert-file`, `--tls-key-file`, `--tls-ca-cert-file`), and `REDIS_PASSWORD` / `REDIS_TLS_CA_FILE` support in `redis_cache.py`.

## Consequences

- **Positive**: Enables horizontal scaling (`replicas > 1`) of `dd-app`, `dd-api`, and `dd-sync-worker` without DuckDB file-lock contention; secures shared Redis cache with Secret-managed auth and optional TLS.
- **Negative**: Multi-replica production deployments require a managed PostgreSQL instance (`POSTGRES_DSN`) and `psycopg`/`psycopg2` driver availability.
