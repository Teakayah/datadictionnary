"""Detail panel components for the Search page (headers, columns, comments, grants, lineage)."""
from __future__ import annotations

import html as _html
import sys
from typing import Any

import pandas as _pd
import streamlit as st

_SELECT_PRIVILEGES = frozenset({"SELECT", "ALL PRIVILEGES", "ALL_PRIVILEGES", "OWNER"})


def _s():
    """Resolve ``src.pages.search`` dynamically so test patches on it intercept detail calls."""
    return sys.modules[__package__ + ".search"]


def _render_comment_form(
    full_name: str,
    steward: str,
    key_suffix: str,
    parent_comment_id: str = None,
) -> None:
    """Render a text-area + Send/Cancel for a new comment or reply."""
    s = _s()
    _open_key = f"dd_comment_open_{key_suffix}"
    if not s.st.session_state.get(_open_key):
        _label = s.t("comment.reply") if parent_comment_id else s.t("comment.leave_a_comment")
        if s.st.button(_label, key=f"dd_comment_btn_{key_suffix}", help=s.t("help.btn_leave_comment"), type="primary"):
            s.st.session_state[_open_key] = True
            s.st.rerun()
    else:
        _placeholder = s.t("comment.placeholder_reply") if parent_comment_id else s.t("comment.placeholder_new")
        _inp = s.st.text_area(
            s.t("comment.your_comment") if not parent_comment_id else s.t("comment.your_reply"),
            placeholder=_placeholder,
            max_chars=1000,
            label_visibility="collapsed",
            help=s.t("comment.max_chars"),
            key=f"dd_comment_text_{key_suffix}",
        )
        _cs, _cc, _ = s.st.columns([2, 2, 4], gap="small")
        with _cs:
            if s.st.button(s.t("comment.send"), key=f"dd_comment_send_{key_suffix}", help=s.t("help.btn_send_comment"), use_container_width=True, type="primary"):
                with s.st.spinner(s.t("common.saving")):
                    if _inp.strip():
                        try:
                            s.save_comment(
                                "TABLE", full_name, _inp.strip(), steward,
                                parent_comment_id=parent_comment_id,
                            )
                            s.st.session_state.pop(_open_key, None)
                            s.st.toast(s.t("common.saved"))
                            s.st.rerun()
                        except Exception as exc:
                            s.logging.error("Failed to save comment for %s: %s", full_name, exc, exc_info=True)
                            s.st.error(s.t("common.error"))
                    else:
                        s.st.warning(s.t("comment.empty_error"))
        with _cc:
            if s.st.button(s.t("comment.cancel"), key=f"dd_comment_cancel_{key_suffix}", help=s.t("help.btn_cancel_comment"), use_container_width=True):
                s.st.session_state.pop(_open_key, None)
                s.st.rerun()
        if not steward and not parent_comment_id:
            s.st.markdown(
                f'<p class="dd-comment-no-steward">{s.t("comment.no_steward")}</p>',
                unsafe_allow_html=True,
            )


def _resolve_live_completeness(
    row: _pd.Series,
    full_name: str,
    *,
    cols_df: _pd.DataFrame | None = None,
    col_overrides: dict | None = None,
) -> float:
    """Resolve live completeness score, caching it in session state."""
    s = _s()
    live_key = f"_live_completeness_{full_name}"
    if live_key not in s.st.session_state:
        raw_score = row.get("dq_score")
        if _pd.isna(raw_score):
            fallback = 0.0
        else:
            score_str = str(raw_score).strip()
            fallback = float(score_str) if score_str and score_str != "nan" else 0.0
        try:
            if cols_df is not None:
                computed = s._compute_live_completeness(full_name, cols_df=cols_df, col_overrides=col_overrides)
            else:
                computed = s._compute_live_completeness(full_name)
            s.st.session_state[live_key] = computed or fallback
        except Exception:
            s.st.session_state[live_key] = fallback
    return float(s.st.session_state[live_key])


def _toggle_bookmark(
    item_id: str,
    session_key: str,
    pref_kind: str,
    is_bookmarked: bool,
) -> None:
    """Toggle a table or column bookmark and persist the preference."""
    s = _s()
    items = s.st.session_state.get(session_key, set())
    if is_bookmarked:
        items.discard(item_id)
        s._pref_delete(item_id, pref_kind)
        s.st.toast(s.t("personalization.bookmark_removed"))
    else:
        items.add(item_id)
        s._pref_upsert(item_id, pref_kind)
        s.st.toast(s.t("personalization.bookmark_added"))
    s.st.rerun()


def _render_detail_header(
    row: _pd.Series,
    full_name: str,
    *,
    steward_email: str | None = None,
    cols_df: _pd.DataFrame | None = None,
    col_overrides: dict | None = None,
) -> None:
    """Render detail header, DQ badge, editor trigger, bookmark, and recent view tracking."""
    s = _s()
    cat = str(row["catalog_name"])
    sch = str(row["schema_name"])
    tbl = str(row["table_name"])
    locale = s.get_current_locale()
    bn_col = "business_name_fr" if locale == "fr" else "business_name_en"
    bd_col = "business_definition_fr" if locale == "fr" else "business_definition_en"
    friendly_val = row.get(bn_col) if hasattr(row, "get") else None
    friendly = str(friendly_val).strip() if friendly_val else ""
    bdef_val = row.get(bd_col) if hasattr(row, "get") else None
    bdef = str(bdef_val).strip() if bdef_val else ""
    raw_desc_val = row.get("table_description")
    raw_desc = "" if _pd.isna(raw_desc_val) else str(raw_desc_val or "")
    desc = _html.escape(bdef or raw_desc)

    host = _html.escape(s.os.getenv("DATABRICKS_HOST", "").strip())
    ext_text = _html.escape(str(s.t("table.open_in_databricks")))
    ext_link = (
        f'<a href="https://{host}/explore/data/{s.quote(cat)}/{s.quote(sch)}/{s.quote(tbl)}" '
        f'target="_blank" rel="noopener noreferrer" class="dd-link-external">{ext_text} ↗</a>'
        if host else ""
    )

    s.st.markdown(
        f'<div class="dd-detail-header" style="margin-top: 0;">'
        f'<span class="dd-eyebrow" style="margin-bottom:0">{s.t("detail.title")}</span>'
        f'</div>',
        unsafe_allow_html=True,
    )

    score = s._resolve_live_completeness(row, full_name, cols_df=cols_df, col_overrides=col_overrides)
    grade, gcls = s._dq_grade(score)
    raw_steward_val = row.get("steward_email")
    raw_steward = "" if _pd.isna(raw_steward_val) else str(raw_steward_val or "")
    if steward_email and not raw_steward:
        raw_steward = str(steward_email)
    h1 = _html.escape(friendly) if friendly else _html.escape(tbl)
    sub = (
        f'<div class="dd-tech-name-sub" style="margin-top:4px;margin-bottom:8px;">'
        f'{_html.escape(tbl)}</div>'
        if friendly else ""
    )
    s.st.markdown(
        f'<div class="dd-eyebrow" style="margin-bottom:4px">{_html.escape(cat)} · {_html.escape(sch)}</div>'
        f'<div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:0;">'
        f'<div class="dd-detail-table-name" style="margin-bottom:0">{h1}</div>'
        f'<div style="display:flex;align-items:center;gap:6px;flex-shrink:0;">'
        f'<span class="dd-dq-badge {gcls}" style="width:32px;height:32px;font-size:14px;" '
        f'title="{s.t("catalog.completeness_score", score=int(score))}">{grade}</span>'
        f'<span style="font-family:var(--font-mono);font-size:13px;color:var(--ink-60);">{score:.0f}%</span>'
        f'</div>'
        f'</div>'
        f'{sub}'
        f'<p class="dd-detail-desc">{desc}</p>{ext_link}',
        unsafe_allow_html=True,
    )

    if s.is_power_user():
        if s.st.button(
            s.t("detail.edit_table_unified_btn"),
            key=f"edit_tbl_{full_name}",
            help=s.t("detail.edit_table_unified_help"),
            type="secondary",
        ):
            s.render_unified_table_editor(
                full_name,
                current_desc=raw_desc,
                current_steward=raw_steward,
                current_name_en=str(row.get("business_name_en", "") or ""),
                current_name_fr=str(row.get("business_name_fr", "") or ""),
                current_def_en=str(row.get("business_definition_en", "") or ""),
                current_def_fr=str(row.get("business_definition_fr", "") or ""),
            )

    is_bk = full_name in s.st.session_state.get("bookmarks", set())
    c_code, c_bk = s.st.columns([11, 1], gap="small")
    with c_code:
        s.st.code(full_name, language=None)
    with c_bk:
        if s.st.button(
            "★" if is_bk else "☆",
            key=f"bk_{full_name}",
            help=s.t("personalization.remove_bookmark") if is_bk else s.t("personalization.add_bookmark"),
            use_container_width=True,
        ):
            s._toggle_bookmark(full_name, "bookmarks", "bookmark", is_bk)

    rv = s.st.session_state.get("recent_views", [])
    if not rv or rv[0] != full_name:
        s.st.session_state.recent_views = [full_name] + [x for x in rv if x != full_name][:49]
        s._pref_upsert(full_name, "recent")


def _render_column_edit_form(
    full_name: str,
    cname: str,
    edit_key: str,
    col_biz: str,
    col_def: str,
    override: dict,
) -> None:
    """Render the inline column business-name and definition editor."""
    s = _s()
    s.st.markdown(f'<div class="dd-edit-banner">{s.t("editor.edit_mode_banner")}</div>', unsafe_allow_html=True)
    max_chars = None if s.os.getenv("TESTING_NO_MAX_CHARS") else s.MAX_BUSINESS_NAME_LEN
    inp_name = s.st.text_input(
        s.t("editor.business_name_label"),
        value=col_biz,
        placeholder=s.t("editor.placeholder_biz_name"),
        max_chars=max_chars,
        key=f"col_biz_name_{edit_key}",
    )
    inp_def = s.st.text_input(
        s.t("editor.definition_label"),
        value=col_def,
        placeholder=s.t("editor.placeholder_biz_def"),
        max_chars=max_chars,
        key=f"col_biz_def_{edit_key}",
    )
    sc, cc, _ = s.st.columns([2, 2, 4], gap="small")
    with sc:
        if s.st.button(s.t("editor.save"), key=f"col_biz_save_{edit_key}", help=s.t("help.btn_editor_save"), use_container_width=True, type="primary"):
            with s.st.spinner(s.t("common.saving")):
                try:
                    s.save_business_name(full_name, cname, inp_name.strip(), inp_def.strip())
                    s.st.session_state.pop("dd_col_edit_mode", None)
                    s.st.session_state.pop(f"_live_completeness_{full_name}", None)
                    s.st.toast(s.t("common.saved"))
                    s.st.rerun()
                except PermissionError:
                    s.st.error(s.t("editor.permission_error"))
                except ValueError as exc:
                    s.logging.error("Validation failed for %s.%s: %s", full_name, cname, exc, exc_info=True)
                    s.st.error(s.t("common.error"))
                except Exception as exc:
                    s.logging.error("Save failed for %s.%s: %s", full_name, cname, exc, exc_info=True)
                    s.st.error(s.t("common.error"))
    with cc:
        if s.st.button(s.t("editor.cancel"), key=f"col_biz_cancel_{edit_key}", help=s.t("help.btn_editor_cancel"), use_container_width=True):
            s.st.session_state.pop("dd_col_edit_mode", None)
            s.st.rerun()
    if override.get("edited_by"):
        from src.i18n import format_date
        s.st.markdown(
            f'<div class="dd-biz-audit">{_html.escape(s.t("editor.last_edited_by", user=override["edited_by"], date=format_date(override.get("edited_at"))))}</div>',
            unsafe_allow_html=True,
        )


def _render_preview_button(full_name: str) -> None:
    """Render the Preview data button and open the sample dialog."""
    s = _s()
    if s.st.button(
        s.t("detail.preview_data"),
        key=f"preview_{full_name}",
        help=s.t("help.btn_preview_data"),
        use_container_width=True,
    ):
        s.render_data_sample(full_name)


_render_preview_button_fragment = (
    st.fragment(_render_preview_button) if hasattr(st, "fragment") else _render_preview_button
)


def _render_detail_columns(
    row: _pd.Series,
    full_name: str,
    *,
    cols: _pd.DataFrame | None = None,
    col_overrides: dict | None = None,
) -> None:
    """Render preview/export buttons and the column definitions list."""
    s = _s()
    if col_overrides is None:
        col_overrides = s.get_column_overrides(full_name)
    if cols is None:
        cols = s.get_table_columns(full_name)
    n_cols = len(cols) if cols is not None and not cols.empty else 0

    c_preview, c_export = s.st.columns(2, gap="small")
    with c_preview:
        s._render_preview_button_fragment(full_name)
    with c_export:
        if n_cols > 0:
            s.st.download_button(
                label=s.t("detail.export_dictionary"),
                data=s.export_schema_to_csv(cols, col_overrides),
                file_name=f"{row['catalog_name']}_{row['schema_name']}_{row['table_name']}_schema.csv",
                mime="text/csv",
                key=f"export_{full_name}",
                use_container_width=True,
                help=s.t("detail.export_dictionary_help"),
            )

    s.st.markdown(
        f'<div class="dd-section-header">'
        f'<span class="dd-eyebrow" style="margin-bottom:0">{s.t("detail.section_columns")}</span>'
        f'<span class="dd-section-count">{n_cols}</span>'
        f'</div>',
        unsafe_allow_html=True,
    )

    if n_cols <= 0:
        s.st.markdown(
            f'<p style="font-size:13px;color:var(--ink-40);padding:12px 0">{_html.escape(s.t("detail.no_columns"))}</p>',
            unsafe_allow_html=True,
        )
        return

    if n_cols > 50:
        s.st.info(s.t("detail.showing_first_50_columns", count=n_cols))
        cols = cols.head(50)

    power = s.is_power_user()
    col_edit = s.st.session_state.get("dd_col_edit_mode", "")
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

        s.st.markdown('<hr class="dd-col-divider">', unsafe_allow_html=True)
        r_name, r_type, r_desc, r_btn, r_star = s.st.columns([3, 2, 4, 1, 1], gap="small")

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
            if r_btn.button("✎", key=f"col_edit_{edit_key}", help=s.t("common.edit"), use_container_width=True):
                s.st.session_state["dd_col_edit_mode"] = edit_key
                s.st.rerun()

        col_bk_id = f"{full_name}::{cname}"
        is_col_bk = col_bk_id in s.st.session_state.get("col_bookmarks", set())
        if r_star.button(
            "★" if is_col_bk else "☆",
            key=f"colbk_{edit_key}",
            help=s.t("personalization.remove_bookmark") if is_col_bk else s.t("personalization.add_bookmark"),
            use_container_width=True,
        ):
            s._toggle_bookmark(col_bk_id, "col_bookmarks", "col_bookmark", is_col_bk)

        if col_edit == edit_key:
            s._render_column_edit_form(full_name, cname, edit_key, col_biz, col_def, override)


def _render_detail_comments(full_name: str, *, steward_email: str | None = None) -> None:
    """Render the threaded comments section and comment/reply forms."""
    from src.i18n import format_date, format_number

    s = _s()
    if steward_email is None:
        steward_email = s.get_table_steward(full_name)
    comments = s.get_table_comments(full_name)
    n_comments = sum(1 + len(c.get("replies", [])) for c in comments)
    s.st.markdown(
        f'<div class="dd-section-header">'
        f'<span class="dd-eyebrow" style="margin-bottom:0">{s.t("detail.section_comments")}</span>'
        f'<span class="dd-section-count">{format_number(n_comments)}</span>'
        f'</div>',
        unsafe_allow_html=True,
    )

    for c in comments:
        cid = str(c.get("comment_id", ""))
        s.st.markdown(
            f'<div class="dd-comment-row">'
            f'<span class="dd-comment-author">{_html.escape(str(c.get("author_name", "")))}</span>'
            f'<span class="dd-comment-date"> · {_html.escape(format_date(c.get("created_at")))}</span>'
            f'<div class="dd-comment-text">{_html.escape(str(c.get("comment_text", "")))}</div>'
            f'</div>',
            unsafe_allow_html=True,
        )
        for r in c.get("replies", []):
            _, reply_col = s.st.columns([1, 11])
            with reply_col:
                s.st.markdown(
                    f'<div class="dd-comment-row dd-comment-reply">'
                    f'<span class="dd-comment-author">{_html.escape(str(r.get("author_name", "")))}</span>'
                    f'<span class="dd-comment-date"> · {_html.escape(format_date(r.get("created_at")))}</span>'
                    f'<div class="dd-comment-text">{_html.escape(str(r.get("comment_text", "")))}</div>'
                    f'</div>',
                    unsafe_allow_html=True,
                )
        _, reply_form_col = s.st.columns([1, 11])
        with reply_form_col:
            s._render_comment_form(full_name, steward_email, f"{full_name}_{cid}", cid)

    s.st.markdown('<div style="margin-top: 12px;"></div>', unsafe_allow_html=True)
    s._render_comment_form(full_name, steward_email, full_name)


def _load_detail_grants(full_name: str, query_groups: tuple):
    """Query cached Unity Catalog grants visible to ``query_groups`` for ``full_name``."""
    s = _s()
    placeholders = ", ".join(f"%(grant_group_{i})s" for i in range(len(query_groups))) if query_groups else "''"
    grants_params: dict = {"table_full_name": full_name}
    for i, group in enumerate(query_groups):
        grants_params[f"grant_group_{i}"] = group
    grants_query = (
        f"SELECT DISTINCT principal, privilege FROM {s.CATALOG_CACHE}.{s.SCHEMA_CACHE}.permissions_cache "
        "WHERE table_full_name = %(table_full_name)s "
        f"AND (principal IN ({placeholders}) OR principal = 'SELECT_ALL_USERS') "
        "ORDER BY principal"
    )  # nosec B608
    return s.run_query(grants_query, grants_params)


def _user_has_select_grant(grants: Any) -> bool:
    """Return True when the caller holds SELECT-level privilege (not BROWSE-only) on the table."""
    if grants is None or getattr(grants, "empty", True) or "privilege" not in grants.columns:
        return False
    return any(str(priv or "").strip().upper() in _SELECT_PRIVILEGES for priv in grants["privilege"].tolist())


def _render_detail_grants(full_name: str, query_groups: tuple, *, grants: Any = None) -> None:
    """Render the grants/permissions panel in the detail side rail."""
    s = _s()
    if grants is None:
        grants = s._load_detail_grants(full_name, query_groups)
    n_grants = len(grants) if grants is not None and not grants.empty else 0
    s.st.markdown(
        f'<div class="dd-section-header" style="margin-top:0">'
        f'<span class="dd-eyebrow" style="margin-bottom:0">{s.t("detail.section_grants")}</span>'
        f'<span class="dd-section-count">{n_grants}</span>'
        f'</div>',
        unsafe_allow_html=True,
    )
    if n_grants <= 0:
        s.st.markdown(f'<p style="font-size:13px;color:var(--ink-40);padding:12px 0">{_html.escape(s.t("detail.no_grants"))}</p>', unsafe_allow_html=True)
        return

    if n_grants > 50:
        s.st.info(s.t("detail.showing_first_50_grants", count=n_grants))
        grants = grants.head(50)
    for g in grants.to_dict("records"):
        principal = str(g.get("principal", ""))
        privilege = str(g.get("privilege", ""))
        s.st.markdown('<div style="border-top: 1px solid var(--ink-10); margin: 8px 0 4px 0;"></div>', unsafe_allow_html=True)
        if principal == "SELECT_ALL_USERS":
            btn_label = s.t("detail.browse_public_tables", privilege=privilege)
            btn_key = f"grant_{full_name}_public_{privilege}"
        else:
            btn_label = s.t("detail.search_tables_accessible", principal=principal, privilege=privilege)
            btn_key = f"grant_{full_name}_{principal}_{privilege}"
        if s.st.button(btn_label, key=btn_key, use_container_width=True):
            s.st.session_state["group_filter"] = principal
            s.st.session_state.pop("catalog_search", None)
            s.st.session_state.pop("dd_nav_select", None)
            s.st.session_state.pop("_dd_sticky_nav", None)
            s.st.query_params.pop("table", None)
            s.st.rerun()


def _navigate_to_table(target_full_name: str, target_table_name: str) -> None:
    """Navigate Search detail panel to ``target_full_name`` cleanly (safe inside callbacks/dialogs)."""
    s = _s()
    s.st.session_state["dd_search_override"] = target_table_name
    s.st.session_state["dd_nav_select"] = target_full_name
    s.st.session_state.pop("group_filter", None)
    s.st.query_params["tab"] = "search"
    s.st.query_params["table"] = target_full_name


def _render_table_card_grid(items: list[dict[str, str]], key_prefix: str) -> None:
    """Render clickable ``.dd-related-card`` cells in a 3-column grid."""
    if not items:
        return
    s = _s()
    cols = s.st.columns(min(3, len(items)), gap="small")
    for i, item in enumerate(items):
        full_n = item["full_name"]
        tbl_name = item["table_name"]
        badge_esc = _html.escape(item["badge"])
        name_esc = _html.escape(tbl_name)
        sch_esc = _html.escape(item["schema"])
        with cols[i % 3]:
            s.st.markdown(
                f'<div class="dd-related-card">'
                f'<div class="dd-related-badge">{badge_esc}</div>'
                f'<div class="dd-related-name">{name_esc}</div>'
                f'<div class="dd-related-schema">{sch_esc}</div>'
                f'</div>',
                unsafe_allow_html=True,
            )
            s.st.button(
                s.t("detail.open_related"),
                key=f"{key_prefix}_{full_n}_{i}",
                type="secondary",
                use_container_width=True,
                on_click=s._navigate_to_table,
                args=(full_n, tbl_name),
            )


def _extract_downstream_items(ds_rows: _pd.DataFrame) -> list[dict[str, str]]:
    """Build deduplicated downstream card items sorted by hop depth."""
    if ds_rows is None or ds_rows.empty:
        return []
    s = _s()
    df = ds_rows.copy()
    has_depth = "depth" in df.columns
    if has_depth:
        df["_sort_depth"] = _pd.to_numeric(df["depth"], errors="coerce").fillna(999)
        df = df.sort_values(by=["_sort_depth", "entity_full_name"], ascending=[True, True])
    seen: set[str] = set()
    items: list[dict[str, str]] = []
    for rec in df.to_dict("records"):
        efn = str(rec.get("entity_full_name") or "").strip()
        if not efn or efn in seen:
            continue
        seen.add(efn)
        parts = efn.split(".")
        tbl_name = parts[-1]
        schema_str = ".".join(parts[:-1]) if len(parts) > 1 else ""
        etype = str(rec.get("entity_type") or "TABLE").strip() or "TABLE"
        raw_depth = rec.get("depth") if has_depth else None
        if raw_depth is not None and not _pd.isna(raw_depth):
            try:
                badge = s.t("detail.downstream_step_badge", depth=int(raw_depth), entity_type=etype)
            except (TypeError, ValueError):
                badge = etype
        else:
            badge = etype
        items.append({
            "full_name": efn,
            "table_name": tbl_name,
            "schema": schema_str,
            "badge": badge,
        })
    return items


def _render_downstream_dialog(
    full_name: str,
    ds_items: list[dict[str, str]],
    has_critical: bool,
) -> None:
    """Modal body showing all visible downstream assets as navigable table cards."""
    s = _s()
    s.st.markdown(s.VIS_WIDE_CSS, unsafe_allow_html=True)
    s.st.markdown(f"**{full_name}**")
    if has_critical:
        s.st.markdown(
            f'<p style="font-family:var(--font-sans);font-size:12px;color:var(--accent);'
            f'padding:4px 0 8px;">{s.t("detail.downstream_certified_warning")}</p>',
            unsafe_allow_html=True,
        )
    s.st.markdown(
        f'<p style="font-family:var(--font-mono);font-size:12px;color:var(--ink-60);'
        f'padding:0 0 12px;">{_html.escape(s.t("detail.downstream_scope"))}</p>',
        unsafe_allow_html=True,
    )
    s._render_table_card_grid(ds_items, key_prefix="ds_dlg")


def render_downstream_impact_dialog(
    full_name: str,
    ds_items: list[dict[str, str]],
    has_critical: bool,
) -> None:
    s = _s()
    s.st.dialog(s.t("detail.downstream_dialog_title"), width="large")(s._render_downstream_dialog)(
        full_name,
        ds_items,
        has_critical,
    )


def _render_downstream_expand_button(
    full_name: str,
    ds_items: list[dict[str, str]],
    has_critical: bool,
) -> None:
    s = _s()
    if s.st.button(
        s.t("detail.expand_downstream"),
        key=f"expand_ds_{full_name}",
        type="secondary",
        use_container_width=True,
    ):
        s.render_downstream_impact_dialog(full_name, ds_items, has_critical)


_render_downstream_expand_fragment = _render_downstream_expand_button


def _render_detail_downstream_impact(full_name: str, query_groups: tuple) -> None:
    """Render downstream impact summary, expand button, and navigable table cards."""
    from src.i18n import format_number

    s = _s()
    n_downstream: int | None = 0
    has_critical = False
    ds_items: list[dict[str, str]] = []
    try:
        lineage = s.get_multi_hop_lineage(full_name, depth=2, groups=tuple(query_groups))
        if lineage is not None and {"direction", "entity_full_name"} <= set(lineage.columns):
            ds_rows = lineage[
                lineage["direction"].str.upper().eq("DOWNSTREAM")
                & lineage["entity_full_name"].ne(full_name)
            ]
            n_downstream = ds_rows["entity_full_name"].nunique()
            if "entity_type" in ds_rows.columns:
                has_critical = ds_rows["entity_type"].str.contains("certified|production", case=False, na=False).any()
            if n_downstream > 0:
                ds_items = s._extract_downstream_items(ds_rows)
    except Exception:
        s.logging.exception("Could not calculate downstream impact for %s", full_name)
        n_downstream = None

    downstream_badge = format_number(n_downstream) if n_downstream is not None else "—"
    s.st.markdown(
        f'<div class="dd-section-header">'
        f'<span class="dd-eyebrow" style="margin-bottom:0">{s.t("detail.section_downstream")}</span>'
        f'<span class="dd-section-count">{downstream_badge}</span>'
        f'</div>',
        unsafe_allow_html=True,
    )
    if n_downstream is None:
        s.st.caption(s.t("detail.downstream_unavailable"))
    elif n_downstream == 0:
        s.st.markdown(
            f'<p style="font-size:13px;color:var(--ink-40);padding:4px 0 12px">'
            f'{_html.escape(s.t("detail.downstream_none"))}</p>',
            unsafe_allow_html=True,
        )
    else:
        if has_critical:
            s.st.markdown(
                f'<p style="font-family:var(--font-sans);font-size:12px;color:var(--accent);'
                f'padding:4px 0 8px;">{s.t("detail.downstream_certified_warning")}</p>',
                unsafe_allow_html=True,
            )
        s.st.markdown(
            f'<p style="font-family:var(--font-mono);font-size:12px;color:var(--ink-60);'
            f'padding:0 0 8px;">{_html.escape(s.t("detail.downstream_scope"))}</p>',
            unsafe_allow_html=True,
        )
        if ds_items:
            _, btn_col = s.st.columns([2, 3], gap="small")
            with btn_col:
                s._render_downstream_expand_fragment(full_name, ds_items, has_critical)
            s._render_table_card_grid(ds_items[:3], key_prefix="ds_rel")
            if len(ds_items) > 3:
                s.st.caption(s.t("detail.downstream_more_hint", shown=3, total=len(ds_items)))


def _format_relationship_badge(raw_badge: str) -> str:
    """Translate known related-table relationship labels."""
    s = _s()
    if raw_badge == "Same schema":
        return s.t("detail.same_schema")
    if raw_badge == "Shared column":
        return s.t("detail.shared_column")
    return _html.escape(raw_badge)


def _format_relationship_badge_raw(raw_badge: str) -> str:
    """Return translated unescaped related-table relationship label for grid rendering."""
    s = _s()
    if raw_badge == "Same schema":
        return str(s.t("detail.same_schema"))
    if raw_badge == "Shared column":
        return str(s.t("detail.shared_column"))
    return raw_badge


def _render_detail_lineage_and_related(row: _pd.Series, full_name: str, query_groups: tuple) -> None:
    """Render the lineage graph and related table cards."""
    from src.i18n import format_number

    s = _s()
    graph_nodes, graph_links = s._build_lineage_graph(
        full_name, str(row["table_name"]), query_groups, s.run_query, max_depth=2,
    )
    rel_placeholders = ", ".join(f"%(group_{i})s" for i in range(len(query_groups))) if query_groups else "''"
    rel_params = {"catalog_name": row["catalog_name"], "schema_name": row["schema_name"], "full_name": full_name}
    for i, group in enumerate(query_groups):
        rel_params[f"group_{i}"] = group
    perm_exists = (
        f"EXISTS (SELECT 1 FROM {s.CATALOG_CACHE}.{s.SCHEMA_CACHE}.permissions_cache p "
        f"WHERE p.table_full_name = t.full_name AND (p.principal IN ({rel_placeholders}) OR p.principal = 'SELECT_ALL_USERS'))"
    )
    related_query = (
        "("
        "SELECT t.full_name, t.table_name, t.catalog_name, t.schema_name, 'Same schema' AS relationship "
        f"FROM {s.CATALOG_CACHE}.{s.SCHEMA_CACHE}.tables_metadata t "
        "WHERE t.catalog_name = %(catalog_name)s AND t.schema_name = %(schema_name)s "
        f"AND t.full_name != %(full_name)s AND {perm_exists} LIMIT 12"
        ") UNION ("
        "SELECT DISTINCT t.full_name, t.table_name, t.catalog_name, t.schema_name, 'Shared column' AS relationship "
        f"FROM {s.CATALOG_CACHE}.{s.SCHEMA_CACHE}.columns_metadata c1 JOIN {s.CATALOG_CACHE}.{s.SCHEMA_CACHE}.columns_metadata c2 ON c1.column_name = c2.column_name "
        f"JOIN {s.CATALOG_CACHE}.{s.SCHEMA_CACHE}.tables_metadata t ON c2.table_full_name = t.full_name "
        "WHERE c1.table_full_name = %(full_name)s AND c2.table_full_name != %(full_name)s "
        f"AND {perm_exists} LIMIT 12"
        ") LIMIT 12"
    )  # nosec B608
    related = s.run_query(related_query, rel_params)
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
            rel_badge = s._format_relationship_badge(str(rel.get("relationship", "")))
            if rel_full not in existing_node_ids:
                existing_node_ids.add(rel_full)
                graph_nodes.append({"id": rel_full, "label": rel_name, "current": False, "relationship": rel_badge})
            link_pair = tuple(sorted((full_name, rel_full)))
            if link_pair not in existing_links:
                existing_links.add(link_pair)
                graph_links.append({"from": full_name, "to": rel_full})

    s.st.markdown(
        f'<div class="dd-section-header">'
        f'<span class="dd-eyebrow" style="margin-bottom:0">{s.t("detail.section_lineage")} & {s.t("detail.section_related")}</span>'
        f'<span class="dd-section-count">{s.t("detail.related_count", formatted_count=format_number(n_related))}</span>'
        f'</div>',
        unsafe_allow_html=True,
    )
    lin_nav_target = s.render_lineage_graph(
        graph_nodes,
        graph_links,
        height=350,
        key=f"lin_vis_{full_name}",
        full_name=full_name,
    )
    s._trigger_lineage_navigation(lin_nav_target, full_name)
    s.st.markdown(
        f'<p style="font-family:var(--font-sans);font-size:12px;color:var(--ink-60);margin:4px 0 0;">'
        f'{_html.escape(s.t("detail.lineage_hint"))}</p>',
        unsafe_allow_html=True,
    )

    if n_related > 0:
        s.st.markdown('<div style="margin-top: 16px;"></div>', unsafe_allow_html=True)
        rel_items = [
            {
                "full_name": str(rel.get("full_name", "")),
                "table_name": str(rel.get("table_name", "")),
                "schema": f"{rel.get('catalog_name', '')}.{rel.get('schema_name', '')}",
                "badge": s._format_relationship_badge_raw(str(rel.get("relationship", ""))),
            }
            for rel in related.to_dict("records")
        ]
        s._render_table_card_grid(rel_items, key_prefix="rel")


def _render_detail_panel(row: _pd.Series, full_name: str, query_groups: tuple) -> None:
    """Render the two-column table detail panel (main + side)."""
    s = _s()
    caller_token = s.get_caller_table_api_token()
    published_map = s.fetch_authorized_published_apis(
        bearer_token=caller_token,
        require_token=True,
        error_ttl_seconds=15.0,
    )
    session_groups = tuple(
        g for g in (s.st.session_state.get("user_groups") or ())
        if g and g != "none"
    )
    grant_groups = session_groups if session_groups else query_groups
    grants = s._load_detail_grants(full_name, grant_groups)
    has_select = s._user_has_select_grant(grants)
    cols_df = s.get_table_columns(full_name)
    col_overrides = s.get_column_overrides(full_name)
    steward_email = s.get_table_steward(full_name)
    col_main, col_side = s.st.columns([7, 5], gap="large")
    with col_main:
        s._render_detail_header(
            row,
            full_name,
            steward_email=steward_email,
            cols_df=cols_df,
            col_overrides=col_overrides,
        )
        s._render_detail_columns(row, full_name, cols=cols_df, col_overrides=col_overrides)
        s._render_detail_comments(full_name, steward_email=steward_email)
    with col_side:
        s.render_table_api_section(
            full_name,
            published_map=published_map,
            has_select=has_select,
            bearer_token=caller_token,
        )
        s._render_detail_grants(full_name, query_groups, grants=grants)
        s._render_detail_downstream_impact(full_name, query_groups)
        s._render_detail_lineage_and_related(row, full_name, query_groups)
