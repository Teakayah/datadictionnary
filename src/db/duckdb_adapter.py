"""DuckDB local-cache adapter.

When DUCKDB_PATH points to an existing file (written by the sync job), all
read queries and app writes are served locally — no network round-trip.
The adapter translates the existing %(name)s pyformat SQL into DuckDB's
$name named-parameter style so no query code needs to change.
"""

from __future__ import annotations

import os
import re
import logging
import threading

import pandas as pd

from src.config import CATALOG_CACHE, DUCKDB_PATH, SCHEMA_CACHE, USER_DATA_PATH, is_demo_mode


_db_write_lock = threading.Lock()
_shared_connection = None


class CatalogUnavailableError(RuntimeError):
    """The local catalog cannot be queried."""


def _duckdb_available() -> bool:
    return bool(DUCKDB_PATH and os.path.exists(DUCKDB_PATH))


def _to_duckdb_sql(sql: str, params: dict) -> tuple:
    """Convert pyformat SQL (%(name)s) and parameter dictionary to DuckDB named parameters ($name).

    DuckDB does not natively unroll Python lists passed to an `IN` clause parameter marker
    (unlike some other DB-APIs). This function intercepts list/tuple parameters targeting an
    `IN %(name)s` clause and rewrites the SQL to use DuckDB's native `= ANY($name)` array
    operator instead, ensuring cross-driver compatibility.

    Args:
        sql (str): The SQL query string using pyformat placeholders.
        params (dict): A dictionary of parameters to interpolate.

    Returns:
        tuple: A tuple containing the converted SQL string and the converted parameters dictionary.
    """
    if not params:
        return sql, {}
    converted = {}
    result = sql
    for name, value in params.items():
        if isinstance(value, (list, tuple)):
            # Replace `IN %(name)s` with `= ANY($name)`
            #
            # WHY IT EXISTS:
            # DuckDB natively supports `= ANY($name)` instead of the traditional `IN` clause
            # for passing arrays. Since the current backend assumes pyformat placeholder strings,
            # this regex translates those placeholders to the `= ANY` syntax, enabling the DuckDB
            # adapter to properly digest dynamically injected array parameters (like permission groups).
            #
            # REGEX BREAKDOWN:
            # \b         - Word boundary to ensure we match 'IN' as a whole word
            # IN\s+      - Matches 'IN' followed by one or more whitespace characters
            # %\(        - Matches the literal string '%('
            # {name}     - Interpolates the parameter name
            # \)s        - Matches the literal string ')s'
            #
            # Example translation: "IN %(groups)s" -> "= ANY($groups)"
            result = re.sub(
                rf"\bIN\s+%\({re.escape(name)}\)s",
                f"= ANY(${name})",
                result,
                flags=re.IGNORECASE,
            )
            converted[name] = list(value)
        else:
            converted[name] = value
    # Convert remaining pyformat placeholders to DuckDB named parameters.
    #
    # WHY IT EXISTS:
    # The application codebase standardizes on pyformat (e.g., `%(param)s`) for SQL placeholders.
    # DuckDB's Python API requires named parameters with a dollar sign prefix (e.g., `$param`).
    # This regex ensures compatibility by translating standard pyformat placeholders into the DuckDB
    # required format just before the query is executed.
    #
    # REGEX BREAKDOWN:
    # %\(        - Matches literal '%('
    # (\w+)      - Capturing group 1: Matches one or more word characters (the parameter name)
    # \)s        - Matches literal ')s'
    # Example replacement: "%(user_id)s" -> "$user_id"
    result = re.sub(r"%\((\w+)\)s", r"$\1", result)
    # DuckDB compatibility: current_timestamp() → current_localtimestamp()
    result = result.replace("current_timestamp()", "current_localtimestamp()")
    return result, converted

_SCHEMA_STATEMENTS = (
    """
        CREATE TABLE IF NOT EXISTS user_data.comments (
            comment_id        VARCHAR PRIMARY KEY,
            object_type       VARCHAR,
            object_name       VARCHAR,
            comment_text      VARCHAR,
            author_name       VARCHAR,
            author_email      VARCHAR,
            created_at        TIMESTAMP,
            steward_email     VARCHAR,
            parent_comment_id VARCHAR
        )
    """,
    """
        CREATE TABLE IF NOT EXISTS user_data.business_name_overrides (
            table_full_name VARCHAR,
            column_name     VARCHAR,
            business_name   VARCHAR,
            definition      VARCHAR,
            edited_by       VARCHAR,
            edited_at       TIMESTAMP,
            status          VARCHAR DEFAULT 'published',
            PRIMARY KEY (table_full_name, column_name)
        )
    """,
    """
        ALTER TABLE user_data.business_name_overrides
        ADD COLUMN IF NOT EXISTS status VARCHAR DEFAULT 'published'
    """,
    """
        CREATE TABLE IF NOT EXISTS user_data.table_metadata_overrides (
            table_full_name VARCHAR PRIMARY KEY,
            description     VARCHAR,
            steward_email   VARCHAR,
            updated_by      VARCHAR,
            updated_at      TIMESTAMP
        )
    """,
    """
        CREATE TABLE IF NOT EXISTS user_data.table_business_name_overrides (
            table_full_name        VARCHAR PRIMARY KEY,
            business_name_en       VARCHAR,
            business_name_fr       VARCHAR,
            business_definition_en VARCHAR,
            business_definition_fr VARCHAR,
            edited_by              VARCHAR,
            edited_at              TIMESTAMP,
            status                 VARCHAR DEFAULT 'pending_approval'
        )
    """,
    """
        CREATE TABLE IF NOT EXISTS user_data.audit_log (
            event_id        VARCHAR PRIMARY KEY,
            event_type      VARCHAR,
            object_type     VARCHAR,
            object_name     VARCHAR,
            actor_email     VARCHAR,
            old_value       VARCHAR,
            new_value       VARCHAR,
            created_at      TIMESTAMP
        )
    """,
    """
        CREATE TABLE IF NOT EXISTS user_data.user_preferences (
            user_oid        VARCHAR NOT NULL,
            table_full_name VARCHAR NOT NULL,
            pref_type       VARCHAR NOT NULL,
            last_interacted TIMESTAMP NOT NULL,
            PRIMARY KEY (user_oid, table_full_name, pref_type)
        )
    """,
    """
        CREATE TABLE IF NOT EXISTS user_data.pipeline_definitions (
            pipeline_id         VARCHAR PRIMARY KEY,
            title               VARCHAR NOT NULL,
            description         VARCHAR,
            backend             VARCHAR NOT NULL,
            databricks_job_id   VARCHAR,
            adf_subscription_id VARCHAR,
            adf_resource_group  VARCHAR,
            adf_factory_name    VARCHAR,
            adf_pipeline_name   VARCHAR,
            ado_organization    VARCHAR,
            ado_project         VARCHAR,
            ado_pipeline_id     VARCHAR,
            created_by          VARCHAR,
            created_at          TIMESTAMP NOT NULL
        )
    """,
    """
        CREATE TABLE IF NOT EXISTS user_data.pipeline_runs (
            pipeline_id    VARCHAR PRIMARY KEY,
            backend_run_id VARCHAR NOT NULL,
            triggered_by   VARCHAR,
            triggered_at   TIMESTAMP NOT NULL,
            status         VARCHAR,
            last_checked   TIMESTAMP
        )
    """,
    """
        CREATE TABLE IF NOT EXISTS user_data.cms_posts (
            post_id      VARCHAR PRIMARY KEY,
            post_type    VARCHAR NOT NULL,
            title        VARCHAR NOT NULL,
            body         VARCHAR,
            table_ref    VARCHAR,
            author_email VARCHAR NOT NULL,
            created_at   TIMESTAMP NOT NULL,
            expires_at   TIMESTAMP
        )
    """,
    """
        CREATE TABLE IF NOT EXISTS user_data.site_settings (
            key        VARCHAR PRIMARY KEY,
            value      VARCHAR NOT NULL,
            updated_at TIMESTAMP,
            updated_by VARCHAR
        )
    """,
    """
        CREATE TABLE IF NOT EXISTS user_data.pending_sync (
            sync_id         VARCHAR PRIMARY KEY,
            sync_type       VARCHAR NOT NULL, -- COLUMN_DEF, TABLE_DESC, AUDIT, COMMENT, TAG, STEWARD
            table_full_name VARCHAR,
            payload_json    VARCHAR, -- Store type-specific data (e.g., tag key/value, comment author)
            queued_by       VARCHAR,
            queued_at       TIMESTAMP NOT NULL,
            status          VARCHAR NOT NULL DEFAULT 'pending',
            attempts        INTEGER  NOT NULL DEFAULT 0,
            last_error      VARCHAR,
            last_attempt_at TIMESTAMP,
            completed_at    TIMESTAMP
        )
    """,
    # Migration for pre-existing user_data files that pre-date last_attempt_at.
    # DuckDB's ALTER TABLE ADD COLUMN IF NOT EXISTS is supported >=0.10.
    """
        ALTER TABLE user_data.pending_sync
        ADD COLUMN IF NOT EXISTS last_attempt_at TIMESTAMP
    """,
    """
        CREATE TABLE IF NOT EXISTS user_data.notifications (
            notification_id  VARCHAR PRIMARY KEY,
            user_oid         VARCHAR NOT NULL,
            table_full_name  VARCHAR NOT NULL,
            change_type      VARCHAR NOT NULL,
            changed_by       VARCHAR,
            summary          VARCHAR NOT NULL,
            created_at       TIMESTAMP NOT NULL,
            read_at          TIMESTAMP
        )
    """,
    """
        CREATE TABLE IF NOT EXISTS user_data.search_analytics (
            query         VARCHAR,
            results_count INTEGER,
            user_email    VARCHAR,
            timestamp     TIMESTAMP DEFAULT current_timestamp
        )
    """,
)

def _initialize_schema(con):
    """Initialize user data tables with primary keys (if they don't exist)."""
    con.execute(";\n".join(_SCHEMA_STATEMENTS))


def _ensure_user_data_attached(con, safe_user_data_path: str, read_only: bool = False) -> None:
    """Attach the persistent user_data DuckDB database.

    When ``read_only`` is True and the user_data file already exists on disk,
    attaches with ``(READ_ONLY)`` so multi-worker / multi-pod read-only
    processes (such as ``dd-api``) do not collide on exclusive DuckDB file
    locks. When ``read_only`` is False (or the file does not exist yet),
    attaches read-write and initializes the schema.
    """
    if read_only and safe_user_data_path and os.path.exists(USER_DATA_PATH):
        con.execute(f'ATTACH IF NOT EXISTS \'{safe_user_data_path}\' AS "user_data" (READ_ONLY)')
    else:
        con.execute(f'ATTACH IF NOT EXISTS \'{safe_user_data_path}\' AS "user_data"')
        _initialize_schema(con)


def _get_shared_duckdb_connection(read_only: bool | None = None):
    """Singleton connection shared across all Streamlit sessions/threads.

    Uses double-checked locking so the connection is created once and reused.
    Returns None (without caching it) when the DuckDB file isn't available yet,
    so the next call retries — matching the validate= behaviour of st.cache_resource.
    """
    global _shared_connection
    if _shared_connection is not None:
        return _shared_connection
    if not _duckdb_available():
        return None
    if read_only is None:
        read_only = os.getenv("DUCKDB_READ_ONLY", "false").lower() in ("1", "true", "yes")
    with _db_write_lock:
        if _shared_connection is not None:  # re-check after acquiring lock
            return _shared_connection
        import duckdb
        con = None
        try:
            ext_dir = os.getenv("DUCKDB_EXTENSION_DIRECTORY", "").strip()
            connect_kwargs = {"config": {"extension_directory": ext_dir}} if ext_dir else {}
            con = duckdb.connect(":memory:", **connect_kwargs)

            def _escape_id(val: str) -> str:
                return '"' + val.replace('"', '""') + '"'

            # Sanitize paths to prevent SQL injection when using f-strings for ATTACH
            safe_duckdb_path = DUCKDB_PATH.replace("\x00", "").replace("'", "''") if DUCKDB_PATH else ""
            safe_user_data_path = USER_DATA_PATH.replace("\x00", "").replace("'", "''") if USER_DATA_PATH else ""

            # Attach the main read-only cache
            con.execute(f"ATTACH '{safe_duckdb_path}' AS {_escape_id(CATALOG_CACHE)} (READ_ONLY)")
            # Attach the persistent user data database
            _ensure_user_data_attached(con, safe_user_data_path, read_only=read_only)

            _shared_connection = con
            return con
        except Exception as e:
            if con is not None:
                con.close()
            logging.error("Failed to initialize shared DuckDB connection: %s", e)
            return None


def _clear_shared_duckdb_connection() -> None:
    global _shared_connection
    _shared_connection = None


# Attach .clear() so callers (tests, admin tooling) can reset the singleton
# the same way they did when this was decorated with @st.cache_resource.
_get_shared_duckdb_connection.clear = _clear_shared_duckdb_connection


class _DuckDBCursor:
    """Cursor-like wrapper around a shared DuckDB connection.

    Allows concurrent reads via standard execution, while utilizing a global
    lock for write operations to ensure thread safety across Streamlit sessions.
    """

    def __init__(self, con):
        self._con = con
        self._rel = None

    def execute(self, sql: str, params=None):
        """Translates pyformat query parameters to DuckDB syntax and executes the query."""
        if self._con is None:
            self._rel = None
            return
        if params is None:
            self._rel = self._con.execute(sql)
        elif isinstance(params, dict):
            converted_sql, converted_params = _to_duckdb_sql(sql, params)
            self._rel = self._con.execute(converted_sql, converted_params)
        else:
            self._rel = self._con.execute(sql, params)

    def execute_write(self, sql: str, params=None):
        """Thread-safe write execution wrapped in a lock."""
        with _db_write_lock:
            self.execute(sql, params)

    def executemany(self, sql: str, params=None):
        if self._con is None:
            self._rel = None
            return
        if params is None:
            self._rel = self._con.executemany(sql)
        else:
            # DuckDB's executemany requires native parameters ($name),
            # but we receive a list of dicts with pyformat syntax.
            # We must convert the SQL once using the first dictionary,
            # then convert all parameter dictionaries to maintain compatibility.
            if isinstance(params, (list, tuple)) and len(params) > 0 and isinstance(params[0], dict):
                converted_sql, _ = _to_duckdb_sql(sql, params[0])
                converted_params = []
                for p in params:
                    _, cp = _to_duckdb_sql(sql, p)
                    converted_params.append(cp)
                self._rel = self._con.executemany(converted_sql, converted_params)
            else:
                self._rel = self._con.executemany(sql, params)

    def executemany_write(self, sql: str, params=None):
        """Thread-safe batch write execution wrapped in a lock."""
        with _db_write_lock:
            self.executemany(sql, params)

    def fetchall(self):
        if self._rel is None:
            return []
        return self._rel.fetchall()

    def fetchall_as_pandas(self):
        if self._rel is None:
            return pd.DataFrame()
        return self._rel.df()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        # We do NOT close the shared connection!
        pass


class _DuckDBConn:
    """Connection-like wrapper that uses the shared singleton connection.

    This wrapper shares a single underlying DuckDB connection across all
    Streamlit sessions. The __exit__ method deliberately skips closing the
    connection so it remains available for subsequent queries.

    WHY IT EXISTS:
    DuckDB only allows a single process to hold a write lock on a database file.
    In a Streamlit environment, multiple threads (representing user sessions) might
    attempt to write to the `user_data` database simultaneously. By forcing all threads
    to use a shared singleton connection protected by a thread lock (`_db_write_lock`),
    we prevent concurrency errors and file-lock contention while avoiding the overhead
    of constantly reopening the database.
    """

    def __init__(self, path: str, read_only: bool | None = None):
        if read_only is None:
            read_only = os.getenv("DUCKDB_READ_ONLY", "false").lower() in ("1", "true", "yes")
        self._read_only = read_only
        self._con = _get_shared_duckdb_connection(read_only=read_only)

    def _ensure_user_data_attached(self) -> None:
        if self._con is None:
            return
        safe_user_data_path = USER_DATA_PATH.replace("\x00", "").replace("'", "''") if USER_DATA_PATH else ""
        _ensure_user_data_attached(self._con, safe_user_data_path, read_only=self._read_only)

    def cursor(self):
        """Returns a new wrapper cursor that shares the singleton connection to prevent file-locking errors."""
        return _DuckDBCursor(self._con)

    def execute(self, sql: str, params=None):
        """Executes a SQL query directly using a temporary cursor."""
        cur = _DuckDBCursor(self._con)
        cur.execute(sql, params)
        return cur

    def __enter__(self):
        return self

    def __exit__(self, *_):
        pass

    @property
    def open(self):
        return self._con is not None


def _run_duckdb_query(query, params=None):
    """Uncached DuckDB query — local file is fast enough that caching adds
    overhead rather than benefit, and skipping the cache means the app
    always sees the freshest file after the nightly sync."""
    conn = _get_shared_duckdb_connection()
    if conn is None:
        raise CatalogUnavailableError("The local catalog could not be opened.")
    if isinstance(params, dict):
        query, params = _to_duckdb_sql(query, params)
    # A separate cursor keeps each request's results attached to its own query.
    with conn.cursor() as cursor:
        return cursor.execute(query, params).fetchdf()


def warm_search_catalog(*, required: bool = False) -> None:
    """Open the local search connection and verify its core catalog tables are readable."""
    if not required and (is_demo_mode() or not DUCKDB_PATH):
        return
    if not _duckdb_available():
        raise CatalogUnavailableError("The local catalog file is unavailable.")
    if required and (not USER_DATA_PATH or not os.path.isfile(USER_DATA_PATH)):
        raise CatalogUnavailableError("The local user-data file is unavailable.")
    connection = _get_shared_duckdb_connection()
    if connection is None:
        raise CatalogUnavailableError("The local catalog could not be opened.")

    catalog = f"{CATALOG_CACHE}.{SCHEMA_CACHE}"
    try:
        with connection.cursor() as cursor:
            cursor.execute(f"""
                SELECT
                    (SELECT full_name FROM {catalog}.tables_metadata LIMIT 1),
                    (SELECT table_full_name FROM {catalog}.columns_metadata LIMIT 1),
                    (SELECT principal FROM {catalog}.permissions_cache LIMIT 1),
                    (SELECT table_full_name FROM {catalog}.data_quality_cache LIMIT 1),
                    (SELECT table_full_name FROM user_data.table_metadata_overrides LIMIT 1),
                    (SELECT table_full_name FROM user_data.business_name_overrides LIMIT 1)
            """).fetchdf()  # nosec B608
    except Exception:
        # Let the next readiness probe attach a replacement snapshot. Existing
        # callers retain their connection until their request finishes.
        with _db_write_lock:
            if _shared_connection is connection:
                _clear_shared_duckdb_connection()
        raise


def get_user_data_adapter():
    """Return the configured user_data adapter (write-behind runtime or DuckDB)."""
    from src.db.write_behind import get_write_behind_runtime, write_behind_active

    if write_behind_active():
        return get_write_behind_runtime()
    return _DuckDBConn(DUCKDB_PATH)
