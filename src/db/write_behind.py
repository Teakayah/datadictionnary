"""Redis Write-Behind Overlay + RO DuckDB Snapshot runtime for Dictionary durable tables.

All 12 durable Dictionary tables route through ``platform_core.outbox.WriteBehindStore``
(Redis hash overlay + ``stream:pending_sync`` + ``cache_epoch``) and
``platform_core.db.ReadOnlyDuckDBManager`` when write-behind mode is active.
"""

from __future__ import annotations

import logging
import os
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping

from platform_core.db import ReadOnlyDuckDBManager
from platform_core.outbox import WriteBehindStore, run_with_snapshot_reload, utc_now_iso
from platform_core.redis_client import RedisClient, get_redis_client

from src.config import is_write_behind_enabled

log = logging.getLogger(__name__)

# All 12 durable warehouse-backed tables from the Common Platform Standardization Plan.
DURABLE_TABLE_PKS: dict[str, str] = {
    "table_metadata_overrides": "table_full_name",
    "business_name_overrides": "id",
    "table_business_name_overrides": "table_full_name",
    "comments": "comment_id",
    "audit_log": "event_id",
    "user_preferences": "id",
    "pipeline_definitions": "pipeline_id",
    "pipeline_runs": "pipeline_id",
    "cms_posts": "post_id",
    "site_settings": "key",
    "notifications": "notification_id",
    "search_analytics": "id",
    "admin_audit_events": "event_id",
}

DURABLE_TABLES: tuple[str, ...] = tuple(DURABLE_TABLE_PKS.keys())
OUTBOX_STREAM = "dictionary:stream:pending_sync"
DLQ_STREAM = f"{OUTBOX_STREAM}:dlq"


def dictionary_outbox(redis: RedisClient) -> WriteBehindStore:
    return WriteBehindStore(
        redis, stream_name=OUTBOX_STREAM, overlay_prefix="dictionary:overlay", epoch_key="dictionary:cache_epoch",
    )

_lock = threading.RLock()
_runtime: "DictionaryWriteBehindRuntime | None" = None


def composite_pk(*parts: Any) -> str:
    """Build a deterministic string primary key for composite-key tables."""
    return "::".join("" if p is None else str(p) for p in parts)


def normalize_timestamp_value(value: Any) -> str | None:
    """Convert datetime/Timestamp values to ISO-8601 UTC strings for JSON/Redis storage."""
    if value is None:
        return None
    if isinstance(value, datetime):
        dt = value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)
        return dt.isoformat()
    if hasattr(value, "to_pydatetime"):
        dt = value.to_pydatetime()
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.isoformat()
    return str(value)


def _attach_synthetic_pk(table: str, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Populate synthetic ``id`` on baseline rows for composite-PK or append-only tables."""
    if table == "business_name_overrides":
        for row in rows:
            if not row.get("id"):
                row["id"] = composite_pk(row.get("table_full_name"), row.get("column_name"))
    elif table == "user_preferences":
        for row in rows:
            if not row.get("id"):
                row["id"] = composite_pk(
                    row.get("user_oid"),
                    row.get("table_full_name"),
                    row.get("pref_type"),
                )
    elif table == "search_analytics":
        for row in rows:
            if not row.get("id"):
                row["id"] = composite_pk(
                    row.get("user_email"),
                    row.get("query"),
                    row.get("timestamp"),
                )
    return rows


def _sanitize_row_values(row: Mapping[str, Any]) -> dict[str, Any]:
    """Convert non-JSON-native scalar types (datetimes, pandas NA) cleanly."""
    clean: dict[str, Any] = {}
    for k, v in row.items():
        if v is None:
            clean[k] = None
        elif isinstance(v, datetime) or hasattr(v, "to_pydatetime"):
            clean[k] = normalize_timestamp_value(v)
        else:
            try:
                import pandas as pd

                if pd.isna(v):
                    clean[k] = None
                    continue
            except (TypeError, ValueError):
                pass
            clean[k] = v
    return clean


class DictionaryWriteBehindRuntime:
    """Coordinates ``WriteBehindStore`` + ``ReadOnlyDuckDBManager`` across all 12 durable tables."""

    def __init__(
        self,
        *,
        redis_client: RedisClient,
        outbox: WriteBehindStore | None = None,
        snapshot_manager: ReadOnlyDuckDBManager | None = None,
        snapshot_path: str | Path | None = None,
    ) -> None:
        self.redis = redis_client
        self.outbox = outbox or dictionary_outbox(redis_client)
        self._cache_lock = threading.RLock()
        self._read_cache: dict[tuple[str, int], list[dict[str, Any]]] = {}
        self.snapshot_path: Path | None = (
            Path(snapshot_path) if snapshot_path else None
        )
        if snapshot_manager is not None:
            self.snapshot = snapshot_manager
            if self.snapshot_path is None and snapshot_manager.snapshot_path is not None:
                self.snapshot_path = snapshot_manager.snapshot_path
        elif self.snapshot_path and self.snapshot_path.exists():
            self.snapshot = ReadOnlyDuckDBManager(self.snapshot_path)
        else:
            self.snapshot = ReadOnlyDuckDBManager()

    def clear_read_cache(self) -> None:
        """Clear the in-process epoch-keyed write-behind read cache."""
        with self._cache_lock:
            self._read_cache.clear()

    def reload_snapshot_if_present(self) -> bool:
        """Reload the RO DuckDB snapshot from ``self.snapshot_path`` if it exists on disk."""
        if self.snapshot_path and self.snapshot_path.exists():
            self.snapshot.swap_snapshot(self.snapshot_path)
            self.clear_read_cache()
            return True
        return False

    def read_merged(
        self,
        table: str,
        *,
        pk_value: str | None = None,
    ) -> list[dict[str, Any]]:
        """Read baseline rows from RO DuckDB merged with Redis overlay, reloading stale snapshots."""
        pk_field = DURABLE_TABLE_PKS[table]
        epoch = self.outbox.get_cache_epoch()
        cache_key = (table, epoch)

        with self._cache_lock:
            cached = self._read_cache.get(cache_key)

        if cached is None:
            def _read() -> list[dict[str, Any]]:
                base_rows, generation = self.snapshot.read_table_with_generation(table)
                _attach_synthetic_pk(table, base_rows)
                return self.outbox.read_merged(
                    table,
                    base_rows,
                    pk_field,
                    snapshot_generation=generation,
                    pk_value=None,
                )

            cached = run_with_snapshot_reload(_read, self.reload_snapshot_if_present)
            with self._cache_lock:
                for old_key in [k for k in self._read_cache if k[0] == table and k[1] != epoch]:
                    self._read_cache.pop(old_key, None)
                if len(self._read_cache) >= 32:
                    self._read_cache.pop(next(iter(self._read_cache)), None)
                self._read_cache[cache_key] = [dict(r) for r in cached]

        if pk_value is not None:
            target_pk = str(pk_value)
            return [dict(r) for r in cached if str(r.get(pk_field)) == target_pk]
        return [dict(r) for r in cached]

    def upsert(
        self,
        table: str,
        row: Mapping[str, Any],
        *,
        actor: str = "",
        correlation_id: str = "",
        updated_at: str | None = None,
    ) -> dict[str, Any]:
        """Atomically write an upsert to Redis overlay + ``stream:pending_sync``."""
        pk_field = DURABLE_TABLE_PKS[table]
        prepared = _sanitize_row_values(row)
        if table == "business_name_overrides" and not prepared.get("id"):
            prepared["id"] = composite_pk(
                prepared.get("table_full_name"),
                prepared.get("column_name"),
            )
        elif table == "user_preferences" and not prepared.get("id"):
            prepared["id"] = composite_pk(
                prepared.get("user_oid"),
                prepared.get("table_full_name"),
                prepared.get("pref_type"),
            )
        elif table == "search_analytics" and not prepared.get("id"):
            prepared["id"] = str(uuid.uuid4())

        ts = updated_at or utc_now_iso()
        res = self.outbox.write_upsert(
            table,
            pk_field,
            prepared,
            updated_at=ts,
            actor=actor,
            correlation_id=correlation_id,
        )
        self.clear_read_cache()
        return res

    def delete(
        self,
        table: str,
        pk_value: Any,
        *,
        actor: str = "",
        correlation_id: str = "",
        updated_at: str | None = None,
    ) -> dict[str, Any]:
        """Atomically write a delete tombstone to Redis overlay + ``stream:pending_sync``."""
        pk_field = DURABLE_TABLE_PKS[table]
        res = self.outbox.write_delete(
            table,
            pk_field,
            pk_value,
            updated_at=updated_at or utc_now_iso(),
            actor=actor,
            correlation_id=correlation_id,
        )
        self.clear_read_cache()
        return res


def _resolve_snapshot_path() -> str:
    return (
        os.getenv("RO_DUCKDB_PATH", "").strip()
        or os.getenv("DUCKDB_SNAPSHOT_PATH", "").strip()
        or os.getenv("DUCKDB_USER_DATA_PATH", "").strip()
    )


def write_behind_active() -> bool:
    """Return True if an explicit write-behind runtime is injected or env enables it."""
    with _lock:
        if _runtime is not None:
            return True
    return is_write_behind_enabled()


def set_write_behind_runtime(runtime: DictionaryWriteBehindRuntime | None) -> None:
    """Inject or clear the process-wide write-behind runtime (used by startup and tests)."""
    global _runtime
    with _lock:
        _runtime = runtime


def reset_write_behind_runtime() -> None:
    """Close and clear the cached write-behind runtime."""
    global _runtime
    with _lock:
        if _runtime is not None:
            try:
                _runtime.snapshot.close()
            except Exception:
                pass
        _runtime = None


def get_write_behind_runtime() -> DictionaryWriteBehindRuntime | None:
    """Return the active ``DictionaryWriteBehindRuntime``, or None if write-behind is disabled."""
    global _runtime
    with _lock:
        if _runtime is not None:
            return _runtime
        if not is_write_behind_enabled():
            return None

        redis_url = os.getenv("REDIS_URL", "").strip()
        redis_password = os.getenv("REDIS_PASSWORD", "").strip() or None
        ca_certs = os.getenv("REDIS_TLS_CA_FILE", "").strip() or None
        client = get_redis_client(
            redis_url or None,
            allow_in_memory_fallback=not bool(redis_url),
            password=redis_password,
            ssl_ca_certs=ca_certs,
        )
        snap_path = _resolve_snapshot_path() or None
        _runtime = DictionaryWriteBehindRuntime(
            redis_client=client,
            snapshot_path=snap_path,
        )
        return _runtime


__all__ = [
    "DURABLE_TABLES",
    "DURABLE_TABLE_PKS",
    "DictionaryWriteBehindRuntime",
    "composite_pk",
    "get_write_behind_runtime",
    "normalize_timestamp_value",
    "reset_write_behind_runtime",
    "set_write_behind_runtime",
    "write_behind_active",
]
