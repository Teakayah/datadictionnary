"""Health dashboard — metadata coverage for accessible schemas and tables.

Renders the "/health" tab. Pure read-only views: documentation coverage,
column completeness, schema-level rollups, and a priority-actions list of
undocumented tables.

Implements SQL push-down for all metrics (ADR 002) to ensure scalability
while maintaining row-level access control.
"""

from __future__ import annotations
import html as _html

from dataclasses import dataclass
import logging
import pandas as pd
import streamlit as st
from src.ui.cards._shared import _render_empty_state

from src.config import CATALOG_CACHE, SCHEMA_CACHE, is_demo_mode
from src.db.queries import _build_auth_filters, run_query
from src.i18n import t, format_number
from src.personalization import is_power_user

@dataclass
class HealthMetrics:
    table_coverage: float
    n_desc: int
    n_tables: int
    col_coverage: float
    n_col_desc: int
    n_cols: int


def _visible_health_tables(groups: tuple) -> tuple[str, dict]:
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


def _demo_health_tables(groups: tuple) -> pd.DataFrame:
    from src.demo.data import _DEMO_GRANTS, _DEMO_SCHEMA_GROUPS, _DEMO_TABLES

    principals = set(groups) | {"SELECT_ALL_USERS"}
    visible = [
        row.full_name for row in _DEMO_TABLES.itertuples(index=False)
        if principals.intersection(_DEMO_SCHEMA_GROUPS.get((row.catalog_name, row.schema_name), ()))
        and row.full_name in _DEMO_GRANTS
        and principals.intersection(_DEMO_GRANTS[row.full_name]["principal"])
    ]
    return _DEMO_TABLES[_DEMO_TABLES["full_name"].isin(visible)]


def _get_table_health_stats(groups: tuple) -> pd.DataFrame:
    """Fetch table-level coverage stats grouped by schema with SQL push-down."""
    if is_demo_mode():
        tables = _demo_health_tables(groups)
        described = tables["table_description"].fillna("").str.strip().ne("")
        return tables.assign(described=described).groupby(
            ["catalog_name", "schema_name"], as_index=False,
        ).agg(total=("full_name", "count"), described=("described", "sum"))

    visible_tables, params = _visible_health_tables(groups)
    query = f"""
        {visible_tables}
        SELECT
            catalog_name,
            schema_name,
            COUNT(*) as total,
            COUNT(CASE WHEN TRIM(comment) != '' THEN 1 END) as described
        FROM visible_tables
        GROUP BY catalog_name, schema_name
        ORDER BY catalog_name, schema_name
    """
    return run_query(query, params, cache=False)


def _get_column_health_stats(groups: tuple) -> tuple[int, int]:
    """Fetch column coverage for the visible tables with SQL push-down."""
    if is_demo_mode():
        return 0, 0
    
    visible_tables, params = _visible_health_tables(groups)
    query = f"""
        {visible_tables}
        SELECT
            COUNT(*) as total,
            COUNT(CASE WHEN TRIM(c.comment) != '' THEN 1 END) as with_desc
        FROM {CATALOG_CACHE}.{SCHEMA_CACHE}.columns_metadata c
        JOIN visible_tables m ON c.table_full_name = m.full_name
    """
    stats = run_query(query, params, cache=False)
    if stats is None or stats.empty:
        return 0, 0
    return int(stats.iloc[0]['total']), int(stats.iloc[0]['with_desc'] or 0)


def _get_undocumented_priority(groups: tuple, limit: int = 5) -> pd.DataFrame:
    """Identify undocumented tables with SQL push-down."""
    if is_demo_mode():
        tables = _demo_health_tables(groups)
        return tables[tables["table_description"].fillna("").str.strip().eq("")].head(limit)

    visible_tables, params = _visible_health_tables(groups)
    params["limit"] = limit

    query = f"""
        {visible_tables}
        SELECT full_name, table_name, comment as table_description
        FROM visible_tables
        WHERE COALESCE(TRIM(comment), '') = ''
        ORDER BY full_name
        LIMIT %(limit)s
    """
    return run_query(query, params, cache=False)


def _render_health_hero_metrics(metrics: HealthMetrics):
    c1, c2, c3 = st.columns(3, gap="large")
    with c1:
        st.markdown(f'''
        <div style="background:var(--paper); border-top:3px solid var(--accent); padding:24px; border-radius:2px; box-shadow:0 2px 4px rgba(0,0,0,0.05);">
            <div style="font-family:var(--font-sans); font-size:12px; color:var(--ink-40); text-transform:uppercase; letter-spacing:0.1em; margin-bottom:8px;">{_html.escape(t("health.table_coverage"))}</div>
            <div style="font-family:var(--font-display); font-size:48px; color:var(--ink);">{format_number(int(round(metrics.table_coverage)))}%</div>
            <div style="font-family:var(--font-mono); font-size:12px; color:var(--ink-60); margin-top:8px;">{_html.escape(t("health.tables_described", n_desc=format_number(metrics.n_desc), n_tables=format_number(metrics.n_tables)))}</div>
        </div>
        ''', unsafe_allow_html=True)
    with c2:
        st.markdown(f'''
        <div style="background:var(--paper); border-top:3px solid var(--deepblue); padding:24px; border-radius:2px; box-shadow:0 2px 4px rgba(0,0,0,0.05);">
            <div style="font-family:var(--font-sans); font-size:12px; color:var(--ink-40); text-transform:uppercase; letter-spacing:0.1em; margin-bottom:8px;">{_html.escape(t("health.column_coverage"))}</div>
            <div style="font-family:var(--font-display); font-size:48px; color:var(--ink);">{format_number(int(round(metrics.col_coverage)))}%</div>
            <div style="font-family:var(--font-mono); font-size:12px; color:var(--ink-60); margin-top:8px;">{_html.escape(t("health.columns_defined", n_col_desc=format_number(metrics.n_col_desc), n_cols=format_number(metrics.n_cols)))}</div>
        </div>
        ''', unsafe_allow_html=True)
    with c3:
        st.markdown(f'''
        <div style="background:var(--paper); border-top:3px solid var(--ochre); padding:24px; border-radius:2px; box-shadow:0 2px 4px rgba(0,0,0,0.05);">
            <div style="font-family:var(--font-sans); font-size:12px; color:var(--ink-40); text-transform:uppercase; letter-spacing:0.1em; margin-bottom:8px;">{_html.escape(t("health.freshness_index"))}</div>
            <div style="font-family:var(--font-display); font-size:48px; color:var(--ink);">A</div>
            <div style="font-family:var(--font-mono); font-size:12px; color:var(--ink-60); margin-top:8px;">{_html.escape(t("health.last_sync", time="04:12 UTC"))}</div>
        </div>
        ''', unsafe_allow_html=True)


def _render_schema_coverage(schema_stats: pd.DataFrame):
    st.markdown(
        '<div class="dd-section-header"><span class="dd-eyebrow" '
        f'style="margin-bottom:0">{_html.escape(t("health.coverage_by_schema"))}</span></div>',
        unsafe_allow_html=True,
    )
    
    if schema_stats is None or schema_stats.empty:
        _render_empty_state("📋", t("common.empty"))
        return

    stats = schema_stats.copy()
    stats['coverage'] = (stats['described'] / stats['total'] * 100).round(0)

    st.dataframe(
        stats.sort_values(by='coverage', ascending=False),
        column_config={
            "catalog_name": t("health.catalog_col"),
            "schema_name": t("health.schema_col"),
            "total": t("health.tables_col"),
            "described": t("health.with_desc_col"),
            "coverage": st.column_config.ProgressColumn(
                t("health.coverage_col"), format="%d%%", min_value=0, max_value=100,
            )
        },
        use_container_width=True,
        hide_index=True,
    )


def _render_priority_actions(undocumented: pd.DataFrame):
    st.markdown(
        '<div class="dd-section-header"><span class="dd-eyebrow" '
        f'style="margin-bottom:0">{_html.escape(t("health.priority_actions"))}</span></div>',
        unsafe_allow_html=True,
    )

    if not undocumented.empty:
        st.warning(t("health.missing_descriptions"))
        # ⚡ Bolt: Apply hard cap of 50 to prevent O(N) main-thread blocking when rendering large DataFrames.
        # Reduces severe UI freezing when there are hundreds of undocumented tables.
        if len(undocumented) > 50:
            st.info(t("health.showing_first_50", count=len(undocumented)))
            undocumented = undocumented.head(50)
        # ⚡ Bolt: Replace slow itertuples() and getattr() with fast native dictionary iteration
        for row_dict in undocumented.to_dict("records"):
            if st.button(
                f"📄 {row_dict.get('table_name', '')}",
                key=f"health_fix_{row_dict.get('full_name', '')}",
                use_container_width=True,
                help=t("help.btn_priority_fix"),
            ):
                st.query_params["tab"] = "search"
                st.session_state["dd_search_override"] = row_dict.get('table_name', '')
                st.session_state["dd_nav_select"] = row_dict.get('full_name', '')
                st.rerun()
    else:
        st.success(t("health.all_documented"))


def render_health(groups: tuple):
    st.markdown(f'''
    <div class="dd-search-hero">
      <div class="dd-eyebrow">{_html.escape(t("health.title"))}</div>
      <h1>{_html.escape(t("health.hero_title"))}</h1>
      <p class="lead">{_html.escape(t("health.hero_subtitle"))}</p>
    </div>
    ''', unsafe_allow_html=True)

    with st.expander(t("help.health_expander")):
        _priority_note = t("help.health_priority_editor") if is_power_user() else t("help.health_priority_viewer")
        st.markdown(t("help.health_content", note=_priority_note))

    try:
        # 1. Fetch all metrics via SQL push-down
        schema_stats = _get_table_health_stats(groups)
        if schema_stats.empty:
            _render_empty_state("📈", t("health.no_data"))
            return
        n_cols, n_col_desc = _get_column_health_stats(groups)
        undocumented = _get_undocumented_priority(groups)

        # 2. Calculate hero metrics
        n_tables = schema_stats['total'].sum()
        n_desc = schema_stats['described'].sum()
        table_coverage = (n_desc / n_tables * 100) if n_tables > 0 else 0
        col_coverage = (n_col_desc / n_cols * 100) if n_cols > 0 else 0

        metrics = HealthMetrics(
            table_coverage=table_coverage,
            n_desc=int(n_desc),
            n_tables=int(n_tables),
            col_coverage=col_coverage,
            n_col_desc=int(n_col_desc),
            n_cols=int(n_cols),
        )

        _render_health_hero_metrics(metrics)

        st.markdown('<div style="margin-top:48px;"></div>', unsafe_allow_html=True)

        col_left, col_right = st.columns([6, 4], gap="large")

        with col_left:
            _render_schema_coverage(schema_stats)

        with col_right:
            _render_priority_actions(undocumented)

    except Exception as e:
        logging.error("Error in health dashboard: %s", e, exc_info=True)
        st.error(t("health.load_error"))
