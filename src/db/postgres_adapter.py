"""PostgreSQL user_data adapter for multi-replica HA deployments.

Replaces the single-writer DuckDB user_data file when ``USER_DATA_BACKEND=postgres``
and ``POSTGRES_DSN`` is configured. Uses ``SELECT ... FOR UPDATE SKIP LOCKED``
for multi-worker safe sync-queue draining and supports pyformat ``%(name)s``
queries from the rest of the application.
"""
from __future__ import annotations

import contextlib
import logging
import re
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Optional

import pandas as pd

from src.config import get_postgres_dsn, get_user_data_backend

logger = logging.getLogger(__name__)


def is_postgres_backend() -> bool:
    """Return True when USER_DATA_BACKEND is configured to 'postgres'."""
    return get_user_data_backend() == "postgres"


def validate_postgres_config() -> None:
    """Validate that POSTGRES_DSN is set when USER_DATA_BACKEND=postgres."""
    if is_postgres_backend() and not get_postgres_dsn():
        raise RuntimeError(
            "POSTGRES_DSN must be set when USER_DATA_BACKEND=postgres."
        )


def _to_postgres_sql(sql: str, params: Any = None) -> tuple[str, Any]:
    """Translate DuckDB-flavored application SQL to PostgreSQL syntax."""
    translated = sql.replace("current_localtimestamp()", "CURRENT_TIMESTAMP")
    translated = translated.replace("current_timestamp()", "CURRENT_TIMESTAMP")
    translated = re.sub(
        r"payload_json\s*->>\s*'([^']+)'",
        r"payload_json::jsonb->>'\1'",
        translated,
    )
    if re.search(r"\bINSERT\s+OR\s+IGNORE\s+INTO\b", translated, flags=re.IGNORECASE):
        translated = re.sub(
            r"\bINSERT\s+OR\s+IGNORE\s+INTO\b",
            "INSERT INTO",
            translated,
            flags=re.IGNORECASE,
        )
        if "ON CONFLICT" not in translated.upper():
            translated = translated.rstrip().rstrip(";") + " ON CONFLICT DO NOTHING"

    if params is None:
        return translated, None

    if isinstance(params, dict):
        converted: dict[str, Any] = {}
        for name, value in params.items():
            if isinstance(value, (list, tuple)):
                translated = re.sub(
                    rf"\bIN\s+%\({re.escape(name)}\)s",
                    f"= ANY(%({name})s)",
                    translated,
                    flags=re.IGNORECASE,
                )
                converted[name] = list(value)
            else:
                converted[name] = value
        return translated, converted

    if isinstance(params, (list, tuple)):
        # Convert positional '?' markers to '%s' for psycopg / DB-API drivers
        translated = translated.replace("?", "%s")
        return translated, tuple(params)

    return translated, params


_POSTGRES_SCHEMA_STATEMENTS: tuple[str, ...] = (
    "CREATE SCHEMA IF NOT EXISTS user_data",
    """
    CREATE TABLE IF NOT EXISTS user_data.comments (
        comment_id        TEXT PRIMARY KEY,
        object_type       TEXT,
        object_name       TEXT,
        comment_text      TEXT,
        author_name       TEXT,
        author_email      TEXT,
        created_at        TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
        steward_email     TEXT,
        parent_comment_id TEXT
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS user_data.business_name_overrides (
        table_full_name TEXT NOT NULL,
        column_name     TEXT NOT NULL,
        business_name   TEXT,
        definition      TEXT,
        edited_by       TEXT,
        edited_at       TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
        status          TEXT NOT NULL DEFAULT 'published',
        PRIMARY KEY (table_full_name, column_name)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS user_data.table_metadata_overrides (
        table_full_name TEXT PRIMARY KEY,
        description     TEXT,
        steward_email   TEXT,
        updated_by      TEXT,
        updated_at      TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS user_data.table_business_name_overrides (
        table_full_name        TEXT PRIMARY KEY,
        business_name_en       TEXT,
        business_name_fr       TEXT,
        business_definition_en TEXT,
        business_definition_fr TEXT,
        edited_by              TEXT,
        edited_at              TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
        status                 TEXT NOT NULL DEFAULT 'pending_approval'
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS user_data.audit_log (
        event_id    TEXT PRIMARY KEY,
        event_type  TEXT,
        object_type TEXT,
        object_name TEXT,
        actor_email TEXT,
        old_value   TEXT,
        new_value   TEXT,
        created_at  TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS user_data.admin_audit_events (
        event_id       TEXT PRIMARY KEY,
        correlation_id TEXT NOT NULL,
        service        TEXT NOT NULL,
        environment    TEXT NOT NULL,
        actor_email    TEXT NOT NULL,
        actor_role     TEXT NOT NULL,
        action         TEXT NOT NULL,
        resource       TEXT NOT NULL,
        outcome        TEXT NOT NULL,
        created_at     TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
        details_json   TEXT
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS user_data.user_preferences (
        user_oid        TEXT NOT NULL,
        table_full_name TEXT NOT NULL,
        pref_type       TEXT NOT NULL,
        last_interacted TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
        PRIMARY KEY (user_oid, table_full_name, pref_type)
    )
    """,
    """
    CREATE OR REPLACE VIEW user_data.preferences AS
    SELECT user_oid, table_full_name, pref_type, last_interacted
    FROM user_data.user_preferences
    """,
    """
    CREATE TABLE IF NOT EXISTS user_data.pipeline_definitions (
        pipeline_id         TEXT PRIMARY KEY,
        title               TEXT NOT NULL,
        description         TEXT,
        backend             TEXT NOT NULL,
        databricks_job_id   TEXT,
        adf_subscription_id TEXT,
        adf_resource_group  TEXT,
        adf_factory_name    TEXT,
        adf_pipeline_name   TEXT,
        ado_organization    TEXT,
        ado_project         TEXT,
        ado_pipeline_id     TEXT,
        created_by          TEXT,
        created_at          TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS user_data.pipeline_runs (
        pipeline_id    TEXT PRIMARY KEY,
        backend_run_id TEXT NOT NULL,
        triggered_by   TEXT,
        triggered_at   TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
        status         TEXT,
        last_checked   TIMESTAMPTZ
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS user_data.cms_posts (
        post_id      TEXT PRIMARY KEY,
        post_type    TEXT NOT NULL,
        title        TEXT NOT NULL,
        body         TEXT,
        table_ref    TEXT,
        author_email TEXT NOT NULL,
        created_at   TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
        expires_at   TIMESTAMPTZ
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS user_data.site_settings (
        key        TEXT PRIMARY KEY,
        value      TEXT NOT NULL,
        updated_at TIMESTAMPTZ,
        updated_by TEXT
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS user_data.pending_sync (
        sync_id         TEXT PRIMARY KEY,
        sync_type       TEXT NOT NULL,
        table_full_name TEXT,
        payload_json    TEXT,
        queued_by       TEXT,
        queued_at       TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
        status          TEXT NOT NULL DEFAULT 'pending',
        attempts        INTEGER NOT NULL DEFAULT 0,
        last_error      TEXT,
        last_attempt_at TIMESTAMPTZ,
        completed_at    TIMESTAMPTZ
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS user_data.notifications (
        notification_id TEXT PRIMARY KEY,
        user_oid        TEXT NOT NULL,
        table_full_name TEXT NOT NULL,
        change_type     TEXT NOT NULL,
        changed_by      TEXT,
        summary         TEXT NOT NULL,
        created_at      TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
        read_at         TIMESTAMPTZ
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS user_data.search_analytics (
        query         TEXT,
        results_count INTEGER,
        user_email    TEXT,
        timestamp     TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_pending_sync_status_queued ON user_data.pending_sync (status, queued_at)",
    "CREATE INDEX IF NOT EXISTS idx_audit_log_created_at ON user_data.audit_log (created_at DESC)",
    "CREATE INDEX IF NOT EXISTS idx_admin_audit_corr ON user_data.admin_audit_events (correlation_id)",
)


def _default_pg_connect(dsn: str):
    """Open a PostgreSQL DB-API connection using psycopg (v3) or psycopg2."""
    try:
        import psycopg
        return psycopg.connect(dsn)
    except ImportError:
        pass
    try:
        import psycopg2
        return psycopg2.connect(dsn)
    except ImportError as exc:
        raise RuntimeError(
            "PostgreSQL backend selected (USER_DATA_BACKEND=postgres) but neither "
            "'psycopg' nor 'psycopg2' is installed."
        ) from exc


class _PostgresCursor:
    """Cursor wrapper providing DuckDB-compatible methods over PostgreSQL."""

    def __init__(self, adapter: PostgresUserDataAdapter, conn=None) -> None:
        self._adapter = adapter
        self._external_conn = conn
        self._conn = conn
        self._cur = None
        self._rows: list[tuple] = []
        self._columns: list[str] = []

    def _ensure_open(self):
        if self._conn is None:
            self._conn = self._adapter._open_connection()
        if self._cur is None:
            self._cur = self._conn.cursor()

    def execute(self, sql: str, params: Any = None):
        self._ensure_open()
        pg_sql, pg_params = _to_postgres_sql(sql, params)
        if pg_params is None:
            self._cur.execute(pg_sql)
        else:
            self._cur.execute(pg_sql, pg_params)
        if getattr(self._cur, "description", None):
            self._columns = [d[0] for d in self._cur.description]
            self._rows = list(self._cur.fetchall() or [])
        else:
            self._columns = []
            self._rows = []
        return self

    def execute_write(self, sql: str, params: Any = None):
        self.execute(sql, params)
        if self._external_conn is None and self._conn is not None:
            self._conn.commit()
        return self

    def executemany(self, sql: str, params_seq: Any = None):
        self._ensure_open()
        if params_seq is None:
            return self
        items = list(params_seq)
        if not items:
            return self
        pg_sql, _ = _to_postgres_sql(sql, items[0])
        converted_items = [_to_postgres_sql(sql, item)[1] for item in items]
        self._cur.executemany(pg_sql, converted_items)
        return self

    def executemany_write(self, sql: str, params_seq: Any = None):
        self.executemany(sql, params_seq)
        if self._external_conn is None and self._conn is not None:
            self._conn.commit()
        return self

    def fetchall(self) -> list[tuple]:
        return list(self._rows)

    def fetchall_as_pandas(self) -> pd.DataFrame:
        if not self._columns:
            return pd.DataFrame()
        return pd.DataFrame(self._rows, columns=self._columns)

    def __enter__(self):
        return self

    def __exit__(self, exc_type, *_):
        with contextlib.suppress(Exception):
            if self._cur is not None:
                self._cur.close()
        if self._external_conn is None and self._conn is not None:
            if exc_type is not None:
                with contextlib.suppress(Exception):
                    self._conn.rollback()
            with contextlib.suppress(Exception):
                self._conn.close()
            self._conn = None


class PostgresUserDataAdapter:
    """Multi-process-safe PostgreSQL storage adapter for mutable user_data."""

    _claims_sync_atomically = True

    def __init__(
        self,
        dsn: Optional[str] = None,
        *,
        conn_factory: Optional[Callable[[str], Any]] = None,
        auto_migrate: bool = False,
    ) -> None:
        self._dsn = (dsn if dsn is not None else get_postgres_dsn()).strip()
        self._conn_factory = conn_factory or _default_pg_connect
        if not self._dsn and conn_factory is None:
            raise RuntimeError("POSTGRES_DSN must be set when initializing PostgresUserDataAdapter.")
        if auto_migrate:
            self.migrate_schema()

    def _open_connection(self):
        return self._conn_factory(self._dsn)

    @property
    def open(self) -> bool:
        return bool(self._dsn or self._conn_factory is not _default_pg_connect)

    def cursor(self) -> _PostgresCursor:
        return _PostgresCursor(self)

    def execute(self, sql: str, params: Any = None) -> _PostgresCursor:
        cur = self.cursor()
        try:
            cur.execute(sql, params)
        except Exception:
            cur.__exit__(Exception, None, None)
            raise
        cur.__exit__(None, None, None)
        return cur

    @contextlib.contextmanager
    def transaction(self):
        """Yield a cursor bound to an explicit ACID transaction."""
        conn = self._open_connection()
        try:
            with _PostgresCursor(self, conn=conn) as cur:
                yield cur
            conn.commit()
        except Exception:
            with contextlib.suppress(Exception):
                conn.rollback()
            raise
        finally:
            with contextlib.suppress(Exception):
                conn.close()

    def migrate_schema(self) -> None:
        """Create the user_data schema, tables, and indexes idempotently."""
        with self.transaction() as cur:
            for stmt in _POSTGRES_SCHEMA_STATEMENTS:
                cur.execute(stmt)

    def claim_pending_sync_batch(
        self,
        batch_size: int = 25,
        max_attempts: int = 3,
    ) -> list[tuple]:
        """Atomically claim a prioritized batch of pending sync rows using SKIP LOCKED."""
        sql = """
            WITH claimed AS (
                SELECT sync_id
                FROM user_data.pending_sync
                WHERE status = 'pending' AND attempts < %(max)s
                ORDER BY
                    CASE
                        WHEN sync_type IN ('COLUMN_DEF', 'TABLE_DESC', 'TABLE_BUSINESS_NAME') THEN 1
                        WHEN sync_type IN ('STEWARD', 'TAG', 'COMMENT') THEN 2
                        ELSE 3
                    END ASC,
                    queued_at ASC
                LIMIT %(limit)s
                FOR UPDATE SKIP LOCKED
            )
            UPDATE user_data.pending_sync p
            SET status = 'syncing',
                attempts = p.attempts + 1,
                last_attempt_at = CURRENT_TIMESTAMP
            FROM claimed
            WHERE p.sync_id = claimed.sync_id
            RETURNING p.sync_id, p.sync_type, p.table_full_name, p.payload_json, p.attempts, p.queued_by
        """
        with self.transaction() as cur:
            cur.execute(sql, {"max": max_attempts, "limit": batch_size})
            return cur.fetchall()

    def recover_stale_rows(self, timeout_s: int = 300) -> int:
        """Reset rows stuck in 'syncing' longer than *timeout_s* back to 'pending'."""
        cutoff = datetime.now(timezone.utc) - timedelta(seconds=timeout_s)
        sql = """
            UPDATE user_data.pending_sync
            SET status = 'pending'
            WHERE status = 'syncing'
              AND last_attempt_at IS NOT NULL
              AND last_attempt_at < %(cutoff)s
            RETURNING sync_id
        """
        with self.transaction() as cur:
            cur.execute(sql, {"cutoff": cutoff})
            return len(cur.fetchall())

    def close(self) -> None:
        pass

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()


_postgres_adapter: Optional[PostgresUserDataAdapter] = None


def get_postgres_adapter() -> PostgresUserDataAdapter:
    """Return a configured PostgresUserDataAdapter singleton (initializing schema once)."""
    global _postgres_adapter
    dsn = get_postgres_dsn()
    if _postgres_adapter is not None and _postgres_adapter._dsn == dsn:
        return _postgres_adapter
    validate_postgres_config()
    _postgres_adapter = PostgresUserDataAdapter(dsn, auto_migrate=True)
    return _postgres_adapter


def reset_postgres_adapter() -> None:
    """Clear the cached adapter singleton (for tests)."""
    global _postgres_adapter
    _postgres_adapter = None
