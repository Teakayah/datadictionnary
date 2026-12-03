"""Common-platform Sync Worker integration for Data Dictionary.

Drains ``dictionary:stream:pending_sync`` via ``platform_core.sync_worker.PlatformSyncWorker``
into the SQL Data Warehouse (or an in-memory sink in dev/test environments),
rebuilds the read-only DuckDB snapshot via ``build_snapshot_db``, and prunes
committed Redis overlays.
"""

from __future__ import annotations

import logging
import os
from functools import lru_cache
from pathlib import Path
from typing import Any, Sequence
from urllib.parse import urlsplit

from platform_core.config import ConfigError, get_environment
from platform_core.db import ReadOnlyDuckDBManager
from platform_core.outbox import WriteBehindStore, utc_now_iso
from platform_core.redis_client import RedisClient
from platform_core.sync_worker import (
    DatabricksSQLWarehouseSink,
    DrainResult,
    InMemoryWarehouseSink,
    PlatformSyncWorker,
    RedisDemoWarehouseSink,
    SnapshotRebuildResult,
    SyncOperation,
    WarehouseSink,
)

from src.db.write_behind import (
    DURABLE_TABLE_PKS,
    DURABLE_TABLES,
    DictionaryWriteBehindRuntime,
    dictionary_outbox,
    get_write_behind_runtime,
)

log = logging.getLogger("sync_daemon.write_behind")


class DictionaryWarehouseSink:
    """WarehouseSink wrapping ``DatabricksSQLWarehouseSink`` or ``InMemoryWarehouseSink``.

    Persists the durable Dictionary tables via idempotent MERGE/DELETE and
    optionally forwards Unity Catalog comment/tag updates when Databricks is
    configured.
    """

    def __init__(
        self,
        delegate: WarehouseSink | None = None,
        *,
        catalog: str = "",
        schema: str = "",
        push_uc_metadata: bool = True,
        redis: RedisClient | None = None,
    ) -> None:
        if delegate is not None:
            self.delegate = delegate
        else:
            host = os.getenv("DATABRICKS_HOST", "").strip()
            http_path = os.getenv("DATABRICKS_HTTP_PATH", "").strip()
            token = os.getenv("DATABRICKS_TOKEN", "").strip()
            catalog = catalog or os.getenv("WAREHOUSE_SYNC_CATALOG", "").strip()
            schema = schema or os.getenv("WAREHOUSE_SYNC_SCHEMA", "").strip()
            if get_environment() != "development" and host and http_path and token and catalog and schema:
                self.delegate = DatabricksSQLWarehouseSink(
                    catalog=catalog,
                    schema=schema,
                    server_hostname=urlsplit(host if "://" in host else f"https://{host}").hostname,
                    http_path=http_path,
                    access_token=token,
                )
            elif get_environment() != "development":
                raise ConfigError("Dictionary sync requires a dedicated Databricks catalog, schema, host, SQL path, and credential.")
            elif redis is not None:
                self.delegate = RedisDemoWarehouseSink(redis, key_prefix="dictionary:demo-warehouse", tables=DURABLE_TABLES)
            else:
                self.delegate = InMemoryWarehouseSink()
        self.push_uc_metadata = push_uc_metadata

    def apply_batch(self, operations: Sequence[SyncOperation]) -> None:
        if not operations:
            return
        self.delegate.apply_batch(operations)
        if self.push_uc_metadata and isinstance(self.delegate, DatabricksSQLWarehouseSink):
            self._propagate_uc_side_effects(operations)

    def fetch_table_rows(self, table: str) -> list[dict[str, Any]]:
        return self.delegate.fetch_table_rows(table)

    def _propagate_uc_side_effects(self, operations: Sequence[SyncOperation]) -> None:
        from src.sync.push import _push_to_databricks

        for op in operations:
            if op.op != "upsert":
                continue
            p = op.payload
            try:
                if op.table == "table_metadata_overrides":
                    fn = p.get("table_full_name")
                    if p.get("description"):
                        _push_to_databricks("TABLE_DESC", fn, {"definition": p["description"]})
                    if p.get("steward_email"):
                        _push_to_databricks("STEWARD", fn, {"steward_email": p["steward_email"]})
                elif op.table == "business_name_overrides" and p.get("status", "published") == "published":
                    _push_to_databricks(
                        "COLUMN_DEF",
                        p.get("table_full_name"),
                        {"column_name": p.get("column_name"), "definition": p.get("definition", "")},
                    )
                elif op.table == "table_business_name_overrides" and p.get("status") == "published":
                    _push_to_databricks(
                        "TABLE_BUSINESS_NAME",
                        p.get("table_full_name"),
                        {
                            "business_name_en": p.get("business_name_en", ""),
                            "business_name_fr": p.get("business_name_fr", ""),
                            "business_definition_en": p.get("business_definition_en", ""),
                            "business_definition_fr": p.get("business_definition_fr", ""),
                        },
                    )
            except Exception as exc:
                log.warning("UC metadata propagation skipped for %s/%s: %s", op.table, op.pk_value, exc)


def build_dictionary_sync_worker(
    *,
    redis_client: RedisClient | None = None,
    outbox: WriteBehindStore | None = None,
    sink: WarehouseSink | None = None,
    runtime: DictionaryWriteBehindRuntime | None = None,
) -> PlatformSyncWorker:
    """Create a ``PlatformSyncWorker`` configured for Data Dictionary durable tables."""
    rt = runtime or get_write_behind_runtime()
    resolved_redis = redis_client or (rt.redis if rt is not None else None)
    if resolved_redis is None:
        raise RuntimeError("Redis client is required to initialize PlatformSyncWorker.")
    resolved_outbox = outbox or (rt.outbox if rt is not None else dictionary_outbox(resolved_redis))
    resolved_sink = sink or DictionaryWarehouseSink(redis=resolved_redis)
    return PlatformSyncWorker(
        redis_client=resolved_redis,
        sink=resolved_sink,
        outbox=resolved_outbox,
        stream_name=resolved_outbox.stream_name,
        dlq_stream=f"{resolved_outbox.stream_name}:dlq",
        group_name=os.getenv("SYNC_WORKER_GROUP", "dd-sync-workers"),
        consumer_name=os.getenv("SYNC_WORKER_CONSUMER", "dd-sync-worker-1"),
    )


@lru_cache(maxsize=1)
def _snapshot_columns() -> dict[str, dict[str, str]]:
    """Preserve Dictionary SQL joins when the warehouse or demo tables are empty."""
    import duckdb

    from src.db.duckdb_adapter import _initialize_schema

    columns = {table: {primary_key: "VARCHAR"} for table, primary_key in DURABLE_TABLE_PKS.items()}
    with duckdb.connect(":memory:") as connection:
        connection.execute("CREATE SCHEMA user_data")
        _initialize_schema(connection)
        for table, column, dtype in connection.execute(
            "SELECT table_name, column_name, data_type FROM information_schema.columns WHERE table_schema = 'user_data'",
        ).fetchall():
            if table in columns:
                columns[table][column] = dtype
    return columns


def run_write_behind_cycle(
    worker: PlatformSyncWorker,
    *,
    snapshot_path: str | Path | None = None,
    duckdb_manager: ReadOnlyDuckDBManager | None = None,
    tables: Sequence[str] = DURABLE_TABLES,
    rebuild_snapshot: bool = False,
) -> tuple[DrainResult, SnapshotRebuildResult | None]:
    """Drain ``stream:pending_sync``, optionally rebuild RO DuckDB snapshot, and record heartbeat."""
    drain_res = worker.drain_once(count=50)
    snap_res: SnapshotRebuildResult | None = None
    if rebuild_snapshot and snapshot_path:
        snap_res = worker.rebuild_ro_snapshot(
            snapshot_path,
            tables,
            duckdb_manager=duckdb_manager,
            table_columns=_snapshot_columns(),
        )
    try:
        worker.outbox.write_upsert(
            "site_settings",
            "key",
            {
                "key": "worker_heartbeat",
                "value": utc_now_iso(),
                "updated_at": utc_now_iso(),
                "updated_by": "sync-daemon",
            },
            actor="sync-daemon",
        )
    except Exception as exc:
        log.debug("Failed to record write-behind heartbeat: %s", exc)
    return drain_res, snap_res


__all__ = [
    "DictionaryWarehouseSink",
    "build_dictionary_sync_worker",
    "run_write_behind_cycle",
]
