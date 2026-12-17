"""Tests for UX backlog items: deep links, unified editor validation, glossary DB, pagination/facets, branding/theme, air-gapped fonts, and UI polish."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import MagicMock, patch

import duckdb
import pandas as pd
from streamlit.testing.v1 import AppTest

from src.config import CATALOG_CACHE, MAX_BUSINESS_NAME_LEN, MAX_DEFINITION_LEN, SCHEMA_CACHE
from src.db.queries import get_glossary_terms
from src.ui.css import (
    DEFAULT_BRAND_PROFILE,
    build_brand_theme_css,
    clear_brand_profile_cache,
    get_active_brand_profile,
)

REPO_ROOT = Path(__file__).parent.parent

with open(REPO_ROOT / "locale" / "en.json", encoding="utf-8") as _f:
    EN_LOCALE = json.load(_f)
with open(REPO_ROOT / "locale" / "fr.json", encoding="utf-8") as _f:
    FR_LOCALE = json.load(_f)


# ── 1. Deep-link URLs ────────────────────────────────────────────────────────


def _make_auth_tables() -> pd.DataFrame:
    return pd.DataFrame([
        {
            "full_name": "main.sales.orders",
            "catalog_name": "main",
            "schema_name": "sales",
            "table_name": "orders",
            "table_description": "Customer orders",
            "dq_score": 95,
            "steward_email": "owner+sales&ops@example.com",
            "match_type": "Table",
            "name": "orders",
            "description": "Customer orders",
        },
        {
            "full_name": "analytics.marketing.campaigns",
            "catalog_name": "analytics",
            "schema_name": "marketing",
            "table_name": "campaigns",
            "table_description": "Marketing campaigns",
            "dq_score": 62,
            "steward_email": "mkt@example.com",
            "match_type": "Table",
            "name": "campaigns",
            "description": "Marketing campaigns",
        },
    ])


def test_deep_link_persists_on_select_clears_on_back_and_restores_on_refresh():
    """Selecting a table writes ?tab=search&table=...; back clears table; refresh restores."""
    tables_df = _make_auth_tables()

    def search_app():
        import streamlit as st
        from src.pages.search import render_search_page

        st.session_state["user_email"] = "user@example.com"
        render_search_page(("group1",))

    at = AppTest.from_function(search_app)
    with patch("src.pages.search.get_authorized_tables", return_value=tables_df), \
         patch("src.pages.search.search_all_metadata", return_value=tables_df.iloc[:1]), \
         patch("src.pages.search.get_table_columns", return_value=pd.DataFrame(columns=["column_name", "data_type", "comment"])), \
         patch("src.pages.search.get_table_comments", return_value=[]), \
         patch("src.pages.search.get_table_steward", return_value=""), \
         patch("src.pages.search.get_column_overrides", return_value={}), \
         patch("src.pages.search.run_query", return_value=pd.DataFrame()), \
         patch("src.pages.search.get_multi_hop_lineage", return_value=pd.DataFrame()), \
         patch("src.pages.search._build_lineage_graph", return_value=([], [])), \
         patch("src.pages.search.track_search"), \
         patch("src.pages.search._pref_upsert"):
        at.run()
        at.session_state["catalog_search"] = "orders"
        at.run()

        # Single authorized result auto-opens detail panel directly
        assert at.query_params["tab"] in ("search", ["search"])
        assert at.query_params["table"] in ("main.sales.orders", ["main.sales.orders"])

        # Clicking back clears table query param and reveals the result card
        at.button(key="search_back").click().run()
        assert "table" not in at.query_params
        view_btn = next(b for b in at.button if b.key and b.key.startswith("view_main.sales.orders_"))
        view_btn.click().run()
        assert at.query_params["table"] in ("main.sales.orders", ["main.sales.orders"])

        # Simulate browser refresh with ?tab=search&table=main.sales.orders and fresh session_state
        at_refresh = AppTest.from_function(search_app)
        at_refresh.query_params["tab"] = "search"
        at_refresh.query_params["table"] = "main.sales.orders"
        at_refresh.run()
        assert not at_refresh.exception
        assert any("main.sales.orders" in c.value for c in at_refresh.code)


def test_unauthorized_deep_link_denies_without_leaking_metadata():
    tables_df = _make_auth_tables()

    def search_app():
        import streamlit as st
        from src.pages.search import render_search_page

        st.session_state["user_email"] = "user@example.com"
        render_search_page(("group1",))

    at = AppTest.from_function(search_app)
    at.query_params["tab"] = "search"
    at.query_params["table"] = "secret_catalog.hr.executive_comp"

    with patch("src.pages.search.get_authorized_tables", return_value=tables_df), \
         patch("src.pages.search.get_table_columns") as mock_cols:
        at.run()

    mock_cols.assert_not_called()
    assert at.error[0].value == EN_LOCALE["detail"]["unauthorized"]
    all_md = " ".join(m.value for m in at.markdown)
    assert "executive_comp" not in all_md
    assert "secret_catalog" not in all_md


# ── 2. Unified Editorial Dialog & Field-level Validation ─────────────────────


def test_raw_unescaped_steward_passed_to_unified_editor():
    """steward_email containing '&' must be passed raw (not '&amp;') into render_unified_table_editor."""
    tables_df = _make_auth_tables()

    def detail_app(row_series):
        import streamlit as st
        from src.pages.search import _render_detail_panel

        st.session_state["_live_completeness_main.sales.orders"] = 95
        st.session_state["recent_views"] = []
        _render_detail_panel(row_series, "main.sales.orders", ("group1",))

    at = AppTest.from_function(detail_app, args=(tables_df.iloc[0],))
    with patch("src.pages.search.is_power_user", return_value=True), \
         patch("src.pages.search.get_table_comments", return_value=[]), \
         patch("src.pages.search.get_table_steward", return_value="owner+sales&ops@example.com"), \
         patch("src.pages.search.get_column_overrides", return_value={}), \
         patch("src.pages.search.get_table_columns", return_value=pd.DataFrame(columns=["column_name", "data_type", "comment"])), \
         patch("src.pages.search.run_query", return_value=pd.DataFrame()), \
         patch("src.pages.search.get_multi_hop_lineage", return_value=pd.DataFrame()), \
         patch("src.pages.search._build_lineage_graph", return_value=([], [])), \
         patch("src.pages.search._pref_upsert"), \
         patch("src.pages.search.render_unified_table_editor") as mock_unified:
        at.run()
        at.button(key="edit_tbl_main.sales.orders").click().run()

    mock_unified.assert_called_once()
    assert mock_unified.call_args.kwargs["current_steward"] == "owner+sales&ops@example.com"
    assert "&amp;" not in mock_unified.call_args.kwargs["current_steward"]


def test_unified_editor_surfaces_field_level_validation_errors():
    def editor_app():
        from src.ui.cards.detail import render_unified_table_editor

        render_unified_table_editor(
            "main.sales.orders",
            current_desc="Existing desc",
            current_steward="steward@example.com",
            current_name_en="Orders",
            current_name_fr="Commandes",
            current_def_en="Def EN",
            current_def_fr="Def FR",
        )

    at = AppTest.from_function(editor_app)
    with patch("src.ui.cards.detail.save_table_metadata") as mock_save_meta, \
         patch("src.ui.cards.detail.save_table_business_name") as mock_save_fn:
        at.run()
        # 1. Invalid email + overly long description
        at.text_area(key="unified_meta_meta_desc").set_value("x" * (MAX_DEFINITION_LEN + 5))
        at.text_input(key="unified_meta_meta_steward").set_value("bad@")
        at.button(key="unified_meta_save_table_meta").click().run()

        mock_save_meta.assert_not_called()
        errs = [e.value for e in at.error]
        assert any(str(MAX_DEFINITION_LEN) in msg for msg in errs)
        assert EN_LOCALE["detail"]["invalid_email"] in errs

        # 2. Empty metadata required fields
        at.text_area(key="unified_meta_meta_desc").set_value("   ")
        at.text_input(key="unified_meta_meta_steward").set_value("   ")
        at.button(key="unified_meta_save_table_meta").click().run()
        assert EN_LOCALE["detail"]["validation_metadata_required"] in [e.value for e in at.error]

        # 3. Business name > MAX_BUSINESS_NAME_LEN
        at.text_input(key="unified_fn_fn_en").set_value("y" * (MAX_BUSINESS_NAME_LEN + 3))
        at.button(key="unified_fn_save_friendly_name").click().run()
        mock_save_fn.assert_not_called()
        assert any(str(MAX_BUSINESS_NAME_LEN) in e.value for e in at.error)

        # 4. Empty friendly name fields
        at.text_input(key="unified_fn_fn_en").set_value("")
        at.text_input(key="unified_fn_fn_fr").set_value("")
        at.text_area(key="unified_fn_fd_en").set_value("")
        at.text_area(key="unified_fn_fd_fr").set_value("")
        at.button(key="unified_fn_save_friendly_name").click().run()
        assert EN_LOCALE["detail"]["validation_friendly_name_required"] in [e.value for e in at.error]


# ── 3. UC / DuckDB-backed Business Glossary ──────────────────────────────────


def test_get_glossary_terms_queries_duckdb_in_non_demo_mode(monkeypatch):
    with duckdb.connect() as con:
        con.execute("ATTACH ':memory:' AS data_governance")
        con.execute("CREATE SCHEMA data_governance.dictionary_cache")
        con.execute(
            """
            CREATE TABLE data_governance.dictionary_cache.glossary_terms AS
            SELECT * FROM (VALUES
                ('Gross Margin', 'Revenue minus COGS', 'Rev - COGS', 'Finance', 'fin@org.ca', ['main.fin.ledger'])
            ) AS g(term, definition, calculation, domain, steward, related_tables)
            """
        )

        monkeypatch.setenv("DEMO_DATA", "false")
        monkeypatch.setattr(
            "src.db.queries._base_run_query",
            lambda sql, params=None: con.execute(sql).fetchdf(),
        )
        df = get_glossary_terms()

    assert len(df) == 1
    assert df.iloc[0]["term"] == "Gross Margin"
    assert df.iloc[0]["related_tables"] == ["main.fin.ledger"]


def test_get_glossary_terms_handles_missing_table_gracefully(monkeypatch):
    monkeypatch.setenv("DEMO_DATA", "false")
    monkeypatch.setattr(
        "src.db.queries._base_run_query",
        lambda sql, params=None: (_ for _ in ()).throw(RuntimeError("Catalog Error: glossary_terms does not exist")),
    )
    df = get_glossary_terms()
    assert df.empty
    assert list(df.columns) == ["term", "definition", "calculation", "domain", "steward", "related_tables"]


def test_glossary_page_uses_get_glossary_terms_and_renders_empty_state(monkeypatch):
    monkeypatch.setenv("DEMO_DATA", "false")

    def app():
        from src.pages.glossary import render_glossary
        render_glossary(("group1",))

    with patch("src.pages.glossary.get_authorized_table_names", return_value=set()), \
         patch("src.pages.glossary.get_glossary_terms", return_value=pd.DataFrame(columns=["term", "definition", "calculation", "domain", "steward", "related_tables"])):
        at = AppTest.from_function(app).run()

    assert not at.exception
    assert any(EN_LOCALE["glossary"]["no_terms"] in m.value for m in at.markdown)


# ── 4. Search Pagination & Facets ────────────────────────────────────────────


def test_search_facets_and_configurable_pagination():
    rows = []
    for i in range(60):
        cat = "main" if i < 40 else "analytics"
        sch = "sales" if i < 20 else ("finance" if i < 40 else "marketing")
        score = 95 if i < 30 else 65
        rows.append({
            "full_name": f"{cat}.{sch}.tbl_{i}",
            "name": f"tbl_{i}",
            "table_name": f"tbl_{i}",
            "match_type": "Table",
            "catalog_name": cat,
            "schema_name": sch,
            "description": f"Table {i}",
            "dq_score": score,
        })
    df = pd.DataFrame(rows)

    def search_app():
        import streamlit as st
        from src.pages.search import render_search_page

        st.session_state["user_email"] = "user@example.com"
        render_search_page(("group1",))

    at = AppTest.from_function(search_app)
    with patch("src.pages.search.get_authorized_tables", return_value=df), \
         patch("src.pages.search.search_all_metadata", return_value=df), \
         patch("src.pages.search.track_search"):
        at.run()
        at.session_state["catalog_search"] = "tbl_0"
        at.run()

        # Default page size 25 -> 25 cards on page 1
        assert len([b for b in at.button if b.key and b.key.startswith("view_")]) == 25

        # Switch page size to 50 -> 50 cards on page 1
        at.selectbox(key="search_res_page_size").set_value(50).run()
        assert len([b for b in at.button if b.key and b.key.startswith("view_")]) == 50

        # Filter by Catalog = analytics & DQ Grade = C -> 20 items (indices 40..59)
        at.multiselect(key="search_res_facet_catalog").set_value(["analytics"]).run()
        at.multiselect(key="search_res_facet_grade").set_value(["C"]).run()
        view_btns = [b for b in at.button if b.key and b.key.startswith("view_")]
        assert len(view_btns) == 20
        assert all("analytics.marketing." in b.key for b in view_btns)


# ── 5. Brand Profile & Light/Dark/System Theme Consumer ──────────────────────


def test_brand_profile_fetch_cache_and_fallback(monkeypatch):
    clear_brand_profile_cache()
    monkeypatch.setenv("PORTAL_BASE_URL", "https://portal.internal")

    payload = {
        **DEFAULT_BRAND_PROFILE,
        "version": 4,
        "company_name": "Acme Research",
        "logo_url": "/api/v1/brand/logo/acme.png",
        "logo_alt_en": "Acme logo",
        "logo_alt_fr": "Logo Acme",
        "default_theme_mode": "dark",
        "light_tokens": {**DEFAULT_BRAND_PROFILE["light_tokens"], "accent": "#112233"},
        "dark_tokens": {**DEFAULT_BRAND_PROFILE["dark_tokens"], "accent": "#445566"},
    }
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = payload

    with patch("platform_ui.theme.httpx.Client.get", return_value=mock_resp) as mock_get:
        prof1 = get_active_brand_profile()
        prof2 = get_active_brand_profile()
    mock_get.assert_called_once()
    assert prof1["company_name"] == "Acme Research"
    assert prof1["logo_url"] == "https://portal.internal/api/v1/brand/logo/acme.png"
    assert prof1["light_tokens"]["accent"] == "#112233"
    assert prof2["version"] == 4

    # Fallback when Portal is unreachable
    clear_brand_profile_cache()
    with patch("platform_ui.theme.httpx.Client.get", side_effect=ConnectionError("down")):
        fallback = get_active_brand_profile()
    assert fallback["company_name"] == DEFAULT_BRAND_PROFILE["company_name"]
    assert fallback["light_tokens"]["accent"] == DEFAULT_BRAND_PROFILE["light_tokens"]["accent"]


def test_theme_mode_css_and_header_logo(monkeypatch):
    clear_brand_profile_cache()
    light_css = build_brand_theme_css(DEFAULT_BRAND_PROFILE, "light")
    dark_css = build_brand_theme_css(DEFAULT_BRAND_PROFILE, "dark")
    sys_css = build_brand_theme_css(DEFAULT_BRAND_PROFILE, "system")

    assert "#FAF7F0" in light_css
    assert "prefers-color-scheme: dark" not in light_css
    assert "#161412" in dark_css
    assert "color-scheme: dark" in dark_css
    assert "@media (prefers-color-scheme: dark)" in sys_css

    monkeypatch.setenv("PORTAL_BASE_URL", "https://portal.internal")
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = {
        **DEFAULT_BRAND_PROFILE,
        "logo_url": "/api/v1/brand/logo/org.png",
        "logo_alt_en": "Org Crest",
        "logo_alt_fr": "Emblème Org",
    }

    def header_app():
        from src.ui.header import render_header
        render_header(user_name="Alice", active_tab="search")

    clear_brand_profile_cache()
    with patch("platform_ui.theme.httpx.Client.get", return_value=mock_resp):
        at = AppTest.from_function(header_app).run()
        at.button(key="theme_btn_dark").click().run()
        assert at.session_state["theme_mode"] == "dark"
        html_bodies = " ".join(getattr(el.proto, "body", "") for el in at.get("html"))
        assert 'alt="Org Crest"' in html_bodies
        assert 'data-theme="dark"' in html_bodies

        at.button(key="lang_btn_fr").click().run()
        html_bodies_fr = " ".join(getattr(el.proto, "body", "") for el in at.get("html"))
        assert 'alt="Emblème Org"' in html_bodies_fr


# ── 6. UI Polish, Air-gapped Fonts, Footer, Observer Guard, Locale Parity ────


def test_airgapped_fonts_and_ui_polish(monkeypatch):
    # Air-gapped CSS removes Google Fonts and loads local font stack
    monkeypatch.setenv("AIRGAPPED_MODE", "true")
    from src.ui.css import _get_base_css
    css_airgapped = _get_base_css()
    assert "fonts.googleapis.com" not in css_airgapped
    assert "Palatino Linotype" in css_airgapped

    monkeypatch.setenv("AIRGAPPED_MODE", "false")
    css_normal = _get_base_css()
    assert "fonts.googleapis.com" in css_normal

    # Single delegated click listener guard in header.py
    header_src = (REPO_ROOT / "src" / "ui" / "header.py").read_text(encoding="utf-8")
    assert "if (!parentWin.__ddHeaderDelegatedClick)" in header_src

    # Dynamic footer renders CATALOG_CACHE.SCHEMA_CACHE
    def footer_app():
        from src.ui.header import render_footer
        render_footer()

    at = AppTest.from_function(footer_app).run()
    assert any(f"{CATALOG_CACHE}.{SCHEMA_CACHE}" in m.value for m in at.markdown)

    # Zero UI emojis in catalog.py, search.py, discovery.py, detail.py
    forbidden_emojis = ["📁", "📂", "📄", "🔒", "🔍", "🔔", "👥", "✨", "🔖", "💡", "⏱", "📭"]
    for rel_path in (
        "src/pages/catalog.py",
        "src/pages/search.py",
        "src/ui/cards/discovery.py",
        "src/ui/cards/detail.py",
    ):
        text = (REPO_ROOT / rel_path).read_text(encoding="utf-8")
        for emoji in forbidden_emojis:
            assert emoji not in text, f"Emoji {emoji!r} still present in {rel_path}"

    # 100% EN/FR locale key parity
    def flatten_keys(d: dict, prefix: str = "") -> set[str]:
        keys: set[str] = set()
        for k, v in d.items():
            full = f"{prefix}.{k}" if prefix else k
            if isinstance(v, dict):
                keys |= flatten_keys(v, full)
            else:
                keys.add(full)
        return keys

    assert flatten_keys(EN_LOCALE) == flatten_keys(FR_LOCALE)
