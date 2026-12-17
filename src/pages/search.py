from __future__ import annotations
"""Search tab — result cards and table detail panel."""


# search_detail resolves these explicit re-exports on this module at render time.
import html as _html
import hashlib
import logging
import os as os
from collections.abc import Callable
from urllib.parse import quote as quote

import pandas as _pd
from platform_core.performance import Operation, measure
import streamlit as st
import streamlit.components.v1 as components  # noqa: F401 - kept for test patches

from src.config import CATALOG_CACHE as CATALOG_CACHE, SCHEMA_CACHE as SCHEMA_CACHE, MAX_BUSINESS_NAME_LEN as MAX_BUSINESS_NAME_LEN
from src.i18n import t, get_current_locale as get_current_locale
from src.db.queries import (
    fetch_authorized_tables as get_authorized_tables, find_datasets as search_all_metadata,
    get_multi_hop_lineage as get_multi_hop_lineage, run_query as run_query, export_schema_to_csv as export_schema_to_csv,
    suggest_authorized_tables,
)
from src.analytics import SearchEvent, track_search
from src.audit import get_column_overrides as get_column_overrides, get_table_columns as get_table_columns
from src.personalization import _pref_upsert as _pref_upsert, _pref_delete as _pref_delete, is_power_user
from src.auth import is_admin
from src.comments import get_table_comments as get_table_comments, save_comment as save_comment
from src.audit import save_business_name as save_business_name, get_table_steward as get_table_steward
from src.ui.cards._shared import _dq_grade, _compute_live_completeness as _compute_live_completeness
from src.ui.cards.detail import (
    render_data_sample as render_data_sample,
    render_unified_table_editor as render_unified_table_editor,
)
from src.ui.lineage import (
    _build_lineage_graph as _build_lineage_graph,
    _trigger_lineage_navigation as _trigger_lineage_navigation,
    render_lineage_graph as render_lineage_graph,
)
from src.ui.cards._shared import _render_empty_state
from src.ui.fragment_access import fragment_access_guard
from src.ui.search_autocomplete import autocomplete_request, render_autocomplete, render_suggestion_transport
from src.services.table_api_client import (
    fetch_authorized_published_apis as fetch_authorized_published_apis,
    get_caller_table_api_token as get_caller_table_api_token,
    render_table_api_section as render_table_api_section,
)



from src.pages.search_detail import (  # noqa: E402
    _format_relationship_badge as _format_relationship_badge,
    _format_relationship_badge_raw as _format_relationship_badge_raw,
    _load_detail_grants as _load_detail_grants,
    _navigate_to_table as _navigate_to_table,
    _render_column_edit_form as _render_column_edit_form,
    _render_comment_form as _render_comment_form,
    _render_detail_columns as _render_detail_columns,
    _render_detail_comments as _render_detail_comments,
    _render_detail_downstream_impact as _render_detail_downstream_impact,
    _render_detail_grants as _render_detail_grants,
    _render_detail_header as _render_detail_header,
    _render_detail_lineage_and_related as _render_detail_lineage_and_related,
    _render_detail_panel,
    _render_preview_button as _render_preview_button,
    _render_preview_button_fragment as _render_preview_button_fragment,
    _render_table_card_grid as _render_table_card_grid,
    _resolve_live_completeness as _resolve_live_completeness,
    _toggle_bookmark as _toggle_bookmark,
    _user_has_select_grant as _user_has_select_grant,
)


def _render_result_card(full_name: str, name: str, desc: str, match_type: str, dq_score: str) -> None:
    """Render a single search result card (without the action button)."""
    _grade, _gcls = _dq_grade(dq_score)
    st.markdown(f'''
    <div style="background:var(--paper); border:1px solid var(--ink-10); border-radius:4px; padding:14px 18px; height:100%;">
        <div style="display:flex; align-items:center; gap:8px; margin-bottom:6px;">
            <span class="dd-dq-badge {_gcls}" title="{t("catalog.completeness_grade", grade=_grade)}">{_grade}</span>
            <span style="font-family:var(--font-mono); font-size:11px; color:var(--ink-60); text-transform:uppercase; letter-spacing:0.08em;">{_html.escape(match_type)}</span>
        </div>
        <div style="font-family:var(--font-sans); font-size:15px; font-weight:600; color:var(--ink); margin-bottom:2px;">{_html.escape(name)}</div>
        <div style="font-family:var(--font-mono); font-size:11px; color:var(--ink-60); margin-bottom:6px;">{_html.escape(full_name)}</div>
        <p style="font-family:var(--font-sans); font-size:13px; color:var(--ink-60); line-height:1.5; margin:0;">{_html.escape(desc)}</p>
    </div>''', unsafe_allow_html=True)


def _match_row_by_full_name(df: _pd.DataFrame | None, target_fn: str) -> _pd.Series | None:
    """Return the first row in ``df`` whose full_name equals ``target_fn``."""
    if df is None or df.empty:
        return None
    if "full_name" in df.columns:
        mask = df["full_name"].fillna("").astype(str).to_numpy() == target_fn
        matched = df[mask]
        if not matched.empty:
            return matched.iloc[0]
    if {"catalog_name", "schema_name", "table_name"}.issubset(df.columns):
        computed = (
            df["catalog_name"].fillna("").astype(str)
            + "."
            + df["schema_name"].fillna("").astype(str)
            + "."
            + df["table_name"].fillna("").astype(str)
        ).to_numpy()
        matched = df[computed == target_fn]
        if not matched.empty:
            return matched.iloc[0]
    return None


def _resolve_selected_table_row(
    nav_target: str | None,
    results: _pd.DataFrame | None,
    all_tables: _pd.DataFrame | None,
) -> tuple[_pd.Series | None, str | None]:
    """Resolve ``nav_target`` to a metadata row and canonical ``full_name``.

    Matches exact ``full_name`` in ``Table`` search hits first, then falls back
    to the authorized tables catalog so clicking a Column or Glossary card
    opens the parent table even when the table itself wasn't a ``Table`` hit.
    Bare ``table_name`` matching is only used when no dotted full_name is
    available in minimal test fixtures.
    """
    if not nav_target:
        return None, None
    if results is None:
        results = _pd.DataFrame()
    table_results = (
        results[results["match_type"].to_numpy() == "Table"]
        if "match_type" in results.columns
        else results
    )
    row = _match_row_by_full_name(table_results, nav_target)
    if row is None:
        row = _match_row_by_full_name(all_tables, nav_target)
    if row is None and ("." not in nav_target or "full_name" not in table_results.columns):
        if "table_name" in table_results.columns:
            nav_name = nav_target.split(".")[-1]
            matched = table_results[table_results["table_name"].fillna("").astype(str).to_numpy() == nav_name]
            if not matched.empty:
                row = matched.iloc[0]
    if row is None:
        return None, None
    fn = str(row["full_name"]) if "full_name" in row and row["full_name"] else ""
    if not fn or fn == "nan" or fn == "None":
        fn = f"{row['catalog_name']}.{row['schema_name']}.{row['table_name']}"
    return row, fn


def _apply_facets_and_paginate(
    df: _pd.DataFrame,
    key_prefix: str,
    query_sig: str,
) -> tuple[_pd.DataFrame, int]:
    """Render Catalog, Schema, and DQ Grade facets plus configurable pagination."""
    if df is None or df.empty:
        return _pd.DataFrame(), 0

    filtered = df.copy()
    cat_series = (
        filtered["catalog_name"].fillna("").astype(str)
        if "catalog_name" in filtered.columns
        else _pd.Series([""] * len(filtered), index=filtered.index)
    )
    sch_series = (
        filtered["schema_name"].fillna("").astype(str)
        if "schema_name" in filtered.columns
        else _pd.Series([""] * len(filtered), index=filtered.index)
    )
    dq_series = (
        filtered["dq_score"]
        if "dq_score" in filtered.columns
        else _pd.Series([""] * len(filtered), index=filtered.index)
    )
    grade_series = _pd.Series(
        [_dq_grade(v)[0] for v in dq_series],
        index=filtered.index,
    )

    cat_opts = sorted({c for c in cat_series.tolist() if c})
    with st.container():
        f_col1, f_col2, f_col3 = st.columns(3, gap="small")
        with f_col1:
            sel_cats = st.multiselect(
                t("search.facet_catalog"),
                options=cat_opts,
                placeholder=t("search.facet_all"),
                key=f"{key_prefix}_facet_catalog",
            )
        if sel_cats:
            cat_mask = cat_series.isin(sel_cats)
            sch_opts = sorted({s for s in sch_series[cat_mask].tolist() if s})
        else:
            sch_opts = sorted({s for s in sch_series.tolist() if s})
        with f_col2:
            sel_schs = st.multiselect(
                t("search.facet_schema"),
                options=sch_opts,
                placeholder=t("search.facet_all"),
                key=f"{key_prefix}_facet_schema",
            )
        with f_col3:
            sel_grades = st.multiselect(
                t("search.facet_dq_grade"),
                options=["A", "B", "C", "D"],
                placeholder=t("search.facet_all"),
                key=f"{key_prefix}_facet_grade",
            )

    mask = _pd.Series(True, index=filtered.index)
    if sel_cats:
        mask = mask & cat_series.isin(sel_cats)
    if sel_schs:
        mask = mask & sch_series.isin(sel_schs)
    if sel_grades:
        mask = mask & grade_series.isin(sel_grades)
    filtered = filtered[mask]

    total_filtered = len(filtered)
    if total_filtered == 0:
        return filtered, 0

    page_key = f"{key_prefix}_page"
    sig_key = f"{key_prefix}_page_sig"
    size_key = f"{key_prefix}_page_size"

    p_col_info, p_col_size, p_col_prev, p_col_next = st.columns(
        [4, 2, 1.5, 1.5], gap="small", vertical_alignment="center"
    )
    with p_col_size:
        page_size = int(
            st.selectbox(
                t("search.page_size"),
                options=[25, 50, 100],
                index=0,
                key=size_key,
            )
        )

    current_sig = (query_sig, tuple(sel_cats), tuple(sel_schs), tuple(sel_grades), page_size)
    if st.session_state.get(sig_key) != current_sig:
        st.session_state[sig_key] = current_sig
        st.session_state[page_key] = 1

    total_pages = max(1, (total_filtered + page_size - 1) // page_size)
    current_page = max(1, min(int(st.session_state.get(page_key, 1)), total_pages))
    st.session_state[page_key] = current_page

    start_idx = (current_page - 1) * page_size
    end_idx = min(start_idx + page_size, total_filtered)

    with p_col_info:
        st.caption(
            t(
                "search.page_indicator",
                page=current_page,
                total_pages=total_pages,
                start=start_idx + 1,
                end=end_idx,
                total=total_filtered,
            )
        )
    with p_col_prev:
        st.button(
            t("search.prev_page"),
            key=f"{key_prefix}_prev_page",
            disabled=(current_page <= 1),
            use_container_width=True,
            on_click=st.session_state.update,
            args=({page_key: current_page - 1},),
        )
    with p_col_next:
        st.button(
            t("search.next_page"),
            key=f"{key_prefix}_next_page",
            disabled=(current_page >= total_pages),
            use_container_width=True,
            on_click=st.session_state.update,
            args=({page_key: current_page + 1},),
        )

    return filtered.iloc[start_idx:end_idx], total_filtered


def _render_search_hero_and_help() -> None:
    """Render the search hero banner and role-aware help expander."""
    st.markdown(f'''
    <div class="dd-search-hero">
      <div class="dd-eyebrow">{t('search.eyebrow')}</div>
      <h1>{t('search.hero_title')}</h1>
      <p class="lead">{t('search.hero_subtitle')}</p>
    </div>
    ''', unsafe_allow_html=True)

    with st.expander(t("help.search_expander")):
        help_text = t("help.search_content")
        if is_power_user():
            help_text += "\n\n" + t("help.search_extra_editor")
        if is_admin():
            help_text += "\n\n" + t("help.search_extra_admin")
        st.markdown(help_text)


def _handle_direct_linked_table(
    linked_table: str,
    all_tables: _pd.DataFrame | None,
    auth_full_names: set[str],
    query_groups: tuple,
) -> None:
    """Render a direct ``?table=`` deep-link view and back navigation."""
    if st.button(t("search.back_to_results_btn"), key="linked_table_back"):
        st.query_params.pop("table", None)
        st.session_state.pop("_dd_sticky_nav", None)
        st.session_state.pop("_dd_auto_open_dismissed", None)
        st.rerun()
    if all_tables is None:
        st.error(t("search.load_error"))
        return
    if linked_table not in auth_full_names:
        st.error(t("detail.unauthorized"))
        return
    selected, full_name = _resolve_selected_table_row(linked_table, _pd.DataFrame(), all_tables)
    if selected is not None and full_name is not None:
        st.query_params["tab"] = "search"
        st.query_params["table"] = full_name
        _render_detail_panel(selected, full_name, query_groups)


def _sync_search_navigation_state(auth_full_names: set[str]) -> None:
    """Sync search override and sticky navigation state across reruns."""
    if "dd_search_override" in st.session_state:
        over_q = st.session_state.pop("dd_search_override")
        st.session_state["catalog_search"] = over_q
        st.session_state["_dd_current_search_query"] = over_q
        st.session_state.pop("_dd_auto_open_dismissed", None)
    if "dd_nav_select" in st.session_state:
        nav_candidate = st.session_state.pop("dd_nav_select")
        if nav_candidate in auth_full_names:
            st.session_state["_dd_sticky_nav"] = nav_candidate
            st.query_params["tab"] = "search"
            st.query_params["table"] = nav_candidate
        else:
            st.session_state.pop("_dd_sticky_nav", None)
            st.query_params.pop("table", None)


def _render_active_group_banner(active_group: str) -> None:
    """Render active group filter banner with a clear button."""
    c1, c2 = st.columns([8, 2], gap="small", vertical_alignment="center")
    with c1:
        if active_group == "SELECT_ALL_USERS":
            st.info(t("search.public_tables_filter"))
        else:
            st.info(t("search.group_filter_active", group=active_group))
    with c2:
        if st.button(t("common.back_btn"), help=t("help.btn_common_back"), use_container_width=True, type="secondary"):
            st.session_state.pop("group_filter", None)
            st.query_params.pop("table", None)
            st.rerun()


def _render_group_browse_results(
    active_group: str,
    all_tables: _pd.DataFrame,
    auth_full_names: set[str],
) -> None:
    """Render browsable authorized tables when a group filter is active."""
    gr = all_tables.copy()
    if "match_type" not in gr.columns:
        gr["match_type"] = "Table"
    if "name" not in gr.columns:
        gr["name"] = gr["table_name"]
    if "description" not in gr.columns:
        desc_col = next((c for c in ("table_description", "comment") if c in gr.columns), None)
        gr["description"] = gr[desc_col] if desc_col else ""

    results_to_show, total_gr = _apply_facets_and_paginate(gr, "group_browse", f"group:{active_group}")
    st.markdown(
        f'<p style="font-family:var(--font-sans);font-size:13px;color:var(--ink-60);margin-bottom:12px">'
        f'{t("search.results_count", count=total_gr)}</p>',
        unsafe_allow_html=True,
    )
    if total_gr == 0:
        _render_empty_state("--", t("search.no_filtered_results"))
        return

    for i, row in enumerate(results_to_show.to_dict("records")):
        fn = str(row.get("full_name", ""))
        if not fn or fn == "nan" or fn == "None":
            continue
        gc, gb = st.columns([5, 1], gap="small", vertical_alignment="top")
        with gc:
            _render_result_card(fn, str(row.get("name") or row.get("table_name", "")), str(row.get("description") or ""), "Table", str(row.get("dq_score") or ""))
        with gb:
            if st.button(t("search.view_details_btn"), key=f"gview_{fn}_{i}", help=t("search.view_details_help"), use_container_width=True):
                if fn in auth_full_names:
                    st.session_state["dd_search_override"] = str(row.get("name") or row.get("table_name", ""))
                    st.session_state["dd_nav_select"] = fn
                    st.query_params["tab"] = "search"
                    st.query_params["table"] = fn
                    st.rerun()
                else:
                    st.error(t("detail.unauthorized"))
        st.markdown('<div style="margin-bottom:8px;"></div>', unsafe_allow_html=True)


def _single_authorized_result_fn(
    results: _pd.DataFrame,
) -> str | None:
    """Return the full name when search results refer to exactly one table."""
    if results is None or results.empty or "full_name" not in results.columns:
        return None
    unique_fns: list[str] = []
    seen: set[str] = set()
    for raw in results["full_name"]:
        if _pd.isna(raw):
            continue
        fn = str(raw).strip()
        if not fn or fn in ("nan", "None") or fn in seen:
            continue
        seen.add(fn)
        unique_fns.append(fn)
        if len(unique_fns) > 1:
            return None
    if len(unique_fns) == 1:
        return unique_fns[0]
    return None


def _render_search_hits(
    search_query: str,
    query_groups: tuple,
    all_tables: _pd.DataFrame | None,
    auth_full_names: set[str],
    *,
    results_only: bool = False,
) -> None:
    """Execute metadata search, track analytics, and render cards or detail view."""
    try:
        with st.spinner(t("common.loading")):
            with measure(Operation.DICTIONARY_SEARCH) as sample:
                results = search_all_metadata(search_query, query_groups)
                sample.failed = results is None
                sample.items = 0 if results is None else len(results)

        nav_target = st.session_state.get("_dd_sticky_nav")
        selected_row, selected_fn = _resolve_selected_table_row(nav_target, results, all_tables)
        if nav_target and selected_fn not in auth_full_names:
            selected_row, selected_fn = None, None
            st.session_state.pop("_dd_sticky_nav", None)
            st.query_params.pop("table", None)
        if selected_row is None and st.session_state.get("_dd_auto_open_dismissed") != search_query:
            auto_fn = _single_authorized_result_fn(results)
            if auto_fn is not None:
                table = _match_row_by_full_name(get_authorized_tables(query_groups, full_names=(auto_fn,)), auto_fn)
                if table is not None:
                    selected_row, selected_fn = _resolve_selected_table_row(
                        auto_fn, results, _pd.DataFrame([table])
                    )
                    st.session_state["_dd_sticky_nav"] = auto_fn
        if selected_row is not None and selected_fn is not None and results_only:
            # The full detail run records the search and renders the detail controls.
            st.rerun()
            return

        try:
            res_count = len(results) if results is not None else 0
            track_search(SearchEvent(
                query=search_query,
                results_count=res_count,
                user_email=st.session_state.get("user_email", "unknown"),
            ))
        except Exception as ae:
            logging.warning("Failed to track search analytics: %s", ae)

        if selected_row is None and (results is None or results.empty):
            _render_empty_state("--", t("search.no_results", query=search_query))
            return

        if selected_row is None:
            def _s(v):
                return "" if _pd.isna(v) else str(v)

            results_to_show, total_sr = _apply_facets_and_paginate(results, "search_res", f"search:{search_query}")
            st.markdown(
                f'<p style="font-family:var(--font-sans);font-size:13px;color:var(--ink-60);margin-bottom:12px">'
                f'{t("search.results_count", count=total_sr)}</p>',
                unsafe_allow_html=True,
            )
            if total_sr == 0:
                _render_empty_state("--", t("search.no_filtered_results"))
            else:
                for sr_i, sr in enumerate(results_to_show.to_dict("records")):
                    fn = _s(sr.get("full_name"))
                    if not fn or fn == "nan" or fn == "None":
                        continue
                    card_col, btn_col = st.columns([5, 1], gap="small", vertical_alignment="top")
                    with card_col:
                        _render_result_card(fn, _s(sr.get("name")), _s(sr.get("description")), _s(sr.get("match_type")), _s(sr.get("dq_score", "")))
                    with btn_col:
                        if st.button(t("search.view_details_btn"), key=f"view_{fn}_{sr_i}", help=t("search.view_details_help"), use_container_width=True):
                            visible = get_authorized_tables(
                                query_groups, full_names=(fn,), search_options=True
                            )
                            if _match_row_by_full_name(visible, fn) is not None:
                                st.session_state.pop("_dd_auto_open_dismissed", None)
                                st.session_state["_dd_sticky_nav"] = fn
                                st.query_params["tab"] = "search"
                                st.query_params["table"] = fn
                                st.rerun()
                            else:
                                st.error(t("detail.unauthorized"))
                    st.markdown('<div style="margin-bottom:8px;"></div>', unsafe_allow_html=True)

        if selected_row is not None and selected_fn is not None:
            st.query_params["tab"] = "search"
            st.query_params["table"] = selected_fn
            if st.button(t("search.back_to_results_btn"), key="search_back", help=t("search.back_to_results_help")):
                st.session_state.pop("_dd_sticky_nav", None)
                st.session_state["_dd_auto_open_dismissed"] = search_query
                st.query_params.pop("table", None)
                st.rerun()
            _render_detail_panel(selected_row, selected_fn, query_groups)

    except Exception as e:
        logging.error("Error displaying search results: %s", e, exc_info=True)
        st.error(t("detail.load_error"))


def render_search_page(
    query_groups: tuple, *, access_is_current: Callable[[], bool] | None = None,
) -> None:
    """Use a fragment for catalog search interactions while detail stays in the main app."""
    if (
        access_is_current is None or st.query_params.get("table")
        or st.session_state.get("dd_nav_select") or st.session_state.get("_dd_sticky_nav")
        or st.session_state.get("group_filter")
    ):
        _render_search_page(query_groups, access_is_current=access_is_current)
        return

    first_render = True

    @st.fragment
    def search_fragment() -> None:
        nonlocal first_render
        if not first_render and not access_is_current():
            st.rerun()
            return
        first_render = False
        _render_search_page(query_groups, results_only=True, access_is_current=access_is_current)

    search_fragment()


def _render_search_suggestions(
    key: str, query_groups: tuple, access_is_current: Callable[[], bool] | None,
) -> None:
    first_render = True

    @st.fragment
    def suggestion_fragment() -> None:
        nonlocal first_render
        if not first_render and access_is_current is not None and not access_is_current():
            st.rerun()
            return
        action, text, request_id = autocomplete_request(key) if not first_render else ("", "", None)
        first_render = False
        suggestions: list[dict[str, str]] = []
        if action == "suggest" and request_id is not None:
            try:
                with measure(Operation.SUGGEST) as sample:
                    suggestions = suggest_authorized_tables(text, query_groups)
                    sample.items = len(suggestions)
            except Exception:
                logging.exception("Error querying authorized table suggestions")
        with st.container(key="dd_search_suggestion_transport"):
            render_suggestion_transport(key, request_id, suggestions)

    suggestion_fragment()


def _render_search_page(
    query_groups: tuple, *, results_only: bool = False, access_is_current: Callable[[], bool] | None = None,
) -> None:
    """Render the search tab: hero, search box, result cards, and table detail panel."""
    active_group = st.session_state.get("group_filter")
    identity = st.session_state.get("user_oid") or st.session_state.get("user_email")
    scope = hashlib.sha256(repr((identity, sorted(query_groups))).encode()).hexdigest()[:16]
    mode = "results" if results_only else "detail"
    autocomplete_key = f"dd_catalog_autocomplete_{scope}"
    suggestions_key = f"dd_catalog_suggestions_{mode}_{scope}"
    action, text, request_id = autocomplete_request(autocomplete_key)
    if action == "submit":
        st.session_state["catalog_search"] = text
    search_query = st.session_state.get("catalog_search")
    linked_table = st.query_params.get("table")
    navigation = st.session_state.get("dd_nav_select") or st.session_state.get("_dd_sticky_nav")
    selected_option = text if action == "select" else ""
    target = selected_option or navigation or linked_table

    all_tables = None
    auth_full_names: set[str] = set()
    load_error = False
    try:
        if target:
            all_tables = get_authorized_tables(query_groups, full_names=(target,))
        elif active_group and not search_query:
            all_tables = get_authorized_tables(query_groups)
        elif not search_query:
            all_tables = get_authorized_tables(query_groups, search_options=True, limit=1)
        if all_tables is not None and not all_tables.empty:
            auth_full_names = set(all_tables["full_name"].dropna())
    except Exception as e:
        logging.error("Error querying authorized tables: %s", e, exc_info=True)
        load_error = True

    _render_search_hero_and_help()

    if linked_table and not navigation and not selected_option:
        _handle_direct_linked_table(linked_table, all_tables, auth_full_names, query_groups)
        return

    if selected_option and selected_option in auth_full_names:
        st.session_state["dd_search_override"] = selected_option
        st.session_state["dd_nav_select"] = selected_option
    _sync_search_navigation_state(auth_full_names)
    search_query = st.session_state.get("catalog_search")

    if active_group:
        _render_active_group_banner(active_group)

    if load_error:
        st.error(t("search.load_error"))
    elif selected_option and selected_option not in auth_full_names:
        st.error(t("detail.unauthorized"))
    elif not target and all_tables is not None and all_tables.empty:
        _render_empty_state("--", t("search.no_access"))

    render_autocomplete(autocomplete_key, search_query or "", suggestions_key, request_id)
    detail_name = st.session_state.get("_dd_sticky_nav")
    suggestion_guard = access_is_current
    if access_is_current is not None and detail_name in auth_full_names:
        suggestion_guard = fragment_access_guard("search", table=detail_name)
    _render_search_suggestions(suggestions_key, query_groups, suggestion_guard)

    prev_query = st.session_state.get("_dd_current_search_query")
    if prev_query is not None and prev_query != search_query:
        st.session_state.pop("dd_col_edit_mode", None)
        for k in [k for k in st.session_state if str(k).startswith("dd_comment_open_")]:
            del st.session_state[k]
        st.session_state.pop("_dd_sticky_nav", None)
        st.session_state.pop("_dd_auto_open_dismissed", None)
        st.query_params.pop("table", None)
    st.session_state["_dd_current_search_query"] = search_query

    if active_group and not search_query and all_tables is not None and not all_tables.empty:
        _render_group_browse_results(active_group, all_tables, auth_full_names)

    if search_query:
        _render_search_hits(search_query, query_groups, all_tables, auth_full_names, results_only=results_only)
    else:
        st.markdown(
            f'<p style="font-family:var(--font-sans);font-size:15px;color:var(--ink-60);margin-top:8px">'
            f'{t("search.start_typing")}</p>',
            unsafe_allow_html=True,
        )
