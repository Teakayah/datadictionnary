"""DB queries for the API/MCP layer.

These call _base_run_query directly, bypassing @st.cache_data.
Caching is handled by Redis at the endpoint/tool level instead.
"""

from __future__ import annotations

from typing import Optional

import pandas as pd

from src.config import CATALOG_CACHE, SCHEMA_CACHE
from src.db.duckdb_adapter import CatalogUnavailableError, _duckdb_available
from src.db.queries import _base_run_query


def _clean_optional_str(val: object) -> Optional[str]:
    """Normalize NaN/NaT/empty scalars to None and timestamps to str."""
    if val is None:
        return None
    try:
        if pd.isna(val):
            return None
    except (TypeError, ValueError):
        pass
    text = str(val)
    return text if text != "" else None


def _group_clause(groups: tuple[str, ...]) -> tuple[str, dict]:
    """Return (SQL IN clause, params dict) for a groups tuple.

    WHY IT EXISTS:
    Acts as a fundamental security/authorization filter by generating parameterized
    queries with pyformat placeholders (e.g., `%(group_0)s`). This allows secure,
    dynamic mapping of Entra ID groups without exposing the query to SQL injection.

    Args:
        groups: A tuple of Entra ID group object IDs for the user.

    Returns:
        A tuple containing the comma-separated pyformat placeholders string
        and a dictionary mapping placeholder names to group string values.
    """
    if not groups:
        return "'__no_match__'", {}
    placeholders = ", ".join(f"%(group_{i})s" for i in range(len(groups)))
    params = {f"group_{i}": g for i, g in enumerate(groups)}
    return placeholders, params


def _overrides_tables() -> tuple[str, str]:
    """Return (table_metadata_overrides, business_name_overrides) fully-qualified names."""
    if _duckdb_available():
        return "user_data.table_metadata_overrides", "user_data.business_name_overrides"
    return (
        f"{CATALOG_CACHE}.{SCHEMA_CACHE}.table_metadata_overrides",
        f"{CATALOG_CACHE}.{SCHEMA_CACHE}.business_name_overrides",
    )


def authorized_names(groups: tuple[str, ...], names: tuple[str, ...]) -> list[str]:
    """Return only existing, requested names visible to these principals."""
    if not names:
        return []
    ph, params = _group_clause(groups)
    placeholders = ", ".join(f"%(name_{i})s" for i in range(len(names)))
    params.update({f"name_{i}": name for i, name in enumerate(names)})
    rows = _base_run_query(f"""
        SELECT DISTINCT m.full_name
        FROM {CATALOG_CACHE}.{SCHEMA_CACHE}.tables_metadata m
        JOIN {CATALOG_CACHE}.{SCHEMA_CACHE}.permissions_cache p ON m.full_name = p.table_full_name
        WHERE m.full_name IN ({placeholders})
          AND (p.principal IN ({ph}) OR p.principal = 'SELECT_ALL_USERS')
    """, params, cache=False)  # nosec B608
    if rows is None:
        raise CatalogUnavailableError("Dictionary catalog unavailable")
    return rows["full_name"].tolist() if not rows.empty else []


def get_authorized_tables(groups: tuple[str, ...]) -> pd.DataFrame:
    """Fetch all tables the user is authorized to view.

    Implements row-level access control by joining the tables metadata with
    the permissions cache, filtering by the provided Entra ID groups.

    Args:
        groups (tuple[str, ...]): A tuple of Entra ID group object IDs for the user.

    Returns:
        pd.DataFrame: A pandas DataFrame containing authorized table metadata.
    """
    ph, params = _group_clause(groups)
    tbl_ovr, _ = _overrides_tables()
    sql = f"""
        SELECT DISTINCT
            m.full_name, m.catalog_name, m.schema_name, m.table_name,
            COALESCE(o.description, m.comment) AS table_description,
            COALESCE(o.steward_email, m.steward_email) AS steward_email,
            m.table_type, m.updated_at,
            COALESCE(dq.dq_score, '') AS dq_score,
            COALESCE(dq.last_run_status, '') AS dq_status
        FROM {CATALOG_CACHE}.{SCHEMA_CACHE}.tables_metadata m
        JOIN {CATALOG_CACHE}.{SCHEMA_CACHE}.permissions_cache p ON m.full_name = p.table_full_name
        LEFT JOIN {tbl_ovr} o ON m.full_name = o.table_full_name
        LEFT JOIN {CATALOG_CACHE}.{SCHEMA_CACHE}.data_quality_cache dq ON m.full_name = dq.table_full_name
        WHERE (p.principal IN ({ph}) OR p.principal = 'SELECT_ALL_USERS')
    """  # nosec B608
    df = _base_run_query(sql, params)
    from src.db.write_behind import get_write_behind_runtime, write_behind_active

    if write_behind_active() and df is not None and not df.empty:
        rt = get_write_behind_runtime()
        if rt is not None:
            ovr = {
                str(r.get("table_full_name")): r
                for r in rt.read_merged("table_metadata_overrides")
                if r.get("table_full_name")
            }
            if ovr:
                df = df.copy()
                for col_df, col_ovr in (("table_description", "description"), ("steward_email", "steward_email")):
                    df[col_df] = df.apply(
                        lambda row, cdf=col_df, cov=col_ovr: (
                            ovr[row["full_name"]].get(cov)
                            if row["full_name"] in ovr and ovr[row["full_name"]].get(cov) is not None
                            else row[cdf]
                        ),
                        axis=1,
                    )
    return df


def get_table_details(full_name: str, groups: tuple[str, ...]) -> pd.DataFrame | None:
    """Return column metadata for a table, or None if not found / not authorized."""
    ph, params = _group_clause(groups)
    params["fn"] = full_name

    # Permission check
    sql_check = f"""
        SELECT COUNT(*) AS n
        FROM {CATALOG_CACHE}.{SCHEMA_CACHE}.tables_metadata m
        JOIN {CATALOG_CACHE}.{SCHEMA_CACHE}.permissions_cache p ON m.full_name = p.table_full_name
        WHERE m.full_name = %(fn)s
          AND (p.principal IN ({ph}) OR p.principal = 'SELECT_ALL_USERS')
    """  # nosec B608
    check = _base_run_query(sql_check, params)
    if check.empty or int(check.iloc[0]["n"]) == 0:
        return None

    _, col_ovr = _overrides_tables()
    sql_cols = f"""
        SELECT c.column_name, c.data_type,
               COALESCE(ob.definition, c.comment) AS description
        FROM {CATALOG_CACHE}.{SCHEMA_CACHE}.columns_metadata c
        LEFT JOIN {col_ovr} ob
          ON ob.table_full_name = c.table_full_name
         AND ob.column_name = c.column_name
         AND ob.status = 'published'
        WHERE c.table_full_name = %(fn)s
        ORDER BY c.column_name
    """  # nosec B608
    df = _base_run_query(sql_cols, {"fn": full_name})
    from src.db.write_behind import get_write_behind_runtime, write_behind_active

    if write_behind_active() and df is not None and not df.empty:
        rt = get_write_behind_runtime()
        if rt is not None:
            col_ovr_map = {
                str(r.get("column_name")): r
                for r in rt.read_merged("business_name_overrides")
                if r.get("table_full_name") == full_name
                and r.get("status", "published") == "published"
            }
            if col_ovr_map:
                df = df.copy()
                df["description"] = df.apply(
                    lambda row: (
                        col_ovr_map[row["column_name"]].get("definition")
                        if row["column_name"] in col_ovr_map
                        and col_ovr_map[row["column_name"]].get("definition") is not None
                        else row["description"]
                    ),
                    axis=1,
                )
    return df


def get_table_metadata(full_name: str, groups: tuple[str, ...]) -> dict | None:
    """Return enriched table-level metadata for an authorized table, or None."""
    ph, params = _group_clause(groups)
    params["fn"] = full_name
    tbl_ovr, _ = _overrides_tables()
    sql = f"""
        SELECT DISTINCT
            m.full_name, m.schema_name,
            COALESCE(o.description, m.comment) AS description,
            COALESCE(o.steward_email, m.steward_email) AS steward_email,
            m.table_type, m.updated_at,
            COALESCE(dq.dq_score, '') AS dq_score,
            COALESCE(dq.last_run_status, '') AS dq_status
        FROM {CATALOG_CACHE}.{SCHEMA_CACHE}.tables_metadata m
        JOIN {CATALOG_CACHE}.{SCHEMA_CACHE}.permissions_cache p ON m.full_name = p.table_full_name
        LEFT JOIN {tbl_ovr} o ON m.full_name = o.table_full_name
        LEFT JOIN {CATALOG_CACHE}.{SCHEMA_CACHE}.data_quality_cache dq ON m.full_name = dq.table_full_name
        WHERE m.full_name = %(fn)s
          AND (p.principal IN ({ph}) OR p.principal = 'SELECT_ALL_USERS')
        LIMIT 1
    """  # nosec B608
    df = _base_run_query(sql, params)
    if df is None or df.empty:
        return None

    row = df.iloc[0]
    description = row.get("description")
    steward_email = row.get("steward_email")
    from src.db.write_behind import get_write_behind_runtime, write_behind_active

    if write_behind_active():
        rt = get_write_behind_runtime()
        if rt is not None:
            ovrs = rt.read_merged("table_metadata_overrides", pk_value=full_name)
            if ovrs:
                if ovrs[0].get("description") is not None:
                    description = ovrs[0]["description"]
                if ovrs[0].get("steward_email") is not None:
                    steward_email = ovrs[0]["steward_email"]
    schema_name = _clean_optional_str(row.get("schema_name"))
    domain = _clean_optional_str(row.get("domain")) or (schema_name.title() if schema_name else None)
    return {
        "description": _clean_optional_str(description),
        "steward_email": _clean_optional_str(steward_email),
        "domain": domain,
        "dq_score": _clean_optional_str(row.get("dq_score")),
        "dq_status": _clean_optional_str(row.get("dq_status")),
        "table_type": _clean_optional_str(row.get("table_type")),
        "updated_at": _clean_optional_str(row.get("updated_at")),
    }


def search_metadata(query: str, groups: tuple[str, ...]) -> pd.DataFrame:
    """Search across tables and columns for a given query string.

    Performs a full-text search against table names, column names, comments,
    and business overrides, returning matches that the user's groups permit viewing.

    Args:
        query (str): The search string to match against metadata.
        groups (tuple[str, ...]): A tuple of Entra ID group object IDs for the user.

    Returns:
        pd.DataFrame: A pandas DataFrame containing search results with match details.
    """
    ph, params = _group_clause(groups)
    params["q"] = f"%{query}%"
    tbl_ovr, col_ovr = _overrides_tables()
    sql = f"""
        SELECT DISTINCT
            m.full_name, m.table_name AS name, 'Table' AS match_type,
            COALESCE(o.description, m.comment) AS description,
            m.catalog_name, m.schema_name, m.table_name,
            COALESCE(dq.dq_score, '') AS dq_score
        FROM {CATALOG_CACHE}.{SCHEMA_CACHE}.tables_metadata m
        JOIN {CATALOG_CACHE}.{SCHEMA_CACHE}.permissions_cache p ON m.full_name = p.table_full_name
        LEFT JOIN {tbl_ovr} o ON m.full_name = o.table_full_name
        LEFT JOIN {CATALOG_CACHE}.{SCHEMA_CACHE}.data_quality_cache dq ON m.full_name = dq.table_full_name
        WHERE (
            LOWER(COALESCE(m.full_name, '')) LIKE LOWER(%(q)s)
            OR LOWER(COALESCE(m.table_name, '')) LIKE LOWER(%(q)s)
            OR LOWER(COALESCE(m.comment, '')) LIKE LOWER(%(q)s)
            OR LOWER(COALESCE(o.description, '')) LIKE LOWER(%(q)s)
        )
          AND (p.principal IN ({ph}) OR p.principal = 'SELECT_ALL_USERS')

        UNION ALL

        SELECT DISTINCT
            c.table_full_name AS full_name,
            COALESCE(ob.business_name, c.column_name) AS name,
            'Column' AS match_type,
            COALESCE(ob.definition, c.comment) AS description,
            t.catalog_name, t.schema_name, t.table_name,
            COALESCE(dq.dq_score, '') AS dq_score
        FROM {CATALOG_CACHE}.{SCHEMA_CACHE}.columns_metadata c
        JOIN {CATALOG_CACHE}.{SCHEMA_CACHE}.permissions_cache p ON c.table_full_name = p.table_full_name
        JOIN {CATALOG_CACHE}.{SCHEMA_CACHE}.tables_metadata t ON c.table_full_name = t.full_name
        LEFT JOIN {CATALOG_CACHE}.{SCHEMA_CACHE}.data_quality_cache dq ON c.table_full_name = dq.table_full_name
        LEFT JOIN {col_ovr} ob
          ON ob.table_full_name = c.table_full_name
         AND ob.column_name = c.column_name
         AND ob.status = 'published'
        WHERE (
            LOWER(COALESCE(c.column_name, '')) LIKE LOWER(%(q)s)
            OR LOWER(COALESCE(c.comment, '')) LIKE LOWER(%(q)s)
            OR LOWER(COALESCE(ob.business_name, '')) LIKE LOWER(%(q)s)
            OR LOWER(COALESCE(ob.definition, '')) LIKE LOWER(%(q)s)
        )
          AND (p.principal IN ({ph}) OR p.principal = 'SELECT_ALL_USERS')

        LIMIT 50
    """  # nosec B608
    df = _base_run_query(sql, params)
    from src.db.write_behind import get_write_behind_runtime, write_behind_active

    if write_behind_active() and df is not None and not df.empty:
        rt = get_write_behind_runtime()
        if rt is not None:
            tbl_ovr_map = {
                str(r.get("table_full_name")): r
                for r in rt.read_merged("table_metadata_overrides")
                if r.get("table_full_name")
            }
            if tbl_ovr_map:
                df = df.copy()
                mask = df["match_type"] == "Table"
                df.loc[mask, "description"] = df.loc[mask].apply(
                    lambda row: (
                        tbl_ovr_map[row["full_name"]].get("description")
                        if row["full_name"] in tbl_ovr_map
                        and tbl_ovr_map[row["full_name"]].get("description") is not None
                        else row["description"]
                    ),
                    axis=1,
                )
    return df


def get_lineage(
    table_full_name: str,
    depth: int = 1,
    groups: tuple[str, ...] | list[str] | None = None,
    *,
    user_groups: tuple[str, ...] | list[str] | None = None,
) -> pd.DataFrame:
    """Fetch multi-hop lineage edges up to a given depth.

    Uses a recursive CTE to traverse upstream and downstream lineage edges
    starting from the specified table. When ``groups`` (or ``user_groups``)
    is provided, both the root table and every traversed lineage hop are
    filtered against ``permissions_cache``.

    Args:
        table_full_name (str): The Unity Catalog full name of the table to trace.
        depth (int, optional): The maximum number of hops to traverse. Defaults to 1.
        groups (tuple[str, ...] | list[str] | None, optional): Entra ID group IDs for authorization filtering.
        user_groups (tuple[str, ...] | list[str] | None, optional): Alias for ``groups``.

    Returns:
        pd.DataFrame: A pandas DataFrame containing authorized lineage edges.
    """
    effective_groups = user_groups if user_groups is not None else groups
    if effective_groups is None:
        sql = f"""
            WITH RECURSIVE lineage_cte AS (
                SELECT table_full_name, direction, entity_full_name, entity_type, 1 AS depth
                FROM {CATALOG_CACHE}.{SCHEMA_CACHE}.lineage_cache
                WHERE table_full_name = %(fn)s

                UNION ALL

                SELECT lc.table_full_name, lc.direction, lc.entity_full_name, lc.entity_type,
                       cte.depth + 1
                FROM {CATALOG_CACHE}.{SCHEMA_CACHE}.lineage_cache lc
                JOIN lineage_cte cte
                  ON lc.table_full_name = cte.entity_full_name
                 AND lc.direction = cte.direction
                WHERE cte.depth < %(depth)s
            )
            SELECT * FROM lineage_cte
        """  # nosec B608
        return _base_run_query(sql, {"fn": table_full_name, "depth": depth})

    ph, params = _group_clause(tuple(effective_groups))
    params["fn"] = table_full_name
    params["depth"] = depth
    sql = f"""
        WITH RECURSIVE authorized_tables AS (
            SELECT DISTINCT p.table_full_name AS full_name
            FROM {CATALOG_CACHE}.{SCHEMA_CACHE}.permissions_cache p
            WHERE (p.principal IN ({ph}) OR p.principal = 'SELECT_ALL_USERS')
        ),
        lineage_cte AS (
            SELECT lc.table_full_name, lc.direction, lc.entity_full_name, lc.entity_type, 1 AS depth
            FROM {CATALOG_CACHE}.{SCHEMA_CACHE}.lineage_cache lc
            JOIN authorized_tables at_src ON lc.table_full_name = at_src.full_name
            JOIN authorized_tables at_dst ON lc.entity_full_name = at_dst.full_name
            WHERE lc.table_full_name = %(fn)s

            UNION ALL

            SELECT lc.table_full_name, lc.direction, lc.entity_full_name, lc.entity_type,
                   cte.depth + 1
            FROM {CATALOG_CACHE}.{SCHEMA_CACHE}.lineage_cache lc
            JOIN lineage_cte cte
              ON lc.table_full_name = cte.entity_full_name
             AND lc.direction = cte.direction
            JOIN authorized_tables at_dst ON lc.entity_full_name = at_dst.full_name
            WHERE cte.depth < %(depth)s
        )
        SELECT * FROM lineage_cte
    """  # nosec B608
    return _base_run_query(sql, params)
