"""Helpers shared across cards/ submodules.

Contents:
- ``_DQ_GRADES`` / ``_dq_grade``  — DQ score → letter grade + CSS class.
  Used by discovery cards (banner colour) and the search-page table card.
- ``_compute_live_completeness``  — column-definition coverage percentage.
  Used by the search page hero metric and (future) admin reports.
- ``_POST_COLOR``                  — CMS post-type → accent colour.
  Used by ``render_cms_banner`` (discovery) and the admin CMS section.
"""
from __future__ import annotations


from src.config import CATALOG_CACHE, SCHEMA_CACHE
from src.db.duckdb_adapter import _duckdb_available
from src.db.queries import run_query
import streamlit as st
import html as _html

def _render_empty_state(icon: str, text: str) -> None:
    """Renders a consistent empty state placeholder for UI components.

    Args:
        icon: An emoji or character string to display prominently as the icon.
        text: The descriptive message to display below the icon.
    """
    st.markdown(
        f'<div style="padding: 24px; text-align: center; background: var(--paper-deep); border: 1px dashed var(--ink-20); border-radius: 4px;">'
        f'<div style="font-size: 24px; color: var(--ink-40); margin-bottom: 8px;" aria-hidden="true">{_html.escape(icon)}</div>'
        f'<div style="font-family: var(--font-sans); font-size: 14px; color: var(--ink-60);">{_html.escape(text)}</div>'
        f'</div>',
        unsafe_allow_html=True,
    )

_DQ_GRADES = [
    (90, "A", "dq-a"),
    (75, "B", "dq-b"),
    (60, "C", "dq-c"),
    (0,  "D", "dq-d"),
]


def _dq_grade(score_str) -> tuple:
    """Return (letter, css_class) from a dq_score string or number."""
    try:
        score = float(score_str or 0)
    except (ValueError, TypeError):
        score = 0
    for threshold, letter, cls in _DQ_GRADES:
        if score >= threshold:
            return letter, cls
    return "D", "dq-d"


def _compute_live_completeness(
    table_full_name: str,
    *,
    cols_df=None,
    col_overrides: dict | None = None,
) -> float:
    """Live column-definition coverage: (metadata comment OR user override) / total cols."""
    if cols_df is not None:
        if getattr(cols_df, "empty", True):
            return 0.0
        total = len(cols_df)
        if total <= 0:
            return 0.0
        overrides = col_overrides or {}
        defined = 0
        cnames = cols_df["column_name"].tolist() if "column_name" in cols_df else [""] * total
        ccomments = cols_df["comment"].tolist() if "comment" in cols_df else [""] * total
        for cname_raw, comment_raw in zip(cnames, ccomments):
            has_comment = isinstance(comment_raw, str) and bool(comment_raw.strip())
            if not has_comment and comment_raw is not None and not isinstance(comment_raw, str):
                s = str(comment_raw).strip()
                has_comment = bool(s and s.lower() != "nan")
            cname = "" if cname_raw is None else str(cname_raw)
            ovr_def = str((overrides.get(cname) or {}).get("definition") or "").strip()
            if has_comment or ovr_def:
                defined += 1
        return defined / total * 100.0

    bno_tbl = (
        "user_data.business_name_overrides"
        if _duckdb_available()
        else f"{CATALOG_CACHE}.{SCHEMA_CACHE}.business_name_overrides"
    )
    q = (
        "SELECT COUNT(*) AS total, "
        "COUNT(CASE WHEN (cm.comment IS NOT NULL AND cm.comment != '') "
        "           OR  (bno.definition IS NOT NULL AND bno.definition != '') "
        "           THEN 1 END) AS defined "
        f"FROM {CATALOG_CACHE}.{SCHEMA_CACHE}.columns_metadata cm "
        f"LEFT JOIN {bno_tbl} bno "
        "  ON cm.table_full_name = bno.table_full_name AND cm.column_name = bno.column_name "
        "WHERE cm.table_full_name = %(fn)s"
    )
    try:
        result = run_query(q, {"fn": table_full_name})
        if result is None or result.empty:
            return 0.0
        total = int(result.iloc[0]["total"] or 0)
        defined = int(result.iloc[0]["defined"] or 0)
        return (defined / total * 100) if total > 0 else 0.0
    except Exception:
        return 0.0


_POST_COLOR = {
    "announcement":  "var(--accent)",
    "featured_table": "var(--deepblue)",
    "guide":         "var(--forest)",
}
