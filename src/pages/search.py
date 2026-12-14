from __future__ import annotations
"""Search tab — result cards and table detail panel."""


import html as _html
import logging
import os
from urllib.parse import quote

import pandas as _pd
import streamlit as st
import streamlit.components.v1 as components  # noqa: F401 - kept for test patches

from src.config import CATALOG_CACHE, SCHEMA_CACHE, MAX_BUSINESS_NAME_LEN
from src.i18n import t, get_current_locale
from src.db.queries import (
    get_authorized_tables, search_all_metadata,
    get_multi_hop_lineage, run_query, export_schema_to_csv,
)
from src.analytics import SearchEvent, track_search
from src.audit import get_column_overrides, get_table_columns
from src.personalization import _pref_upsert, _pref_delete, is_power_user
from src.auth import is_admin
from src.comments import get_table_comments, save_comment
from src.audit import save_business_name, get_table_steward
from src.ui.cards._shared import _dq_grade, _compute_live_completeness
from src.ui.cards.detail import (
    render_data_sample,
    render_unified_table_editor,
)
from src.ui.lineage import (
    _build_lineage_graph,
    _trigger_lineage_navigation,
    render_lineage_graph,
)
from src.ui.cards._shared import _render_empty_state
from src.services.table_api_client import (
    fetch_authorized_published_apis,
    get_caller_table_api_token,
    render_table_api_section,
)



def _render_comment_form(
    full_name: str,
    steward: str,
    key_suffix: str,
    parent_comment_id: str = None,
) -> None:
    """Render a text-area + Send/Cancel for a new comment or reply."""
    _open_key = f"dd_comment_open_{key_suffix}"
    if not st.session_state.get(_open_key):
        _label = t("comment.reply") if parent_comment_id else t("comment.leave_a_comment")
        if st.button(_label, key=f"dd_comment_btn_{key_suffix}", help=t("help.btn_leave_comment"), type="primary"):
            st.session_state[_open_key] = True
            st.rerun()
    else:
        _placeholder = t("comment.placeholder_reply") if parent_comment_id else t("comment.placeholder_new")
        _inp = st.text_area(
            t("comment.your_comment") if not parent_comment_id else t("comment.your_reply"),
            placeholder=_placeholder,
            max_chars=1000,
            label_visibility="collapsed",
            help=t("comment.max_chars"),
            key=f"dd_comment_text_{key_suffix}",
        )
        _cs, _cc, _ = st.columns([2, 2, 4], gap="small")
        with _cs:
            if st.button(t("comment.send"), key=f"dd_comment_send_{key_suffix}", help=t("help.btn_send_comment"), use_container_width=True, type="primary"):
                with st.spinner(t("common.saving")):
                    if _inp.strip():
                        try:
                            save_comment(
                                "TABLE", full_name, _inp.strip(), steward,
                                parent_comment_id=parent_comment_id,
                            )
                            st.session_state.pop(_open_key, None)
                            st.toast(t("common.saved"))
                            st.rerun()
                        except Exception as exc:
                            logging.error("Failed to save comment for %s: %s", full_name, exc, exc_info=True)
                            st.error(t("common.error"))
                    else:
                        st.warning(t("comment.empty_error"))
        with _cc:
            if st.button(t("comment.cancel"), key=f"dd_comment_cancel_{key_suffix}", help=t("help.btn_cancel_comment"), use_container_width=True):
                st.session_state.pop(_open_key, None)
                st.rerun()
        if not steward and not parent_comment_id:
            st.markdown(
                f'<p class="dd-comment-no-steward">{t("comment.no_steward")}</p>',
                unsafe_allow_html=True,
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


def _resolve_live_completeness(row: _pd.Series, full_name: str) -> float:
    """Resolve live completeness score, caching it in session state."""
    live_key = f"_live_completeness_{full_name}"
    if live_key not in st.session_state:
        raw_score = row.get("dq_score")
        if _pd.isna(raw_score):
            fallback = 0.0
        else:
            score_str = str(raw_score).strip()
            fallback = float(score_str) if score_str and score_str != "nan" else 0.0
        try:
            st.session_state[live_key] = _compute_live_completeness(full_name) or fallback
        except Exception:
            st.session_state[live_key] = fallback
    return float(st.session_state[live_key])


def _toggle_bookmark(
    item_id: str,
    session_key: str,
    pref_kind: str,
    is_bookmarked: bool,
) -> None:
    """Toggle a table or column bookmark and persist the preference."""
    items = st.session_state.get(session_key, set())
    if is_bookmarked:
        items.discard(item_id)
        _pref_delete(item_id, pref_kind)
        st.toast(t("personalization.bookmark_removed"))
    else:
        items.add(item_id)
        _pref_upsert(item_id, pref_kind)
        st.toast(t("personalization.bookmark_added"))
    st.rerun()


def _render_detail_header(row: _pd.Series, full_name: str) -> None:
    """Render detail header, DQ badge, editor trigger, bookmark, and recent view tracking."""
    cat = str(row["catalog_name"])
    sch = str(row["schema_name"])
    tbl = str(row["table_name"])
    # Friendly name and definition come from the bilingual UC reference
    # table populated at sync time. Locale switches at runtime are picked
    # up by reading st.session_state on every render.
    locale = get_current_locale()
    bn_col = "business_name_fr" if locale == "fr" else "business_name_en"
    bd_col = "business_definition_fr" if locale == "fr" else "business_definition_en"
    friendly_val = row.get(bn_col) if hasattr(row, "get") else None
    friendly = str(friendly_val).strip() if friendly_val else ""
    bdef_val = row.get(bd_col) if hasattr(row, "get") else None
    bdef = str(bdef_val).strip() if bdef_val else ""
    raw_desc_val = row.get("table_description")
    raw_desc = "" if _pd.isna(raw_desc_val) else str(raw_desc_val or "")
    # Prefer the friendly definition when present; the technical comment
    # stays the fallback so the description rail is never blank.
    desc = _html.escape(bdef or raw_desc)

    host = _html.escape(os.getenv("DATABRICKS_HOST", "").strip())
    ext_text = _html.escape(str(t("table.open_in_databricks")))
    ext_link = (
        f'<a href="https://{host}/explore/data/{quote(cat)}/{quote(sch)}/{quote(tbl)}" '
        f'target="_blank" rel="noopener noreferrer" class="dd-link-external">{ext_text} ↗</a>'
        if host else ""
    )

    st.markdown(
        f'<div class="dd-detail-header" style="margin-top: 0;">'
        f'<span class="dd-eyebrow" style="margin-bottom:0">{t("detail.title")}</span>'
        f'</div>',
        unsafe_allow_html=True,
    )

    score = _resolve_live_completeness(row, full_name)
    grade, gcls = _dq_grade(score)
    raw_steward_val = row.get("steward_email")
    raw_steward = "" if _pd.isna(raw_steward_val) else str(raw_steward_val or "")
    # When a friendly name is present we promote it to the H1 in the
    # display font and demote the technical table name to a mono sub-line.
    h1 = _html.escape(friendly) if friendly else _html.escape(tbl)
    sub = (
        f'<div class="dd-tech-name-sub" style="margin-top:4px;margin-bottom:8px;">'
        f'{_html.escape(tbl)}</div>'
        if friendly else ""
    )
    st.markdown(
        f'<div class="dd-eyebrow" style="margin-bottom:4px">{_html.escape(cat)} · {_html.escape(sch)}</div>'
        f'<div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:0;">'
        f'<div class="dd-detail-table-name" style="margin-bottom:0">{h1}</div>'
        f'<div style="display:flex;align-items:center;gap:6px;flex-shrink:0;">'
        f'<span class="dd-dq-badge {gcls}" style="width:32px;height:32px;font-size:14px;" '
        f'title="{t("catalog.completeness_score", score=int(score))}">{grade}</span>'
        f'<span style="font-family:var(--font-mono);font-size:13px;color:var(--ink-60);">{score:.0f}%</span>'
        f'</div>'
        f'</div>'
        f'{sub}'
        f'<p class="dd-detail-desc">{desc}</p>{ext_link}',
        unsafe_allow_html=True,
    )

    if is_power_user():
        if st.button(
            t("detail.edit_table_unified_btn"),
            key=f"edit_tbl_{full_name}",
            help=t("detail.edit_table_unified_help"),
            type="secondary",
        ):
            render_unified_table_editor(
                full_name,
                current_desc=raw_desc,
                current_steward=raw_steward,
                current_name_en=str(row.get("business_name_en", "") or ""),
                current_name_fr=str(row.get("business_name_fr", "") or ""),
                current_def_en=str(row.get("business_definition_en", "") or ""),
                current_def_fr=str(row.get("business_definition_fr", "") or ""),
            )

    is_bk = full_name in st.session_state.get("bookmarks", set())
    c_code, c_bk = st.columns([11, 1], gap="small")
    with c_code:
        st.code(full_name, language=None)
    with c_bk:
        if st.button(
            "★" if is_bk else "☆",
            key=f"bk_{full_name}",
            help=t("personalization.remove_bookmark") if is_bk else t("personalization.add_bookmark"),
            use_container_width=True,
        ):
            _toggle_bookmark(full_name, "bookmarks", "bookmark", is_bk)

    rv = st.session_state.get("recent_views", [])
    if not rv or rv[0] != full_name:
        st.session_state.recent_views = [full_name] + [x for x in rv if x != full_name][:49]
        _pref_upsert(full_name, "recent")


def _render_column_edit_form(
    full_name: str,
    cname: str,
    edit_key: str,
    col_biz: str,
    col_def: str,
    override: dict,
) -> None:
    """Render the inline column business-name and definition editor."""
    st.markdown(f'<div class="dd-edit-banner">{t("editor.edit_mode_banner")}</div>', unsafe_allow_html=True)
    max_chars = None if os.getenv("TESTING_NO_MAX_CHARS") else MAX_BUSINESS_NAME_LEN
    inp_name = st.text_input(
        t("editor.business_name_label"),
        value=col_biz,
        placeholder=t("editor.placeholder_biz_name"),
        max_chars=max_chars,
        key=f"col_biz_name_{edit_key}",
    )
    inp_def = st.text_input(
        t("editor.definition_label"),
        value=col_def,
        placeholder=t("editor.placeholder_biz_def"),
        max_chars=max_chars,
        key=f"col_biz_def_{edit_key}",
    )
    sc, cc, _ = st.columns([2, 2, 4], gap="small")
    with sc:
        if st.button(t("editor.save"), key=f"col_biz_save_{edit_key}", help=t("help.btn_editor_save"), use_container_width=True, type="primary"):
            with st.spinner(t("common.saving")):
                try:
                    save_business_name(full_name, cname, inp_name.strip(), inp_def.strip())
                    st.session_state.pop("dd_col_edit_mode", None)
                    st.session_state.pop(f"_live_completeness_{full_name}", None)
                    st.toast(t("common.saved"))
                    st.rerun()
                except PermissionError:
                    st.error(t("editor.permission_error"))
                except ValueError as exc:
                    logging.error("Validation failed for %s.%s: %s", full_name, cname, exc, exc_info=True)
                    st.error(t("common.error"))
                except Exception as exc:
                    logging.error("Save failed for %s.%s: %s", full_name, cname, exc, exc_info=True)
                    st.error(t("common.error"))
    with cc:
        if st.button(t("editor.cancel"), key=f"col_biz_cancel_{edit_key}", help=t("help.btn_editor_cancel"), use_container_width=True):
            st.session_state.pop("dd_col_edit_mode", None)
            st.rerun()
    if override.get("edited_by"):
        from src.i18n import format_date
        st.markdown(
            f'<div class="dd-biz-audit">{_html.escape(t("editor.last_edited_by", user=override["edited_by"], date=format_date(override.get("edited_at"))))}</div>',
            unsafe_allow_html=True,
        )


def _render_detail_columns(row: _pd.Series, full_name: str) -> None:
    """Render preview/export buttons and the column definitions list."""
    col_overrides = get_column_overrides(full_name)
    cols = get_table_columns(full_name)
    n_cols = len(cols) if cols is not None and not cols.empty else 0

    c_preview, c_export = st.columns(2, gap="small")
    with c_preview:
        if st.button(t("detail.preview_data"), key=f"preview_{full_name}", help=t("help.btn_preview_data"), use_container_width=True):
            render_data_sample(full_name)
    with c_export:
        if n_cols > 0:
            st.download_button(
                label=t("detail.export_dictionary"),
                data=export_schema_to_csv(cols, col_overrides),
                file_name=f"{row['catalog_name']}_{row['schema_name']}_{row['table_name']}_schema.csv",
                mime="text/csv",
                key=f"export_{full_name}",
                use_container_width=True,
                help=t("detail.export_dictionary_help"),
            )

    st.markdown(
        f'<div class="dd-section-header">'
        f'<span class="dd-eyebrow" style="margin-bottom:0">{t("detail.section_columns")}</span>'
        f'<span class="dd-section-count">{n_cols}</span>'
        f'</div>',
        unsafe_allow_html=True,
    )

    if n_cols <= 0:
        st.markdown(
            f'<p style="font-size:13px;color:var(--ink-40);padding:12px 0">{_html.escape(t("detail.no_columns"))}</p>',
            unsafe_allow_html=True,
        )
        return

    if n_cols > 50:
        st.info(t("detail.showing_first_50_columns", count=n_cols))
        cols = cols.head(50)

    power = is_power_user()
    col_edit = st.session_state.get("dd_col_edit_mode", "")
    cnames = cols["column_name"].tolist() if "column_name" in cols else [""] * len(cols)
    ctypes = cols["data_type"].tolist() if "data_type" in cols else [""] * len(cols)
    ccomments = cols["comment"].tolist() if "comment" in cols else [""] * len(cols)

    for cname_raw, ctype_raw, ccomment_raw in zip(cnames, ctypes, ccomments):
        cname = str(cname_raw)
        ctype = str(ctype_raw)
        ccomment = str(ccomment_raw or "")
        edit_key = f"{full_name}__{cname}"
        override = col_overrides.get(cname, {})
        col_biz = override.get("business_name", "")
        col_def = override.get("definition", "")

        st.markdown('<hr class="dd-col-divider">', unsafe_allow_html=True)
        r_name, r_type, r_desc, r_btn, r_star = st.columns([3, 2, 4, 1, 1], gap="small")

        if col_biz:
            r_name.markdown(
                f'<span class="dd-col-biz-name">{_html.escape(col_biz)}</span>'
                f'<span class="dd-col-tech-sub">{_html.escape(cname)}</span>',
                unsafe_allow_html=True,
            )
        else:
            r_name.markdown(f'<span class="dd-col-name">{_html.escape(cname)}</span>', unsafe_allow_html=True)

        r_type.markdown(f'<span class="dd-col-type">{_html.escape(ctype)}</span>', unsafe_allow_html=True)

        if col_def:
            r_desc.markdown(
                f'<span class="dd-col-desc">{_html.escape(col_def)}</span>'
                f'<span class="dd-col-desc-faded">{_html.escape(ccomment)}</span>',
                unsafe_allow_html=True,
            )
        else:
            r_desc.markdown(f'<span class="dd-col-desc">{_html.escape(ccomment)}</span>', unsafe_allow_html=True)

        if power and col_edit != edit_key:
            if r_btn.button("✎", key=f"col_edit_{edit_key}", help=t("common.edit"), use_container_width=True):
                st.session_state["dd_col_edit_mode"] = edit_key
                st.rerun()

        col_bk_id = f"{full_name}::{cname}"
        is_col_bk = col_bk_id in st.session_state.get("col_bookmarks", set())
        if r_star.button(
            "★" if is_col_bk else "☆",
            key=f"colbk_{edit_key}",
            help=t("personalization.remove_bookmark") if is_col_bk else t("personalization.add_bookmark"),
            use_container_width=True,
        ):
            _toggle_bookmark(col_bk_id, "col_bookmarks", "col_bookmark", is_col_bk)

        if col_edit == edit_key:
            _render_column_edit_form(full_name, cname, edit_key, col_biz, col_def, override)


def _render_detail_comments(full_name: str) -> None:
    """Render the threaded comments section and comment/reply forms."""
    from src.i18n import format_date, format_number

    steward_email = get_table_steward(full_name)
    comments = get_table_comments(full_name)
    n_comments = sum(1 + len(c.get("replies", [])) for c in comments)
    st.markdown(
        f'<div class="dd-section-header">'
        f'<span class="dd-eyebrow" style="margin-bottom:0">{t("detail.section_comments")}</span>'
        f'<span class="dd-section-count">{format_number(n_comments)}</span>'
        f'</div>',
        unsafe_allow_html=True,
    )

    for c in comments:
        cid = str(c.get("comment_id", ""))
        st.markdown(
            f'<div class="dd-comment-row">'
            f'<span class="dd-comment-author">{_html.escape(str(c.get("author_name", "")))}</span>'
            f'<span class="dd-comment-date"> · {_html.escape(format_date(c.get("created_at")))}</span>'
            f'<div class="dd-comment-text">{_html.escape(str(c.get("comment_text", "")))}</div>'
            f'</div>',
            unsafe_allow_html=True,
        )
        for r in c.get("replies", []):
            _, reply_col = st.columns([1, 11])
            with reply_col:
                st.markdown(
                    f'<div class="dd-comment-row dd-comment-reply">'
                    f'<span class="dd-comment-author">{_html.escape(str(r.get("author_name", "")))}</span>'
                    f'<span class="dd-comment-date"> · {_html.escape(format_date(r.get("created_at")))}</span>'
                    f'<div class="dd-comment-text">{_html.escape(str(r.get("comment_text", "")))}</div>'
                    f'</div>',
                    unsafe_allow_html=True,
                )
        _, reply_form_col = st.columns([1, 11])
        with reply_form_col:
            _render_comment_form(full_name, steward_email, f"{full_name}_{cid}", cid)

    st.markdown('<div style="margin-top: 12px;"></div>', unsafe_allow_html=True)
    _render_comment_form(full_name, steward_email, full_name)


_SELECT_PRIVILEGES = frozenset({"SELECT", "ALL PRIVILEGES", "ALL_PRIVILEGES", "OWNER"})


def _load_detail_grants(full_name: str, query_groups: tuple):
    """Query cached Unity Catalog grants visible to ``query_groups`` for ``full_name``."""
    placeholders = ", ".join(f"%(grant_group_{i})s" for i in range(len(query_groups))) if query_groups else "''"
    grants_params: dict = {"table_full_name": full_name}
    for i, group in enumerate(query_groups):
        grants_params[f"grant_group_{i}"] = group
    grants_query = (
        f"SELECT DISTINCT principal, privilege FROM {CATALOG_CACHE}.{SCHEMA_CACHE}.permissions_cache "
        "WHERE table_full_name = %(table_full_name)s "
        f"AND (principal IN ({placeholders}) OR principal = 'SELECT_ALL_USERS') "
        "ORDER BY principal"
    )  # nosec B608
    return run_query(grants_query, grants_params)


def _user_has_select_grant(grants: Any) -> bool:
    """Return True when the caller holds SELECT-level privilege (not BROWSE-only) on the table."""
    if grants is None or getattr(grants, "empty", True) or "privilege" not in grants.columns:
        return False
    return any(str(priv or "").strip().upper() in _SELECT_PRIVILEGES for priv in grants["privilege"].tolist())


def _render_detail_grants(full_name: str, query_groups: tuple, *, grants: Any = None) -> None:
    """Render the grants/permissions panel in the detail side rail."""
    if grants is None:
        grants = _load_detail_grants(full_name, query_groups)
    n_grants = len(grants) if grants is not None and not grants.empty else 0
    st.markdown(
        f'<div class="dd-section-header" style="margin-top:0">'
        f'<span class="dd-eyebrow" style="margin-bottom:0">{t("detail.section_grants")}</span>'
        f'<span class="dd-section-count">{n_grants}</span>'
        f'</div>',
        unsafe_allow_html=True,
    )
    if n_grants <= 0:
        st.markdown(f'<p style="font-size:13px;color:var(--ink-40);padding:12px 0">{_html.escape(t("detail.no_grants"))}</p>', unsafe_allow_html=True)
        return

    if n_grants > 50:
        st.info(t("detail.showing_first_50_grants", count=n_grants))
        grants = grants.head(50)
    for g in grants.to_dict("records"):
        principal = str(g.get("principal", ""))
        privilege = str(g.get("privilege", ""))
        st.markdown('<div style="border-top: 1px solid var(--ink-10); margin: 8px 0 4px 0;"></div>', unsafe_allow_html=True)
        if principal == "SELECT_ALL_USERS":
            btn_label = t("detail.browse_public_tables", privilege=privilege)
            btn_key = f"grant_{full_name}_public_{privilege}"
        else:
            btn_label = t("detail.search_tables_accessible", principal=principal, privilege=privilege)
            btn_key = f"grant_{full_name}_{principal}_{privilege}"
        if st.button(btn_label, key=btn_key, use_container_width=True):
            st.session_state["group_filter"] = principal
            st.session_state.pop("catalog_search", None)
            st.session_state.pop("dd_nav_select", None)
            st.session_state.pop("_dd_sticky_nav", None)
            st.query_params.pop("table", None)
            st.rerun()


def _render_detail_downstream_impact(full_name: str, query_groups: tuple) -> None:
    """Render downstream impact summary in the detail side rail."""
    from src.i18n import format_number

    n_downstream: int | None = 0
    has_critical = False
    try:
        lineage = get_multi_hop_lineage(full_name, depth=2, groups=tuple(query_groups))
        if lineage is not None and {"direction", "entity_full_name"} <= set(lineage.columns):
            ds_rows = lineage[
                lineage["direction"].str.upper().eq("DOWNSTREAM")
                & lineage["entity_full_name"].ne(full_name)
            ]
            n_downstream = ds_rows["entity_full_name"].nunique()
            if "entity_type" in ds_rows.columns:
                has_critical = ds_rows["entity_type"].str.contains("certified|production", case=False, na=False).any()
    except Exception:
        logging.exception("Could not calculate downstream impact for %s", full_name)
        n_downstream = None

    downstream_badge = format_number(n_downstream) if n_downstream is not None else "—"
    st.markdown(
        f'<div class="dd-section-header">'
        f'<span class="dd-eyebrow" style="margin-bottom:0">{t("detail.section_downstream")}</span>'
        f'<span class="dd-section-count">{downstream_badge}</span>'
        f'</div>',
        unsafe_allow_html=True,
    )
    if n_downstream is None:
        st.caption(t("detail.downstream_unavailable"))
    elif n_downstream == 0:
        st.markdown(
            f'<p style="font-size:13px;color:var(--ink-40);padding:4px 0 12px">'
            f'{_html.escape(t("detail.downstream_none"))}</p>',
            unsafe_allow_html=True,
        )
    else:
        if has_critical:
            st.markdown(
                f'<p style="font-family:var(--font-sans);font-size:12px;color:var(--accent);'
                f'padding:4px 0 8px;">{t("detail.downstream_certified_warning")}</p>',
                unsafe_allow_html=True,
            )
        st.markdown(
            f'<p style="font-family:var(--font-mono);font-size:12px;color:var(--ink-60);'
            f'padding:0 0 12px;">{_html.escape(t("detail.downstream_scope"))}</p>',
            unsafe_allow_html=True,
        )


def _format_relationship_badge(raw_badge: str) -> str:
    """Translate known related-table relationship labels."""
    if raw_badge == "Same schema":
        return t("detail.same_schema")
    if raw_badge == "Shared column":
        return t("detail.shared_column")
    return _html.escape(raw_badge)


def _render_detail_lineage_and_related(row: _pd.Series, full_name: str, query_groups: tuple) -> None:
    """Render the lineage graph and related table cards."""
    from src.i18n import format_number

    graph_nodes, graph_links = _build_lineage_graph(
        full_name, str(row["table_name"]), query_groups, run_query, max_depth=2,
    )
    rel_placeholders = ", ".join(f"%(group_{i})s" for i in range(len(query_groups))) if query_groups else "''"
    rel_params = {"catalog_name": row["catalog_name"], "schema_name": row["schema_name"], "full_name": full_name}
    for i, group in enumerate(query_groups):
        rel_params[f"group_{i}"] = group
    related_query = (
        "SELECT t.full_name, t.table_name, t.catalog_name, t.schema_name, 'Same schema' AS relationship "
        f"FROM {CATALOG_CACHE}.{SCHEMA_CACHE}.tables_metadata t JOIN {CATALOG_CACHE}.{SCHEMA_CACHE}.permissions_cache p ON t.full_name = p.table_full_name "
        "WHERE t.catalog_name = %(catalog_name)s AND t.schema_name = %(schema_name)s "
        f"AND t.full_name != %(full_name)s AND (p.principal IN ({rel_placeholders}) OR p.principal = 'SELECT_ALL_USERS') "
        "UNION "
        "SELECT DISTINCT t.full_name, t.table_name, t.catalog_name, t.schema_name, 'Shared column' AS relationship "
        f"FROM {CATALOG_CACHE}.{SCHEMA_CACHE}.columns_metadata c1 JOIN {CATALOG_CACHE}.{SCHEMA_CACHE}.columns_metadata c2 ON c1.column_name = c2.column_name "
        f"JOIN {CATALOG_CACHE}.{SCHEMA_CACHE}.tables_metadata t ON c2.table_full_name = t.full_name "
        f"JOIN {CATALOG_CACHE}.{SCHEMA_CACHE}.permissions_cache p ON t.full_name = p.table_full_name "
        "WHERE c1.table_full_name = %(full_name)s AND c2.table_full_name != %(full_name)s "
        f"AND (p.principal IN ({rel_placeholders}) OR p.principal = 'SELECT_ALL_USERS') LIMIT 12"
    )  # nosec B608
    related = run_query(related_query, rel_params)
    n_related = len(related) if related is not None and not related.empty else 0

    if n_related > 0:
        existing_node_ids = {n["id"] for n in graph_nodes}
        existing_links = {
            tuple(sorted((lnk.get("source", lnk.get("from")), lnk.get("target", lnk.get("to")))))
            for lnk in graph_links
        }
        for rel in related.to_dict("records"):
            rel_full = str(rel.get("full_name", ""))
            rel_name = _html.escape(str(rel.get("table_name", "")))
            rel_badge = _format_relationship_badge(str(rel.get("relationship", "")))
            if rel_full not in existing_node_ids:
                existing_node_ids.add(rel_full)
                graph_nodes.append({"id": rel_full, "label": rel_name, "current": False, "relationship": rel_badge})
            link_pair = tuple(sorted((full_name, rel_full)))
            if link_pair not in existing_links:
                existing_links.add(link_pair)
                graph_links.append({"from": full_name, "to": rel_full})

    st.markdown(
        f'<div class="dd-section-header">'
        f'<span class="dd-eyebrow" style="margin-bottom:0">{t("detail.section_lineage")} & {t("detail.section_related")}</span>'
        f'<span class="dd-section-count">{t("detail.related_count", formatted_count=format_number(n_related))}</span>'
        f'</div>',
        unsafe_allow_html=True,
    )
    lin_nav_target = render_lineage_graph(
        graph_nodes,
        graph_links,
        height=350,
        key=f"lin_vis_{full_name}",
        full_name=full_name,
    )
    _trigger_lineage_navigation(lin_nav_target, full_name)
    st.markdown(
        f'<p style="font-family:var(--font-sans);font-size:12px;color:var(--ink-60);margin:4px 0 0;">'
        f'{_html.escape(t("detail.lineage_hint"))}</p>',
        unsafe_allow_html=True,
    )

    if n_related > 0:
        st.markdown('<div style="margin-top: 16px;"></div>', unsafe_allow_html=True)
        cols = st.columns(min(3, n_related), gap="small")
        for i, rel in enumerate(related.to_dict("records")):
            with cols[i % 3]:
                rel_full = str(rel.get("full_name", ""))
                rel_name = _html.escape(str(rel.get("table_name", "")))
                rel_sch = _html.escape(f"{rel.get('catalog_name', '')}.{rel.get('schema_name', '')}")
                rel_badge = _format_relationship_badge(str(rel.get("relationship", "")))
                st.markdown(
                    f'<div class="dd-related-card">'
                    f'<div class="dd-related-badge">{rel_badge}</div>'
                    f'<div class="dd-related-name">{rel_name}</div>'
                    f'<div class="dd-related-schema">{rel_sch}</div>'
                    f'</div>',
                    unsafe_allow_html=True,
                )
                if st.button(t("detail.open_related"), key=f"rel_{rel_full}_{i}", type="secondary", use_container_width=True):
                    st.session_state["dd_search_override"] = str(rel.get("table_name", ""))
                    st.session_state["dd_nav_select"] = rel_full
                    st.query_params["tab"] = "search"
                    st.query_params["table"] = rel_full
                    st.rerun()


def _render_detail_panel(row: _pd.Series, full_name: str, query_groups: tuple) -> None:
    """Render the two-column table detail panel (main + side)."""
    caller_token = get_caller_table_api_token()
    published_map = fetch_authorized_published_apis(
        bearer_token=caller_token,
        require_token=True,
        error_ttl_seconds=15.0,
    )
    grants = _load_detail_grants(full_name, query_groups)
    has_select = _user_has_select_grant(grants)
    col_main, col_side = st.columns([7, 5], gap="large")
    with col_main:
        _render_detail_header(row, full_name)
        _render_detail_columns(row, full_name)
        _render_detail_comments(full_name)
    with col_side:
        render_table_api_section(
            full_name,
            published_map=published_map,
            has_select=has_select,
            bearer_token=caller_token,
        )
        _render_detail_grants(full_name, query_groups, grants=grants)
        _render_detail_downstream_impact(full_name, query_groups)
        _render_detail_lineage_and_related(row, full_name, query_groups)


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
    results: _pd.DataFrame,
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
        if st.button(
            t("search.prev_page"),
            key=f"{key_prefix}_prev_page",
            disabled=(current_page <= 1),
            use_container_width=True,
        ):
            st.session_state[page_key] = current_page - 1
            st.rerun()
    with p_col_next:
        if st.button(
            t("search.next_page"),
            key=f"{key_prefix}_next_page",
            disabled=(current_page >= total_pages),
            use_container_width=True,
        ):
            st.session_state[page_key] = current_page + 1
            st.rerun()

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


def _render_search_hits(
    search_query: str,
    query_groups: tuple,
    all_tables: _pd.DataFrame | None,
    auth_full_names: set[str],
) -> None:
    """Execute metadata search, track analytics, and render cards or detail view."""
    try:
        with st.spinner(t("common.loading")):
            results = search_all_metadata(search_query, query_groups)

        try:
            res_count = len(results) if results is not None else 0
            track_search(SearchEvent(
                query=search_query,
                results_count=res_count,
                user_email=st.session_state.get("user_email", "unknown"),
            ))
        except Exception as ae:
            logging.warning("Failed to track search analytics: %s", ae)

        if results is None or results.empty:
            _render_empty_state("--", t("search.no_results", query=search_query))
            return

        nav_target = st.session_state.get("_dd_sticky_nav")
        selected_row, selected_fn = _resolve_selected_table_row(nav_target, results, all_tables)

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
                            if fn in auth_full_names:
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
                st.query_params.pop("table", None)
                st.rerun()
            _render_detail_panel(selected_row, selected_fn, query_groups)

    except Exception as e:
        logging.error("Error displaying search results: %s", e, exc_info=True)
        st.error(t("detail.load_error"))


def render_search_page(query_groups: tuple) -> None:
    """Render the search tab: hero, search box, result cards, and table detail panel."""
    active_group = st.session_state.get("group_filter")

    try:
        all_tables = get_authorized_tables(query_groups)
        auth_full_names = set(all_tables["full_name"].unique()) if all_tables is not None and not all_tables.empty else set()
    except Exception as e:
        logging.error("Error querying authorized tables: %s", e, exc_info=True)
        all_tables = None
        auth_full_names = set()

    _render_search_hero_and_help()

    linked_table = st.query_params.get("table")
    if linked_table and "dd_nav_select" not in st.session_state and "_dd_sticky_nav" not in st.session_state:
        _handle_direct_linked_table(linked_table, all_tables, auth_full_names, query_groups)
        return

    _sync_search_navigation_state(auth_full_names)

    if active_group:
        _render_active_group_banner(active_group)

    if all_tables is None:
        st.error(t("search.load_error"))
        table_options = []
    elif all_tables.empty:
        _render_empty_state("--", t("search.no_access"))
        table_options = []
    else:
        table_options = (
            sorted(all_tables["table_name"].unique())
            if "table_name" in all_tables.columns
            else []
        )

    active_query = st.session_state.get("catalog_search")
    if isinstance(active_query, str) and active_query and active_query not in table_options:
        table_options = [active_query, *table_options]

    search_query = st.selectbox(
        t("common.search"),
        options=table_options,
        index=None,
        placeholder=t("search.placeholder"),
        label_visibility="collapsed",
        key="catalog_search",
        help=t("search.start_typing"),
        accept_new_options=True,
    )

    prev_query = st.session_state.get("_dd_current_search_query")
    if prev_query is not None and prev_query != search_query:
        st.session_state.pop("dd_col_edit_mode", None)
        for k in [k for k in st.session_state if str(k).startswith("dd_comment_open_")]:
            del st.session_state[k]
        st.session_state.pop("_dd_sticky_nav", None)
        st.query_params.pop("table", None)
    st.session_state["_dd_current_search_query"] = search_query

    if active_group and not search_query and all_tables is not None and not all_tables.empty:
        _render_group_browse_results(active_group, all_tables, auth_full_names)

    if search_query:
        _render_search_hits(search_query, query_groups, all_tables, auth_full_names)
    else:
        st.markdown(
            f'<p style="font-family:var(--font-sans);font-size:15px;color:var(--ink-60);margin-top:8px">'
            f'{t("search.start_typing")}</p>',
            unsafe_allow_html=True,
        )
