from __future__ import annotations
"""Process-local user_data connection for the sidecar sync daemon.

Supports the local DuckDB backend (in-memory connection with read-only
catalog cache and read-write user_data file ATTACHed). Multi-replica HA
deployments use Redis Write-Behind + RO DuckDB Snapshots via
``src/sync/write_behind_worker.py``.
"""

import contextlib
import logging
import os
from pathlib import Path
from typing import Self

import duckdb

from src.config import CATALOG_CACHE, DUCKDB_PATH, USER_DATA_PATH
from src.db.duckdb_adapter import _DuckDBCursor, _initialize_schema

log = logging.getLogger(__name__)


class DaemonConn:
    """Connection-like wrapper for the sidecar sync daemon (DuckDB)."""

    def __init__(self) -> None:
        self._con = None

        if not USER_DATA_PATH:
            raise RuntimeError(
                "USER_DATA_PATH (derived from DUCKDB_PATH) is empty — "
                "set DUCKDB_PATH in the environment before starting the daemon."
            )
        ext_dir = os.getenv("DUCKDB_EXTENSION_DIRECTORY", "").strip()
        connect_kwargs = {"config": {"extension_directory": ext_dir}} if ext_dir else {}
        self._con = duckdb.connect(":memory:", **connect_kwargs)

        # Sanitize paths to prevent SQL injection when using f-strings for ATTACH
        safe_duckdb_path = DUCKDB_PATH.replace("\x00", "").replace("'", "''") if DUCKDB_PATH else ""
        safe_user_data_path = USER_DATA_PATH.replace("\x00", "").replace("'", "''") if USER_DATA_PATH else ""
        safe_catalog_cache = CATALOG_CACHE.replace('"', '""')

        if DUCKDB_PATH and Path(DUCKDB_PATH).exists():
            self._con.execute(
                f"ATTACH '{safe_duckdb_path}' AS \"{safe_catalog_cache}\" (READ_ONLY)"  # nosec B608
            )
        else:
            log.info(
                "Catalog file %s missing — daemon will run without DR resync from cache.",
                DUCKDB_PATH,
            )
        self._con.execute(f"ATTACH IF NOT EXISTS '{safe_user_data_path}' AS \"user_data\"")  # nosec B608
        _initialize_schema(self._con)

    def cursor(self):
        return _DuckDBCursor(self._con)

    def execute(self, sql: str, params=None):
        cur = _DuckDBCursor(self._con)
        cur.execute(sql, params)
        return cur

    def claim_pending_sync_batch(self, batch_size: int = 25, max_attempts: int = 3) -> list[tuple]:
        """Fetch a batch of pending sync rows ordered by priority."""
        with self.cursor() as cursor:
            priority_sql = """
                CASE
                    WHEN sync_type IN ('COLUMN_DEF', 'TABLE_DESC', 'TABLE_BUSINESS_NAME') THEN 1
                    WHEN sync_type IN ('STEWARD', 'TAG', 'COMMENT') THEN 2
                    ELSE 3
                END
            """
            cursor.execute(
                # The ORDER BY fragment is static; pagination and limits are bound.
                f"SELECT sync_id, sync_type, table_full_name, payload_json, attempts, queued_by "  # nosec B608
                f"FROM user_data.pending_sync "
                f"WHERE status = 'pending' AND attempts < %(max)s "
                f"ORDER BY {priority_sql} ASC, queued_at ASC LIMIT %(limit)s",
                {"max": max_attempts, "limit": batch_size},
            )
            return cursor.fetchall()

    def close(self) -> None:
        if self._con is not None:
            with contextlib.suppress(Exception):
                self._con.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_) -> None:
        # Owner is the daemon main loop — don't close here.
        pass

    @property
    def _claims_sync_atomically(self) -> bool:
        return False

    @property
    def open(self) -> bool:
        return self._con is not None
