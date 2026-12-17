"""DB connection router and base query executor.

Provides the write-connection helper and a backend-agnostic run_query()
that dispatches to DuckDB (if available) or Databricks. Demo-mode
interception (returning _DEMO_* fixtures) lives directly within the
run_query() function to ensure this module handles the 3-tier routing
architecture (Demo -> DuckDB -> Databricks) transparently for callers.
"""
from __future__ import annotations


import csv
import io
import json
import os
from pathlib import Path
import re
import threading
from typing import Any
import pandas as pd
import numpy as np
import streamlit as st
from platform_core.admin import sanitize_csv_cell
from src.i18n import get_current_locale
import logging
from src.config import is_demo_mode, CATALOG_CACHE, SCHEMA_CACHE
from src.demo.data import (
    _DEMO_TABLES,
    _DEMO_RELATED,
    _DEMO_LINEAGE,
    _DEMO_COLUMNS,
    _DEMO_GRANTS,
    _DEMO_SCHEMA_GROUPS,
    _DEMO_GLOSSARY,
)


from src.db.duckdb_adapter import _duckdb_available, _DuckDBConn, _run_duckdb_query
from src.db.databricks_adapter import _read_databricks_query, _run_databricks_query





def business_name_expr(table_alias: str = "m", *, locale: str | None = None) -> str:
    """Select a localized business name, falling back to the technical name."""
    col = "business_name_fr" if (locale or get_current_locale()) == "fr" else "business_name_en"
    return f"COALESCE({table_alias}.{col}, {table_alias}.table_name)"


def business_definition_expr(table_alias: str = "m", *, locale: str | None = None) -> str:
    """Select a localized business definition."""
    col = "business_definition_fr" if (locale or get_current_locale()) == "fr" else "business_definition_en"
    return f"{table_alias}.{col}"


def _build_auth_filters(groups: list | tuple) -> tuple[str, dict]:
    """Helper to build authorization SQL and params for queries.

    WHY IT EXISTS:
    Acts as a fundamental security/authorization filter. This creates a dynamic
    number of pyformat parameter placeholders (e.g., `%(group_0)s`) and maps
    them to the provided AD groups. This allows secure, parameterized filtering
    of Unity Catalog metadata against the user's group memberships while preventing
    SQL injection.

    Args:
        groups (list | tuple): A list or tuple of string group IDs the user belongs to.

    Returns:
        tuple[str, dict]: A tuple containing:
            1. The comma-separated pyformat placeholders string
            2. A dictionary mapping placeholder names to group string values
    """
    if not groups:
        return "''", {}

    group_placeholders = ", ".join(f"%(group_{i})s" for i in range(len(groups)))
    params = {f"group_{i}": group for i, group in enumerate(groups)}

    return group_placeholders, params


def _get_override_table_name(table_type: str = "table_metadata") -> str:
    """Helper to resolve the override table name based on DuckDB availability."""
    if _duckdb_available():
        return f"user_data.{table_type}_overrides"
    return f"{CATALOG_CACHE}.{SCHEMA_CACHE}.{table_type}_overrides"


def _get_write_connection():
    """Return a DuckDB connection for write operations.

    Streamlit pods only ever write locally to DuckDB (user_data file).
    The sidecar sync daemon is the sole intentional Databricks writer
    (see ADR 004); pods enqueue into ``user_data.pending_sync`` and the
    daemon drains it. If DuckDB is unavailable, the app cannot accept
    writes — raise instead of silently opening a per-call Databricks
    session.
    """
    if not _duckdb_available():
        raise RuntimeError(
            "DuckDB is unavailable — cannot accept writes. "
            "Set DUCKDB_PATH and ensure the catalog file exists. "
            "Direct Databricks writes were removed; the "
            "sidecar sync daemon is the only intentional Databricks writer."
        )
    from src.config import DUCKDB_PATH
    return _DuckDBConn(DUCKDB_PATH)


def get_db_connection():
    """Return a DB connection for read queries (DuckDB → Databricks fallback)."""
    if _duckdb_available():
        from src.config import DUCKDB_PATH

        return _DuckDBConn(DUCKDB_PATH)
    from src.db.databricks_adapter import _get_databricks_connection

    return _get_databricks_connection()


def _base_run_query(query: str, params=None, *, cache: bool = True) -> pd.DataFrame:
    """Execute a SQL read query against DuckDB (if available) or Databricks.

    This is the backend-only dispatcher — it has no demo-mode logic.
    It is used by run_query() after demo-mode interception, and directly by
    admin/health queries that guard the demo branch themselves.
    """
    if _duckdb_available():
        return _run_duckdb_query(query, params)
    executor = _run_databricks_query if cache else _read_databricks_query
    return executor(query, params)


def run_query(query, params=None, *, cache: bool = True):
    """Execute a read query against the configured database.

    This is the primary public entry point for data fetching in the application.
    It implements a 3-tier routing architecture:
    1. Demo mode (mock data): Returns static DataFrames without hitting any database.
    2. DuckDB cache: If available, routes the query to the local file for speed.
    3. Databricks SQL Warehouse: Fallback if DuckDB cache is unavailable.

    Args:
        query (str): The SQL query to execute.
        params (dict, optional): Optional dictionary of parameters to substitute into the query.
        cache (bool): Whether to use the Databricks query cache.

    Returns:
        pd.DataFrame: A pandas DataFrame containing the query results.
    """
    # ── Demo mode: return hardcoded DataFrames without hitting any DB ──────────
    if is_demo_mode():
        p = params or {}
        _has_groups = "groups" in p or any(k.startswith("group_") for k in p)
        if "full_name" in p and _has_groups:
            return _DEMO_RELATED.get(
                p["full_name"],
                pd.DataFrame(
                    columns=[
                        "full_name",
                        "table_name",
                        "catalog_name",
                        "schema_name",
                        "relationship",
                    ]
                ),
            )
        if _has_groups:
            return _DEMO_TABLES
        fn = p.get("table_full_name") or p.get("full_name") or p.get("fn", "")
        if "lineage_cache" in query:
            if "start_fn" in p:
                groups = tuple(value for key, value in p.items() if key.startswith("lin_g_"))
                return get_multi_hop_lineage(p["start_fn"], depth=p["max_depth"], groups=groups)
            return _DEMO_LINEAGE.get(
                fn,
                pd.DataFrame(columns=["direction", "entity_full_name", "entity_type"]),
            )
        if "columns_metadata" in query:
            return _DEMO_COLUMNS.get(
                fn, pd.DataFrame(columns=["column_name", "data_type", "comment"])
            )
        if "tables_metadata" in query:
            # ⚡ Bolt: Use .to_numpy() to skip index alignment overhead
            return _DEMO_TABLES[_DEMO_TABLES["full_name"].to_numpy() == fn]

        grants_df = _DEMO_GRANTS.get(fn, pd.DataFrame(columns=["principal", "privilege"]))
        caller_groups = [v for k, v in p.items() if k.startswith("grant_group_") and v]
        if caller_groups:
            allowed_principals = set(caller_groups) | {"SELECT_ALL_USERS"}
            matched = [
                row for row in grants_df.to_dict("records")
                if row.get("principal") in allowed_principals
            ]
            if not any(row.get("principal") != "SELECT_ALL_USERS" for row in matched):
                primary = next(
                    (g for g in caller_groups if g not in {"SELECT_ALL_USERS", "all_employees", "all_employees_id"}),
                    next((g for g in caller_groups if g != "SELECT_ALL_USERS"), ""),
                )
                if primary:
                    matched.insert(0, {"principal": primary, "privilege": "SELECT"})
            return pd.DataFrame(matched, columns=["principal", "privilege"])
        return grants_df

    return _base_run_query(query, params, cache=cache)


_SELECT_PRIVILEGES = frozenset({"SELECT", "ALL PRIVILEGES", "ALL_PRIVILEGES"})
_GLOSSARY_COLUMNS = [
    "term",
    "definition",
    "calculation",
    "domain",
    "steward",
    "related_tables",
]


_PREVIEW_CONN_LOCK = threading.RLock()
_PREVIEW_CONNS: dict[str, tuple[int, Any]] = {}


def clear_preview_connection_cache() -> None:
    """Close and clear all cached read-only DuckDB connections for demo previews."""
    with _PREVIEW_CONN_LOCK:
        entries = list(_PREVIEW_CONNS.values())
        _PREVIEW_CONNS.clear()
    for _, conn in entries:
        try:
            conn.close()
        except Exception:
            pass


def _evict_preview_connection(resolved_path: str) -> None:
    with _PREVIEW_CONN_LOCK:
        entry = _PREVIEW_CONNS.pop(resolved_path, None)
    if entry is not None:
        try:
            entry[1].close()
        except Exception:
            pass


def _get_preview_connection(catalog_path: str):
    """Return a cached read-only DuckDB connection keyed by resolved path and mtime_ns."""
    import duckdb

    resolved_obj = Path(catalog_path).resolve()
    resolved = str(resolved_obj)
    mtime_ns = resolved_obj.stat().st_mtime_ns
    with _PREVIEW_CONN_LOCK:
        cached = _PREVIEW_CONNS.get(resolved)
        if cached is not None and cached[0] == mtime_ns:
            return cached[1]
        if cached is not None:
            _PREVIEW_CONNS.pop(resolved, None)
            try:
                cached[1].close()
            except Exception:
                pass
        while len(_PREVIEW_CONNS) >= 4:
            _, (_, old_conn) = _PREVIEW_CONNS.popitem()
            try:
                old_conn.close()
            except Exception:
                pass
        conn = duckdb.connect(resolved, read_only=True)
        conn.execute("SET enable_external_access = false")
        _PREVIEW_CONNS[resolved] = (mtime_ns, conn)
        return conn


def get_generated_demo_preview(
    catalog_path: str, table_full_name: str, groups: tuple[str, ...],
) -> pd.DataFrame | None:
    """Read a bounded sample from the generated demo catalog. None means SELECT was denied."""
    import duckdb

    parts = table_full_name.split(".")
    if len(parts) != 3 or not all(re.fullmatch(r"[a-zA-Z_][a-zA-Z0-9_]*", part) for part in parts):
        return None
    _, schema, table = parts
    if schema.lower() == SCHEMA_CACHE.lower():
        return None

    resolved_path = str(Path(catalog_path).resolve())
    for attempt in range(2):
        conn = _get_preview_connection(catalog_path)
        try:
            with conn.cursor() as cur:
                allowed = cur.execute(
                    """
                    SELECT EXISTS (
                        SELECT 1 FROM dictionary_cache.tables_metadata m
                        JOIN dictionary_cache.permissions_cache p ON m.full_name = p.table_full_name
                        WHERE m.full_name = ? AND m.schema_name = ? AND m.table_name = ?
                          AND list_contains(?, p.principal)
                          AND list_contains(?, UPPER(TRIM(p.privilege)))
                    )
                    """,
                    [table_full_name, schema, table, [*groups, "SELECT_ALL_USERS"], sorted(_SELECT_PRIVILEGES)],
                ).fetchone()[0]
                if not allowed:
                    return None
                try:
                    return cur.execute(
                        "SELECT * FROM query_table(?) LIMIT 100",
                        [f"{schema}.{table}"],
                    ).fetchdf()
                except duckdb.CatalogException:
                    return pd.DataFrame()
        except duckdb.Error:
            _evict_preview_connection(resolved_path)
            if attempt == 1:
                raise
    return pd.DataFrame()


def _normalize_related_tables(val) -> list[str]:
    """Normalize a glossary row's related_tables column into a list of table full names."""
    if val is None:
        return []
    if isinstance(val, float) and pd.isna(val):
        return []
    if hasattr(val, "tolist") and not isinstance(val, (str, bytes)):
        val = val.tolist()
    if isinstance(val, (list, tuple)):
        return [str(x).strip() for x in val if x is not None and str(x).strip()]
    if isinstance(val, str):
        s = val.strip()
        if not s:
            return []
        if s.startswith("["):
            try:
                parsed = json.loads(s)
                if isinstance(parsed, list):
                    return [str(x).strip() for x in parsed if x is not None and str(x).strip()]
            except Exception:
                pass
        return [part.strip() for part in s.split(",") if part.strip()]
    return []


@st.cache_data(ttl="1h", show_spinner=False)
def get_authorized_table_names(groups):
    """Retrieve a set of full names for tables the user is authorized to access."""
    df = get_authorized_tables(groups)
    return set(df["full_name"].unique()) if df is not None and not df.empty else set()


@st.cache_data(ttl="1h", show_spinner=False)
def get_select_authorized_table_names(groups) -> set[str]:
    """Retrieve full names of tables where the user holds SELECT-level data privileges.

    Strictly filters on ``privilege IN ('SELECT', 'ALL PRIVILEGES', 'ALL_PRIVILEGES')``
    (case-insensitive) so metadata-only ``BROWSE`` grants never unlock data preview.
    """
    norm_groups = tuple(groups) if groups else ()
    if is_demo_mode():
        principals = set(norm_groups) | {"SELECT_ALL_USERS"}
        allowed: set[str] = set()
        for table_fn, grants_df in _DEMO_GRANTS.items():
            if grants_df is None or grants_df.empty:
                continue
            for row in grants_df.to_dict("records"):
                priv = str(row.get("privilege", "") or "").strip().upper()
                if row.get("principal") in principals and priv in _SELECT_PRIVILEGES:
                    allowed.add(str(table_fn))
        return allowed

    group_placeholders, params = _build_auth_filters(norm_groups)
    sql_query = (
        f"""
        SELECT DISTINCT p.table_full_name, p.privilege
        FROM {CATALOG_CACHE}.{SCHEMA_CACHE}.permissions_cache p
        WHERE UPPER(TRIM(COALESCE(p.privilege, ''))) IN ('SELECT', 'ALL PRIVILEGES', 'ALL_PRIVILEGES')
          AND (p.principal IN ({group_placeholders}) OR p.principal = 'SELECT_ALL_USERS')
        """
    )  # nosec B608
    df = run_query(sql_query, params)
    if df is None or df.empty or "table_full_name" not in df.columns:
        return set()
    if "privilege" in df.columns:
        priv_mask = df["privilege"].fillna("").astype(str).str.strip().str.upper().isin(_SELECT_PRIVILEGES)
        df = df[priv_mask]
    return set(df["table_full_name"].dropna().astype(str).unique())


def get_glossary_terms() -> pd.DataFrame:
    """Return business glossary terms from UC/DuckDB, or _DEMO_GLOSSARY in demo mode."""
    if is_demo_mode():
        if _DEMO_GLOSSARY is None or _DEMO_GLOSSARY.empty:
            return pd.DataFrame(columns=_GLOSSARY_COLUMNS)
        df = _DEMO_GLOSSARY.copy()
        for col in _GLOSSARY_COLUMNS:
            if col not in df.columns:
                df[col] = [[] for _ in range(len(df))] if col == "related_tables" else ""
        df["related_tables"] = df["related_tables"].apply(_normalize_related_tables)
        return df

    # Older generated demo snapshots used the glossary table name.
    table_names = ("glossary_terms", "glossary") if _duckdb_available() else ("glossary_terms",)
    df = None
    for table in table_names:
        sql_query = (
            f"SELECT term, definition, calculation, domain, steward, related_tables "
            f"FROM {CATALOG_CACHE}.{SCHEMA_CACHE}.{table} ORDER BY term"
        )  # nosec B608
        try:
            df = _base_run_query(sql_query, {})
            break
        except Exception as exc:
            if table == table_names[-1]:
                logging.warning("Could not load glossary terms (%s)", type(exc).__name__)
    if df is None or df.empty:
        return pd.DataFrame(columns=_GLOSSARY_COLUMNS)
    df = df.copy()
    for col in _GLOSSARY_COLUMNS:
        if col not in df.columns:
            df[col] = [[] for _ in range(len(df))] if col == "related_tables" else ""
    df["related_tables"] = df["related_tables"].apply(_normalize_related_tables)
    for col in ("term", "definition", "calculation", "domain", "steward"):
        df[col] = df[col].fillna("").astype(str)
    return df[_GLOSSARY_COLUMNS]


@st.cache_data(ttl="1h", show_spinner=False)
def get_authorized_tables(groups):
    """Return cached authorized metadata to pages that use the catalog cache."""
    return fetch_authorized_tables(groups, cache=True)


def fetch_authorized_tables(
    groups,
    *,
    cache: bool = False,
    search_options: bool = False,
    full_names: tuple[str, ...] | None = None,
    limit: int | None = None,
):
    """Retrieve metadata for tables the user is authorized to access.

    Implements row-level access control by joining the tables metadata with
    a permissions cache. A table is returned only if the user's Entra ID groups
    intersect with the table's allowed principals, or if the table is marked
    public with the sentinel value `SELECT_ALL_USERS`.

    Args:
        groups (list or tuple): A list or tuple of Entra ID group object IDs for the user.
        cache: Enable the Databricks query cache for existing catalog consumers.
        search_options: Limit the projection to table names and identifiers.
        full_names: Optionally restrict the query to the given canonical identifiers.
        limit: Optionally bound the number of rows returned.

    Returns:
        pd.DataFrame: A pandas DataFrame containing authorized table metadata.
    """
    if full_names == ():
        return pd.DataFrame(columns=["full_name", "table_name"])
    if is_demo_mode():
        if not search_options and full_names is None and limit is None:
            return _DEMO_TABLES
        tables = _demo_search_tables(groups)
        if full_names is not None:
            tables = tables[tables["full_name"].isin(full_names)]
        if search_options:
            tables = tables[["full_name", "table_name"]]
        return tables if limit is None else tables.head(limit)
    group_placeholders, params = _build_auth_filters(groups)
    catalog = f"{CATALOG_CACHE}.{SCHEMA_CACHE}"
    source = f"""FROM {catalog}.tables_metadata m
        JOIN {catalog}.permissions_cache p ON m.full_name = p.table_full_name"""
    permission_filter = f"WHERE (p.principal IN ({group_placeholders}) OR p.principal = 'SELECT_ALL_USERS')"
    if full_names is not None:
        names = ", ".join(f"%(full_name_{index})s" for index in range(len(full_names)))
        params.update({f"full_name_{index}": value for index, value in enumerate(full_names)})
        permission_filter += f" AND m.full_name IN ({names})"
    limit_clause = "" if limit is None else f"LIMIT {int(limit)}"
    if search_options:
        return run_query(
            f"SELECT DISTINCT m.full_name, m.table_name {source} {permission_filter} {limit_clause}",  # nosec B608
            params, cache=cache,
        )

    _table_overrides_tbl = _get_override_table_name("table_metadata")

    sql_query = (
        f"""
        SELECT DISTINCT
            m.full_name,
            m.catalog_name,
            m.schema_name,
            m.table_name,
            COALESCE(o.description, m.comment) as table_description,
            m.table_type,
            m.updated_at,
            COALESCE(dq.dq_score, '') AS dq_score,
            COALESCE(dq.last_run_status, '') AS dq_status
        {source}
        LEFT JOIN {_table_overrides_tbl} o
          ON m.full_name = o.table_full_name
        LEFT JOIN {CATALOG_CACHE}.{SCHEMA_CACHE}.data_quality_cache dq
          ON m.full_name = dq.table_full_name
        {permission_filter}
        {limit_clause}
    """
    )  # nosec B608
    df = run_query(sql_query, params, cache=cache)
    from src.db.write_behind import get_write_behind_runtime, write_behind_active

    if write_behind_active() and df is not None and not df.empty:
        rt = get_write_behind_runtime()
        if rt is not None:
            ovr_by_fn = {
                str(r.get("table_full_name")): r
                for r in rt.read_merged("table_metadata_overrides")
                if r.get("table_full_name")
            }
            if ovr_by_fn:
                df = df.copy()
                df["table_description"] = df.apply(
                    lambda row: (
                        ovr_by_fn[row["full_name"]].get("description")
                        if row["full_name"] in ovr_by_fn
                        and ovr_by_fn[row["full_name"]].get("description") is not None
                        else row["table_description"]
                    ),
                    axis=1,
                )
    return df


TABLE_SUGGESTION_LIMIT = 10
TABLE_SUGGESTION_MAX_LENGTH = 768


def suggest_authorized_tables(text: str, groups: tuple[str, ...]) -> list[dict[str, str]]:
    """Return a bounded, ranked list of visible canonical table identifiers."""
    needle = text.strip().lower()
    if not needle or len(needle) > TABLE_SUGGESTION_MAX_LENGTH:
        return []

    if is_demo_mode():
        tables = _demo_search_tables(groups)[["full_name", "table_name"]]
        names = tables["table_name"].str.lower()
        qualified = tables["full_name"].str.lower()
        matched = names.str.contains(needle, regex=False) | qualified.str.contains(needle, regex=False)
        ranked = tables.assign(
            rank=np.select(
                [names == needle, qualified == needle, names.str.startswith(needle), qualified.str.startswith(needle)],
                [0, 0, 1, 2],
                default=3,
            ),
            sort_name=qualified,
        )
        records = ranked[matched].sort_values(["rank", "sort_name", "full_name"]).head(TABLE_SUGGESTION_LIMIT)
        return records[["full_name", "table_name"]].to_dict("records")

    group_ph, params = _build_auth_filters(groups)
    params["needle"] = needle
    catalog = f"{CATALOG_CACHE}.{SCHEMA_CACHE}"
    sql = f"""
        SELECT m.full_name, m.table_name
        FROM {catalog}.tables_metadata m
        WHERE (POSITION(%(needle)s IN LOWER(m.table_name)) > 0
            OR POSITION(%(needle)s IN LOWER(m.full_name)) > 0)
          AND EXISTS (
            SELECT 1 FROM {catalog}.permissions_cache p
            WHERE p.table_full_name = m.full_name
              AND (p.principal IN ({group_ph}) OR p.principal = 'SELECT_ALL_USERS')
          )
        ORDER BY CASE
            WHEN LOWER(m.table_name) = %(needle)s OR LOWER(m.full_name) = %(needle)s THEN 0
            WHEN POSITION(%(needle)s IN LOWER(m.table_name)) = 1 THEN 1
            WHEN POSITION(%(needle)s IN LOWER(m.full_name)) = 1 THEN 2
            ELSE 3
        END, LOWER(m.full_name), m.full_name
        LIMIT {TABLE_SUGGESTION_LIMIT}
    """  # nosec B608
    result = run_query(sql, params, cache=False)
    return [] if result is None else result.to_dict("records")


def _visible_catalog_tables(groups: tuple[str, ...]) -> tuple[str, dict]:
    """Build the shared SQL scope for catalog browsing and health metrics."""
    group_ph, params = _build_auth_filters(groups)
    cache = f"{CATALOG_CACHE}.{SCHEMA_CACHE}"
    return f"""
        WITH visible_tables AS (
            SELECT m.full_name, m.catalog_name, m.schema_name, m.table_name, m.comment
            FROM {cache}.tables_metadata m
            WHERE EXISTS (
                SELECT 1 FROM {cache}.namespace_permissions_cache g
                WHERE g.catalog_name = m.catalog_name AND g.schema_name IS NULL
                  AND g.privilege IN ('USE CATALOG', 'ALL PRIVILEGES')
                  AND (g.principal IN ({group_ph}) OR g.principal = 'SELECT_ALL_USERS')
            )
            AND EXISTS (
                SELECT 1 FROM {cache}.namespace_permissions_cache g
                WHERE g.catalog_name = m.catalog_name
                  AND (g.schema_name = m.schema_name OR g.schema_name IS NULL)
                  AND g.privilege IN ('USE SCHEMA', 'ALL PRIVILEGES')
                  AND (g.principal IN ({group_ph}) OR g.principal = 'SELECT_ALL_USERS')
            )
            AND EXISTS (
                SELECT 1 FROM {cache}.permissions_cache p
                WHERE p.table_full_name = m.full_name
                  AND (p.principal IN ({group_ph}) OR p.principal = 'SELECT_ALL_USERS')
            )
        )
    """, params  # nosec B608


def _demo_visible_catalog_tables(groups: tuple[str, ...]) -> pd.DataFrame:
    principals = set(groups) | {"SELECT_ALL_USERS"}
    visible = [
        row.full_name for row in _DEMO_TABLES.itertuples(index=False)
        if principals.intersection(_DEMO_SCHEMA_GROUPS.get((row.catalog_name, row.schema_name), ()))
        and row.full_name in _DEMO_GRANTS
        and principals.intersection(_DEMO_GRANTS[row.full_name]["principal"])
    ]
    return _DEMO_TABLES[_DEMO_TABLES["full_name"].isin(visible)]


def get_catalog_browser_tables(groups: tuple[str, ...]) -> pd.DataFrame:
    """Load tables with catalog, schema, and table access for the Catalog browser."""
    if is_demo_mode():
        return _demo_visible_catalog_tables(groups)

    visible_tables, params = _visible_catalog_tables(groups)
    query = f"""
        {visible_tables}
        SELECT m.catalog_name, m.schema_name, m.table_name, dq.dq_score
        FROM visible_tables m
        LEFT JOIN {CATALOG_CACHE}.{SCHEMA_CACHE}.data_quality_cache dq
          ON m.full_name = dq.table_full_name
    """  # nosec B608
    return run_query(query, params, cache=False)


def _fixture_multi_hop_lineage(table_full_name: str, depth: int, groups: tuple[str, ...]):
    allowed = get_authorized_table_names(groups)
    frontier = {(table_full_name, None)}
    rows = []
    for hop in range(1, depth + 1):
        next_frontier = set()
        for source, path_direction in frontier:
            edges = _DEMO_LINEAGE.get(source)
            if edges is None:
                continue
            for edge in edges.to_dict("records"):
                target = edge["entity_full_name"]
                direction = edge["direction"].upper()
                if target in allowed and (path_direction is None or direction == path_direction):
                    rows.append({**edge, "table_full_name": source, "direction": direction, "depth": hop})
                    next_frontier.add((target, direction))
        frontier = next_frontier
    return pd.DataFrame(rows, columns=["table_full_name", "direction", "entity_full_name", "entity_type", "depth"])


@st.cache_data(ttl="1h", show_spinner=False)
def get_multi_hop_lineage(table_full_name: str, depth: int = 1, *, groups: tuple[str, ...] = ()):
    """Fetch visible lineage edges, following each path in its original direction."""
    if is_demo_mode():
        return _fixture_multi_hop_lineage(table_full_name, depth, groups)

    placeholders, params = _build_auth_filters(groups)
    visible = f"""
        EXISTS (
            SELECT 1 FROM {CATALOG_CACHE}.{SCHEMA_CACHE}.permissions_cache p
            WHERE p.table_full_name = l.entity_full_name
              AND (p.principal IN ({placeholders}) OR p.principal = 'SELECT_ALL_USERS')
        )
    """  # nosec B608
    sql_query = (
        f"""
        WITH RECURSIVE lineage_cte AS (
            SELECT
                l.table_full_name,
                UPPER(l.direction) AS direction,
                l.entity_full_name,
                l.entity_type,
                1 AS depth
            FROM {CATALOG_CACHE}.{SCHEMA_CACHE}.lineage_cache l
            WHERE l.table_full_name = %(fn)s AND %(depth)s > 0 AND {visible}

            UNION ALL

            SELECT
                l.table_full_name,
                UPPER(l.direction),
                l.entity_full_name,
                l.entity_type,
                cte.depth + 1
            FROM {CATALOG_CACHE}.{SCHEMA_CACHE}.lineage_cache l
            JOIN lineage_cte cte
              ON l.table_full_name = cte.entity_full_name
             AND UPPER(l.direction) = cte.direction
            WHERE cte.depth < %(depth)s AND {visible}
        )
        SELECT * FROM lineage_cte
    """
    )  # nosec B608

    return run_query(sql_query, {"fn": table_full_name, "depth": depth, **params})


# Hybrid fusion weights: keyword (BM25-style 0-5 score) vs semantic rank.
_HYBRID_KEYWORD_WEIGHT = 0.7
_HYBRID_SEMANTIC_WEIGHT = 0.3


def _drop_score_cols(df: pd.DataFrame) -> pd.DataFrame:
    """Remove internal scoring columns from search results before returning.

    Search queries generate intermediate `_score` (keyword relevance) and
    `_hybrid_score` (combined keyword + semantic relevance) columns for sorting.
    This helper cleans up the DataFrame to prevent leaking internal metrics
    to the UI and breaking structural assumptions in downstream rendering components.

    Args:
        df (pd.DataFrame): The search results DataFrame potentially containing score columns.

    Returns:
        pd.DataFrame: A cleaned DataFrame with score columns removed and index reset.
    """
    cols = [c for c in ("_score", "_hybrid_score") if c in df.columns]
    return df.drop(columns=cols).reset_index(drop=True) if cols else df


def find_datasets(query: str, groups: tuple) -> pd.DataFrame:
    """Rank authorized datasets using keyword matches and optional semantic search.

    Combines keyword search results from Unity Catalog metadata with semantic vector
    similarity search results. The keyword score is normalized and the semantic score
    decays linearly with rank to perform a weighted fusion, returning an optimal
    combined set of table matches sorted by relevance.

    Args:
        query (str): The search query string.
        groups (tuple): A tuple of Entra ID group object IDs the user belongs to for authorization.

    Returns:
        pd.DataFrame: A pandas DataFrame containing combined and sorted search results.
    """
    query = query.strip().lower()
    if not query:
        return pd.DataFrame()

    # 1. Keyword search (carries a 0-5 `_score` column)
    keyword_results = _search_keywords(query, groups)

    # 2. Semantic search — lazy import avoids circular dep
    semantic_fns = []
    if os.getenv("ENABLE_SEMANTIC_SEARCH") == "true":
        try:
            from src.semantic import semantic_search  # noqa: PLC0415
            semantic_fns = semantic_search(query)
        except Exception:
            pass

    if not semantic_fns:
        if keyword_results is None or keyword_results.empty:
            return keyword_results
        return _drop_score_cols(keyword_results)

    if keyword_results is None or keyword_results.empty:
        # Keyword search found nothing: return semantic hits in rank order.
        results = _fetch_metadata_for_fns(semantic_fns, groups)
        if results is None or results.empty:
            return results
        n = len(semantic_fns)
        # ⚡ Bolt: Replace .map() with pd.Categorical and np.where for faster, vectorised arbitrary list scoring
        cats = pd.Categorical(results["full_name"], categories=semantic_fns, ordered=True)
        results = results.copy()
        results["_hybrid_score"] = np.where(cats.codes != -1, -cats.codes, -n)
        return _drop_score_cols(
            results.sort_values("_hybrid_score", ascending=False, kind="stable")
        )

    # 3. Weighted fusion. Keyword `_score` is normalized to [0, 1]; the
    # semantic contribution decays linearly with rank in `semantic_fns`.
    combined = keyword_results.copy()
    # ⚡ Bolt: Replace .unique().tolist() with just .unique() for faster set construction
    known_fns = set(combined["full_name"].unique())
    missing_fns = [fn for fn in semantic_fns if fn not in known_fns]
    if missing_fns:
        extra = _fetch_metadata_for_fns(missing_fns, groups)
        if extra is not None and not extra.empty:
            extra = extra.copy()
            extra["_score"] = 0  # no keyword relevance
            combined = pd.concat([combined, extra], ignore_index=True)

    if "_score" in combined.columns:
        kw_score = (
            pd.to_numeric(combined["_score"], errors="coerce").fillna(0.0).to_numpy() / 5.0
        )
    else:
        kw_score = 0.0
    n = len(semantic_fns)
    # ⚡ Bolt: Replace .map() with pd.Categorical and np.where for faster, vectorised arbitrary list scoring
    safe_n = max(n, 1)
    cats = pd.Categorical(combined["full_name"], categories=semantic_fns, ordered=True)
    sem_score = np.where(cats.codes != -1, (n - cats.codes) / safe_n, 0.0)
    combined["_hybrid_score"] = (
        _HYBRID_KEYWORD_WEIGHT * kw_score + _HYBRID_SEMANTIC_WEIGHT * sem_score
    )
    return _drop_score_cols(
        combined.assign(_exact_table=combined.get("_score", 0) == 5)
        .sort_values(["_exact_table", "_hybrid_score", "full_name"], ascending=[False, False, True])
        .drop(columns="_exact_table")
    )


search_all_metadata = st.cache_data(ttl="1h", show_spinner=False)(find_datasets)


def _fetch_metadata_for_fns(full_names: list[str], groups: tuple) -> pd.DataFrame:
    """Fetch basic table metadata for a list of full names."""
    if not full_names:
        return pd.DataFrame()
    
    group_placeholders, params = _build_auth_filters(groups)
    params["fns"] = full_names

    sql = f"""
        SELECT DISTINCT
            m.full_name, m.table_name AS name, 'Table' AS match_type,
            m.comment AS description, m.catalog_name, m.schema_name, m.table_name,
            m.comment AS table_description,
            COALESCE(dq.dq_score, '') AS dq_score,
            1 AS _score
        FROM {CATALOG_CACHE}.{SCHEMA_CACHE}.tables_metadata m
        JOIN {CATALOG_CACHE}.{SCHEMA_CACHE}.permissions_cache p ON m.full_name = p.table_full_name
        LEFT JOIN {CATALOG_CACHE}.{SCHEMA_CACHE}.data_quality_cache dq ON m.full_name = dq.table_full_name
        WHERE m.full_name IN (SELECT unnest(%(fns)s))
          AND (p.principal IN ({group_placeholders}) OR p.principal = 'SELECT_ALL_USERS')
    """
    return run_query(sql, params, cache=False)


def _demo_search_tables(groups: tuple) -> pd.DataFrame:
    principals = set(groups) | {"SELECT_ALL_USERS"}
    allowed = {
        name for name, grants in _DEMO_GRANTS.items()
        if principals.intersection(grants["principal"])
    }
    return _DEMO_TABLES[_DEMO_TABLES["full_name"].isin(allowed)]


def _demo_keyword_matches(query: str, groups: tuple) -> pd.DataFrame:
    matches = []
    for table in _demo_search_tables(groups).to_dict("records"):
        name = table["table_name"]
        if any(query in str(table.get(key) or "").lower() for key in (
            "full_name", "table_description", "business_name_en", "business_name_fr",
            "business_definition_en", "business_definition_fr",
        )):
            matches.append({**table, "name": name, "match_type": "Table", "description": table["table_description"]})
        columns = _DEMO_COLUMNS.get(table["full_name"], pd.DataFrame())
        for column in columns.to_dict("records"):
            if query in column["column_name"].lower() or query in column["comment"].lower():
                matches.append({**table, "name": column["column_name"], "match_type": "Column", "description": column["comment"]})
    return pd.DataFrame(matches)


def _search_keywords(query: str, groups: tuple):
    """Search across tables, columns, and glossary terms using a UNION query.

    Permission-filtered: results are limited to tables the user's Entra
    groups have grants on (or tables marked ``SELECT_ALL_USERS``).

    Like get_authorized_tables, this enforces row-level access control.
    A table or its columns are returned only if the user's Entra ID groups
    intersect with the table's allowed principals, or if it is public.

    Match domains:
      1. Tables   — name, description.
      2. Columns  — name, comment, business_name override, definition override.
      3. Glossary — term and definition.

    Each result row is scored to drive ordering:
      - Exact match     → 5 (Tables) / 2 (Columns)
      - Prefix match    → 4 (Tables) / 1 (Columns)
      - Substring match → 3 (Tables) / 0 (Columns)
      - Glossary match  → 1

    Args:
        query (str): user-entered search string, matched via SQL ``LIKE '%q%'``.
        groups (tuple): tuple of Entra ID group Object IDs the user belongs to.

    Returns:
        pd.DataFrame: pandas DataFrame of combined results, sorted by score desc.
    """

    query_lower = query.lower()
    escaped_query = query_lower.replace("!", "!!").replace("%", "!%").replace("_", "!_")
    group_placeholders, params = _build_auth_filters(groups)
    params.update(exact=query_lower, prefix=f"{escaped_query}%", q=f"%{escaped_query}%")

    overrides = _get_override_table_name("business_name")
    table_overrides = _get_override_table_name("table_metadata")
    cache = f"{CATALOG_CACHE}.{SCHEMA_CACHE}"
    default_name = business_name_expr(locale="en")
    default_definition = business_definition_expr(locale="en")

    sql_query = f"""
        WITH visible AS (
            SELECT DISTINCT p.table_full_name
            FROM {cache}.permissions_cache p
            WHERE p.principal IN ({group_placeholders}) OR p.principal = 'SELECT_ALL_USERS'
        ),
        metadata AS (
            SELECT
                m.full_name, m.catalog_name, m.schema_name, m.table_name,
                COALESCE(o.description, m.comment) AS table_description,
                m.comment AS source_description,
                COALESCE(dq.dq_score, '') AS dq_score,
                m.business_name_en, m.business_name_fr,
                m.business_definition_en, m.business_definition_fr
            FROM {cache}.tables_metadata m
            JOIN visible p ON m.full_name = p.table_full_name
            LEFT JOIN {table_overrides} o ON m.full_name = o.table_full_name
            LEFT JOIN {cache}.data_quality_cache dq ON m.full_name = dq.table_full_name
        ),
        matching AS (
            SELECT m.*, {default_name} AS name,
                COALESCE({default_definition}, m.table_description) AS description,
                'Table' AS match_type,
                CASE
                    WHEN %(exact)s IN (LOWER(m.full_name), LOWER(m.table_name),
                        LOWER(m.business_name_en), LOWER(m.business_name_fr)) THEN 5
                    WHEN LOWER(m.table_name) LIKE %(prefix)s ESCAPE '!'
                        OR LOWER(m.business_name_en) LIKE %(prefix)s ESCAPE '!'
                        OR LOWER(m.business_name_fr) LIKE %(prefix)s ESCAPE '!' THEN 4
                    WHEN LOWER(m.table_name) LIKE %(q)s ESCAPE '!'
                        OR LOWER(m.full_name) LIKE %(q)s ESCAPE '!'
                        OR LOWER(m.business_name_en) LIKE %(q)s ESCAPE '!'
                        OR LOWER(m.business_name_fr) LIKE %(q)s ESCAPE '!' THEN 3
                    ELSE 2
                END AS _score
            FROM metadata m
            WHERE LOWER(m.full_name) LIKE %(q)s ESCAPE '!'
                OR LOWER(m.table_name) LIKE %(q)s ESCAPE '!'
                OR LOWER(m.table_description) LIKE %(q)s ESCAPE '!'
                OR LOWER(m.source_description) LIKE %(q)s ESCAPE '!'
                OR LOWER(m.business_name_en) LIKE %(q)s ESCAPE '!'
                OR LOWER(m.business_name_fr) LIKE %(q)s ESCAPE '!'
                OR LOWER(m.business_definition_en) LIKE %(q)s ESCAPE '!'
                OR LOWER(m.business_definition_fr) LIKE %(q)s ESCAPE '!'

            UNION ALL

            SELECT m.*, COALESCE(ob.business_name, c.column_name) AS name,
                COALESCE(ob.definition, c.comment) AS description, 'Column' AS match_type,
                CASE
                    WHEN %(exact)s IN (LOWER(c.column_name), LOWER(ob.business_name)) THEN 2
                    WHEN LOWER(c.column_name) LIKE %(prefix)s ESCAPE '!'
                        OR LOWER(ob.business_name) LIKE %(prefix)s ESCAPE '!' THEN 1
                    ELSE 0
                END AS _score
            FROM {cache}.columns_metadata c
            JOIN metadata m ON c.table_full_name = m.full_name
            LEFT JOIN {overrides} ob
                ON ob.table_full_name = c.table_full_name AND ob.column_name = c.column_name
                AND ob.status = 'published'
            WHERE LOWER(c.column_name) LIKE %(q)s ESCAPE '!'
                OR LOWER(c.comment) LIKE %(q)s ESCAPE '!'
                OR LOWER(ob.business_name) LIKE %(q)s ESCAPE '!'
                OR LOWER(ob.definition) LIKE %(q)s ESCAPE '!'
        ),
        ranked AS (
            SELECT matching.*, ROW_NUMBER() OVER (
                PARTITION BY full_name
                ORDER BY _score DESC, match_type DESC, name, description
            ) AS match_position
            FROM matching
        )
        SELECT * FROM ranked WHERE match_position = 1
    """  # nosec B608

    demo_mode = is_demo_mode()
    sql_results = _demo_keyword_matches(query_lower, groups) if demo_mode else run_query(sql_query, params, cache=False)

    if sql_results is not None and not sql_results.empty:
        sql_results = sql_results.drop(columns=["match_position", "source_description"], errors="ignore")
        if "match_type" not in sql_results.columns:
            sql_results = sql_results.assign(match_type="Table")
        if "name" not in sql_results.columns:
            sql_results = sql_results.assign(name=sql_results.get("table_name", ""))
        if "description" not in sql_results.columns:
            _desc_src = (
                sql_results["table_description"]
                if "table_description" in sql_results.columns
                else sql_results.get("comment", "")
            )
            sql_results = sql_results.assign(description=_desc_src)

    term_matches = []
    glossary_source = get_glossary_terms() if query else pd.DataFrame()
    if glossary_source is not None and not glossary_source.empty and query:
        query_lower = query.lower()
        mask = glossary_source["term"].fillna("").astype(str).str.lower().str.contains(
            query_lower, regex=False, na=False
        ) | glossary_source["definition"].fillna("").astype(str).str.lower().str.contains(
            query_lower, regex=False, na=False
        )
        glossary_rows = [
            (row, _normalize_related_tables(row.get("related_tables", [])))
            for row in glossary_source[mask].to_dict("records")
        ]
        related_names = tuple(dict.fromkeys(name for _, names in glossary_rows for name in names))
        allowed_fns: set[str] = set()
        if related_names:
            allowed = fetch_authorized_tables(groups, search_options=True, full_names=related_names)
            if allowed is not None and not allowed.empty:
                allowed_fns = set(allowed["full_name"])
        for row, related_tables in glossary_rows:
            target_table = next((name for name in related_tables if name in allowed_fns), "")
            if not target_table:
                continue
            parts = target_table.split(".")
            term_matches.append(
                {
                    "full_name": target_table,
                    "name": row.get("term", ""),
                    "match_type": "Glossary",
                    "description": row.get("definition", ""),
                    "table_description": "",
                    "catalog_name": parts[0] if len(parts) == 3 else "",
                    "schema_name": parts[1] if len(parts) == 3 else "",
                    "table_name": parts[2] if len(parts) == 3 else "",
                    "dq_score": "",
                    "_score": 1,
                }
            )

    if term_matches:
        glossary_results = pd.DataFrame(term_matches)
        combined = (
            pd.concat([sql_results, glossary_results], ignore_index=True)
            if sql_results is not None and not sql_results.empty
            else glossary_results
        )
    else:
        combined = sql_results

    if combined is None or combined.empty:
        return combined

    q_lower = query_lower

    # ⚡ Bolt: Replace .apply() with vectorized scoring for faster performance
    combined = combined.copy()

    # Safely convert to string and lower
    # ⚡ Bolt: Use .to_numpy() array casting before boolean evaluation to avoid Pandas index alignment overhead
    names = combined["name"].fillna("").astype(str).str.lower().to_numpy()
    mtypes = combined["match_type"].fillna("").astype(str).to_numpy()

    # Initialize scores with default Glossary value
    scores = np.where(mtypes == "Glossary", 1, 0)

    # ⚡ Bolt: Replace sequential boolean mask indexing with vectorized np.where for faster array assignments
    # Table masks
    table_mask = mtypes == "Table"
    if table_mask.any():
        table_names = names[table_mask]
        table_ids = combined.loc[table_mask, "full_name"].fillna("").astype(str).str.lower().to_numpy()
        scores[table_mask] = np.where(
            (table_names == q_lower) | (table_ids == q_lower), 5,
            np.where(
                np.char.startswith(table_names.astype(str), q_lower), 4,
                np.where(np.char.find(table_names.astype(str), q_lower) != -1, 3, 2)
            )
        )

    # Column masks
    col_mask = mtypes == "Column"
    if col_mask.any():
        col_names = names[col_mask]
        scores[col_mask] = np.where(
            col_names == q_lower, 2,
            np.where(np.char.startswith(col_names.astype(str), q_lower), 1, 0)
        )

    supplied_scores = combined.get("_score", pd.Series(index=combined.index, dtype=float))
    combined["_score"] = supplied_scores.fillna(pd.Series(scores, index=combined.index))
    return (
        combined.sort_values(
            ["_score", "full_name", "match_type", "name"],
            ascending=[False, True, False, True],
        )
        .drop_duplicates("full_name")
        .reset_index(drop=True)
    )





def export_schema_to_csv(cols: pd.DataFrame, col_overrides: dict) -> str:
    """Export table column metadata to a CSV string.

    Includes business name and definition overrides if present.

    Args:
        cols (pd.DataFrame): A DataFrame containing the columns_metadata.
        col_overrides (dict): A dictionary mapping column names to override dictionaries.

    Returns:
        str: A CSV-formatted string of the table metadata.
    """
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(
        [
            "Column Name",
            "Business Name",
            "Data Type",
            "System Description",
            "Business Definition",
        ]
    )

    if cols is not None and not cols.empty:
        cnames = cols["column_name"].tolist() if "column_name" in cols else [""] * len(cols)
        ctypes = cols["data_type"].tolist() if "data_type" in cols else [""] * len(cols)
        ccomments = cols["comment"].tolist() if "comment" in cols else [""] * len(cols)

        for cname_raw, ctype_raw, ccomment_raw in zip(cnames, ctypes, ccomments):
            cname = str(cname_raw)
            ctype = str(ctype_raw)
            ccomment = str(ccomment_raw or "")

            override = col_overrides.get(cname, {})
            biz_name = override.get("business_name", "")
            biz_def = override.get("definition", "")

            writer.writerow([
                sanitize_csv_cell(cname),
                sanitize_csv_cell(biz_name),
                sanitize_csv_cell(ctype),
                sanitize_csv_cell(ccomment),
                sanitize_csv_cell(biz_def),
            ])

    return output.getvalue()
