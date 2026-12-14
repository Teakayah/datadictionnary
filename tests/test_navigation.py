"""
Tests for the feat/health-dashboard branch: tab navigation, new pages,
auto-login security, and UX requirements.

Run with:
    pytest tests/test_navigation.py -v
"""

from __future__ import annotations

import os
import pandas as pd
import pytest
from unittest.mock import MagicMock, patch
from src.i18n import t
from streamlit.testing.v1 import AppTest

from tests.conftest import get_db_cursor, sql_returns

APP_PATH = os.path.join(os.path.dirname(__file__), "..", "app.py")


def _make_mock_msal(
    token_result: dict | None = None,
    silent_result: dict | None = None,
    accounts: list | None = None,
) -> MagicMock:
    """Return a mock MSAL app pre-configured for auth-hardening tests.

    Args:
        token_result:  Value returned by acquire_token_by_authorization_code.
        silent_result: Value returned by acquire_token_silent.
        accounts:      Value returned by get_accounts.
    """
    m = MagicMock()
    m.get_authorization_request_url.return_value = "https://login.microsoftonline.com/auth"
    m.get_accounts.return_value = accounts if accounts is not None else []
    if token_result is not None:
        m.acquire_token_by_authorization_code.return_value = token_result
    if silent_result is not None:
        m.acquire_token_silent.return_value = silent_result
    return m


# ── Sample data ───────────────────────────────────────────────────────────────

def make_tables_df() -> pd.DataFrame:
    return pd.DataFrame({
        "full_name":         ["main.sales.orders", "main.sales.customers"],
        "catalog_name":      ["main", "main"],
        "schema_name":       ["sales", "sales"],
        "table_name":        ["orders", "customers"],
        "table_description": ["All customer orders", "Customer master data"],
        "table_type":        ["TABLE", "TABLE"],
        "updated_at":        [pd.Timestamp("2026-04-22 10:00"), pd.Timestamp("2026-04-21 08:00")],
    })


def make_tables_df_with_missing_desc() -> pd.DataFrame:
    return pd.DataFrame({
        "full_name":         ["main.sales.orders", "main.sales.customers", "main.sales.products"],
        "catalog_name":      ["main", "main", "main"],
        "schema_name":       ["sales", "sales", "sales"],
        "table_name":        ["orders", "customers", "products"],
        "table_description": ["All customer orders", "", ""],
        "table_type":        ["TABLE", "TABLE", "TABLE"],
        "updated_at":        [pd.Timestamp("2026-04-22"), pd.Timestamp("2026-04-21"), pd.Timestamp("2026-04-20")],
    })


def make_columns_df() -> pd.DataFrame:
    return pd.DataFrame({
        "column_name": ["order_id", "customer_id"],
        "data_type":   ["BIGINT", "BIGINT"],
        "comment":     ["Primary key", ""],
    })


def make_health_col_stats() -> pd.DataFrame:
    return pd.DataFrame({"total": [10], "with_desc": [7]})


def make_health_schema_stats() -> pd.DataFrame:
    """Matches the shape returned by _get_table_health_stats after SQL push-down."""
    return pd.DataFrame({
        "schema_name": ["sales"],
        "total":       [3],
        "described":   [1],
    })


def make_health_undocumented_df() -> pd.DataFrame:
    """Matches the shape returned by _get_undocumented_priority."""
    return pd.DataFrame({
        "full_name":         ["main.sales.customers", "main.sales.products"],
        "table_name":        ["customers", "products"],
        "table_description": ["", ""],
    })


def empty_tables_df() -> pd.DataFrame:
    return pd.DataFrame(columns=[
        "full_name", "catalog_name", "schema_name", "table_name",
        "table_description", "table_type", "updated_at",
    ])


# ── App factory helpers ──────────────────────────────────────────────────────

def test_demo_handoff_replaces_existing_session_and_removes_code(monkeypatch):
    monkeypatch.setenv("DD_DEMO_HANDOFF_PORTAL_URL", "http://dd-portal:8000")
    monkeypatch.setattr(
        "src.demo.handoff.redeem_demo_handoff",
        lambda code, url: ("finance", "research_org.finance.encumbrances", ""),
    )
    app = authenticated_app()
    app.session_state["user_groups"] = ["mock_admin_group"]
    app.session_state["group_filter"] = "restricted_group"
    app.query_params["demo_handoff"] = "opaque-code"
    app.query_params["table"] = "research_org.hr.private_roster"
    app.run()
    assert not app.exception
    assert app.session_state["user_email"] == "finance.user@research-org.ca"
    assert "finance_group" in app.session_state["user_groups"]
    assert "mock_admin_group" not in app.session_state["user_groups"]
    assert "group_filter" not in app.session_state
    assert "demo_handoff" not in app.query_params
    assert app.query_params["table"] in ("research_org.finance.encumbrances", ["research_org.finance.encumbrances"])


def test_invalid_demo_handoff_clears_old_session(monkeypatch):
    monkeypatch.setenv("DD_DEMO_HANDOFF_PORTAL_URL", "http://dd-portal:8000")
    monkeypatch.setattr("src.demo.handoff.redeem_demo_handoff", lambda code, url: None)
    app = authenticated_app()
    app.query_params["demo_handoff"] = "opaque-code"
    app.query_params["mock_login"] = "true"
    app.query_params["mock_dept"] = "admin"
    app.run()
    assert not app.exception
    assert not app.session_state["authenticated"]
    assert app.warning
    assert "demo_handoff" not in app.query_params


def test_spent_demo_handoff_preserves_valid_portal_cookie_session(monkeypatch):
    import streamlit as st

    monkeypatch.setenv("DD_DEMO_HANDOFF_PORTAL_URL", "http://dd-portal:8000")
    monkeypatch.setattr("src.demo.handoff.redeem_demo_handoff", lambda code, url: None)
    monkeypatch.setattr("src.demo.handoff.resolve_demo_session", lambda sess, url: "finance")
    session_id = "demo-session-" + ("c" * 43)
    monkeypatch.setattr(type(st.context), "cookies", property(lambda _self: {"dd_portal_session": session_id}))

    app = AppTest.from_file(APP_PATH, default_timeout=15)
    app.query_params["demo_handoff"] = "spent-code"
    app.query_params["table"] = "research_org.finance.encumbrances"
    app.run()

    assert not app.exception
    assert not app.warning
    assert app.session_state["authenticated"] is True
    assert app.session_state["user_email"] == "finance.user@research-org.ca"
    assert app.session_state["_dd_demo_shared_session"] == session_id
    assert "demo_handoff" not in app.query_params
    assert app.query_params["table"] in ("research_org.finance.encumbrances", ["research_org.finance.encumbrances"])


def test_transient_portal_error_does_not_revoke_authenticated_demo_session(monkeypatch):
    import httpx
    import streamlit as st

    monkeypatch.setenv("ENABLE_MOCK_AUTH", "true")
    monkeypatch.setenv("ENVIRONMENT", "development")
    monkeypatch.setenv("DD_DEMO_HANDOFF_PORTAL_URL", "http://dd-portal:8000")
    monkeypatch.setenv("DD_DEMO_HANDOFF_SECRET", "s" * 48)
    session_id = "demo-session-" + ("d" * 43)
    monkeypatch.setattr(type(st.context), "cookies", property(lambda _self: {"dd_portal_session": session_id}))
    monkeypatch.setattr("httpx.post", lambda *a, **kw: (_ for _ in ()).throw(httpx.ConnectError("portal restart")))

    app = authenticated_app()
    app.session_state["_dd_demo_shared_session"] = session_id
    app.session_state["_dd_demo_session_verified_at"] = 0.0
    app.run()

    assert not app.exception
    assert app.session_state["authenticated"] is True
    assert "_dd_demo_session_verified_at" not in app.session_state


def test_dictionary_header_removes_system_theme_and_uses_delegated_wiring(monkeypatch):
    def header_app():
        from src.ui.header import render_header

        render_header(user_name="Alice", active_tab="search")

    at = AppTest.from_function(header_app).run()
    assert not at.exception
    btn_keys = {b.key for b in at.button if b.key}
    assert {"theme_btn_light", "theme_btn_dark"}.issubset(btn_keys)
    assert "theme_btn_system" not in btn_keys
    html_bodies = " ".join(getattr(el.proto, "body", "") for el in at.get("html"))
    assert 'data-theme-mode="system"' not in html_bodies
    assert 'data-theme-mode="light"' in html_bodies
    assert 'data-theme-mode="dark"' in html_bodies

    from src.ui.header import _inject_wiring_js
    captured = []
    monkeypatch.setattr("src.ui.header.st.html", lambda *a, **kw: None)
    monkeypatch.setattr("src.ui.header.components.html", lambda src, **kw: captured.append(src))
    _inject_wiring_js(["search"], theme_mode="light")
    assert captured
    assert "__ddHeaderDelegatedClick" in captured[0]
    assert "history.replaceState" in captured[0]
    assert "setTimeout(wire" not in captured[0]


def authenticated_app(tab: str | None = None, mock_login: bool = False) -> AppTest:
    """App with mock auth already completed, optionally on a specific tab."""
    at = AppTest.from_file(APP_PATH, default_timeout=15)
    at.session_state["authenticated"] = True
    at.session_state["user_groups"] = ["finance_dept_id", "all_employees_id"]
    at.session_state["user_name"] = "Finance User"
    at.session_state["bookmarks"] = set()
    at.session_state["col_bookmarks"] = set()
    at.session_state["recent_views"] = []
    at.session_state["_prefs_loaded"] = True
    if tab:
        at.query_params["tab"] = tab
    if mock_login:
        at.query_params["mock_login"] = "true"
    return at


def unauthenticated_app() -> AppTest:
    return AppTest.from_file(APP_PATH, default_timeout=15)


def _html(at: AppTest) -> str:
    """Combine markdown output for easier searching."""
    return " ".join(m.value for m in at.markdown)


# ═══════════════════════════════════════════════════════════════════════════════
# 1. Navigation & Routing
# ═══════════════════════════════════════════════════════════════════════════════

class TestNavigation:

    def test_default_tab_is_search(self):
        """When no ?tab= param is set, the search page must render."""
        sql_returns(make_tables_df())
        at = authenticated_app()
        at.run()
        html = _html(at)
        assert "§ Catalog search" in html

    def test_tab_catalog_renders_catalog_browser(self):
        """?tab=catalog must render the catalog browser page."""
        sql_returns(make_tables_df())
        at = authenticated_app(tab="catalog")
        at.run()
        html = _html(at)
        assert "Catalog" in html

    def test_tab_glossary_renders_glossary(self):
        """?tab=glossary must render the glossary page."""
        at = authenticated_app(tab="glossary")
        at.run()
        html = _html(at)
        assert "§ Business glossary" in html

    def test_tab_discovery_renders_discovery(self):
        """?tab=discovery must render the discovery page."""
        sql_returns(make_tables_df())
        at = authenticated_app(tab="discovery")
        at.run()
        html = _html(at)
        assert "Discovery" in html

    def test_tab_health_renders_health(self):
        """?tab=health must render the health dashboard page."""
        sql_returns(make_tables_df(), make_health_col_stats())
        at = authenticated_app(tab="health")
        at.run()
        html = _html(at)
        assert t("health.title") in html

    def test_active_tab_highlighted_in_header(self):
        """Switching to the catalog tab must render catalog page content."""
        sql_returns(make_tables_df())
        at = authenticated_app(tab="catalog")
        at.run()
        # Verify the catalog page rendered by checking for the help expander
        assert any(t("help.catalog_expander") in e.label for e in at.expander)

    def test_search_tab_not_visible_on_catalog(self):
        """When on catalog tab, the search hero must NOT render."""
        sql_returns(make_tables_df())
        at = authenticated_app(tab="catalog")
        at.run()
        html = _html(at)
        assert t("search.hero_title") not in html


# ═══════════════════════════════════════════════════════════════════════════════
# 2. Auth & Security
# ═══════════════════════════════════════════════════════════════════════════════

class TestAuthSecurity:

    def test_mock_login_disabled_when_mock_auth_off(self, monkeypatch):
        """?mock_login=true must NOT auto-authenticate when ENABLE_MOCK_AUTH is false."""
        monkeypatch.setenv("ENABLE_MOCK_AUTH", "false")
        monkeypatch.delenv("CLIENT_ID", raising=False)
        monkeypatch.delenv("TENANT_ID", raising=False)
        at = AppTest.from_file(APP_PATH, default_timeout=15)
        at.query_params["mock_login"] = "true"
        at.run()
        # Should not be authenticated — no mock auth, no real auth configured
        try:
            authenticated = at.session_state["authenticated"]
        except (KeyError, AttributeError):
            authenticated = False
        assert not authenticated

    def test_mock_login_disabled_in_production(self, monkeypatch):
        """?mock_login=true must NOT work when ENVIRONMENT is production."""
        monkeypatch.setenv("ENABLE_MOCK_AUTH", "true")
        monkeypatch.setenv("ENVIRONMENT", "production")
        at = AppTest.from_file(APP_PATH, default_timeout=15)
        at.query_params["mock_login"] = "true"
        at.run()
        try:
            authenticated = at.session_state["authenticated"]
        except (KeyError, AttributeError):
            authenticated = False
        assert not authenticated

    def test_mock_login_works_in_dev(self, monkeypatch):
        """?mock_login=true must auto-authenticate in dev mode."""
        monkeypatch.setenv("ENABLE_MOCK_AUTH", "true")
        monkeypatch.setenv("ENVIRONMENT", "development")
        sql_returns(make_tables_df())
        at = AppTest.from_file(APP_PATH, default_timeout=15)
        at.query_params["mock_login"] = "true"
        at.run()
        assert at.session_state["authenticated"] is True
        assert "finance_group" in at.session_state["user_groups"]
        assert at.session_state["user_name"] == "Finance Analyst"

    def test_auth_persists_across_tab_navigation(self):
        """After login, switching tabs via query params must NOT require re-auth.

        This is the core "no full page refresh needed" UX requirement.
        The mock_login=true param in nav links ensures auth persists.
        """
        sql_returns(make_tables_df())
        # Start on search, then switch to catalog
        at = authenticated_app(tab="search", mock_login=True)
        at.run()
        assert at.session_state["authenticated"] is True

        # Simulate clicking the Catalog nav link
        at.query_params["tab"] = "catalog"
        at.query_params["mock_login"] = "true"
        sql_returns(make_tables_df())
        at.run()

        # Must still be authenticated and rendering catalog content
        assert at.session_state["authenticated"] is True
        html = _html(at)
        assert "Catalog" in html

    def test_permission_filtering_catalog_tab(self, monkeypatch):
        """Catalog browser uses authenticated groups and both permission caches."""
        monkeypatch.setenv("DEMO_DATA", "false")
        sql_returns(make_tables_df())
        at = authenticated_app(tab="catalog")
        at.session_state["group_filter"] = "SELECT_ALL_USERS"
        at.run()
        cursor = get_db_cursor()
        query, params = next(call.args for call in cursor.execute.call_args_list if "visible_tables" in call.args[0])
        assert ".namespace_permissions_cache" in query
        assert ".permissions_cache" in query
        assert set(params.values()) == {"finance_dept_id", "all_employees_id"}

    def test_permission_filtering_health_tab(self, monkeypatch):
        """Health tab must pass user groups to get_authorized_tables."""
        monkeypatch.setenv("DEMO_DATA", "false")
        sql_returns(make_tables_df(), make_health_col_stats())
        at = authenticated_app(tab="health")
        at.run()
        cursor = get_db_cursor()
        executed = [call[0][0] for call in cursor.execute.call_args_list]
        assert any("permissions_cache" in q for q in executed), \
            "Health tab must query with permission filtering"

    def test_catalog_error_shows_generic_message(self, monkeypatch):
        """DB errors in catalog tab must show generic message, not raw exception."""
        monkeypatch.setenv("DEMO_DATA", "false")
        cursor = get_db_cursor()
        cursor.reset_mock()
        cursor.execute.side_effect = Exception("SECRET_INTERNAL_ERROR")
        at = authenticated_app(tab="catalog")
        at.run()
        html = _html(at)
        all_text = html + " ".join(e.value for e in at.error)
        assert "SECRET_INTERNAL_ERROR" not in all_text
        assert any("Could not load" in e.value for e in at.error)

    def test_html_injection_in_table_description(self):
        """Malicious HTML in table descriptions must be escaped."""
        xss_df = make_tables_df().copy()
        xss_df.loc[0, "table_description"] = '<script>alert("xss")</script>'
        sql_returns(xss_df)
        at = authenticated_app(tab="catalog")
        at.run()
        html = _html(at)
        assert "<script>" not in html


# ═══════════════════════════════════════════════════════════════════════════════
# 3. New Page Functionality
# ═══════════════════════════════════════════════════════════════════════════════

class TestCatalogBrowser:

    def test_catalog_renders_tree_structure(self, monkeypatch):
        """Catalog browser must render expanders for catalog hierarchy."""
        monkeypatch.setenv("DEMO_DATA", "false")
        sql_returns(make_tables_df())
        at = authenticated_app(tab="catalog")
        at.run()
        assert len(at.expander) >= 1, "Expected at least one catalog expander"

    def test_catalog_empty_state(self, monkeypatch):
        """Catalog browser must handle empty results gracefully."""
        monkeypatch.setenv("DEMO_DATA", "false")
        sql_returns(empty_tables_df())
        at = authenticated_app(tab="catalog")
        at.run()
        assert any("No catalogs" in m.value for m in at.markdown)

    def test_catalog_shows_table_buttons(self, monkeypatch):
        """Each table in the catalog tree must have a clickable button."""
        monkeypatch.setenv("DEMO_DATA", "false")
        sql_returns(make_tables_df())
        at = authenticated_app(tab="catalog")
        at.run()
        table_buttons = [b for b in at.button if "orders" in b.label or "customers" in b.label]
        assert len(table_buttons) >= 1, "Expected table buttons in catalog tree"


class TestGlossary:

    def test_glossary_renders_term_details(self):
        """Glossary must render term definitions from demo data."""
        at = authenticated_app(tab="glossary")
        at.run()
        html = _html(at)
        # The glossary has a selectbox with terms, and the first term should render
        assert "§ Business glossary" in html

    def test_glossary_shows_selectbox(self):
        """Glossary must show a term selection selectbox."""
        at = authenticated_app(tab="glossary")
        at.run()
        assert len(at.selectbox) >= 1, "Expected term selectbox in glossary"

    def test_glossary_renders_steward_info(self):
        """Glossary term detail must show stewardship information."""
        at = authenticated_app(tab="glossary")
        at.run()
        # Because we added index=None to the selectbox, no term is selected by default,
        # so the stewardship section is not rendered initially. We need to select a term first.
        at.selectbox(key="glossary_search").select("Active User")
        at.run()
        html = _html(at)
        assert "Stewardship" in html or "stewardship" in html.lower()


class TestDiscovery:

    def test_discovery_shows_recent_tables(self, monkeypatch):
        """Discovery tab must show recently updated tables."""
        monkeypatch.setenv("DEMO_DATA", "false")
        sql_returns(make_tables_df())
        at = authenticated_app(tab="discovery")
        at.run()
        html = _html(at)
        # The tables should be rendered with their names
        assert "orders" in html or "customers" in html

    def test_discovery_sorts_by_updated_at(self, monkeypatch):
        """Discovery tab must show most recently updated tables first."""
        monkeypatch.setenv("DEMO_DATA", "false")
        sql_returns(make_tables_df())
        at = authenticated_app(tab="discovery")
        at.run()
        html = _html(at)
        # "orders" was updated 2026-04-22, "customers" 2026-04-21
        # orders should appear before customers
        orders_pos = html.find("orders")
        customers_pos = html.find("customers")
        if orders_pos >= 0 and customers_pos >= 0:
            assert orders_pos < customers_pos, \
                "Orders (more recent) must appear before customers in discovery feed"

    def test_discovery_empty_state(self, monkeypatch):
        """Discovery must handle empty results gracefully."""
        monkeypatch.setenv("DEMO_DATA", "false")
        sql_returns(empty_tables_df())
        at = authenticated_app(tab="discovery")
        at.run()
        info_text = " ".join(i.value for i in at.info)
        assert "No recent updates" in info_text or "Highlights" in info_text


class TestHealthDashboard:

    def test_health_renders_coverage_metrics(self, monkeypatch):
        """Health dashboard must show table coverage percentage."""
        monkeypatch.setenv("DEMO_DATA", "false")
        sql_returns(make_health_schema_stats(), make_health_col_stats(), make_health_undocumented_df())
        at = authenticated_app(tab="health")
        at.run()
        html = _html(at)
        assert "Table coverage" in html

    def test_health_coverage_calculation(self, monkeypatch):
        """Health dashboard must correctly calculate coverage %.

        make_health_schema_stats has total=3, described=1 → 33%.
        """
        monkeypatch.setenv("DEMO_DATA", "false")
        sql_returns(make_health_schema_stats(), make_health_col_stats(), make_health_undocumented_df())
        at = authenticated_app(tab="health")
        at.run()
        html = _html(at)
        assert "33%" in html, "Expected 33% table coverage (1 of 3 described)"

    def test_health_empty_state(self, monkeypatch):
        """Health dashboard must handle empty data gracefully."""
        monkeypatch.setenv("DEMO_DATA", "false")
        sql_returns(empty_tables_df())
        at = authenticated_app(tab="health")
        at.run()
        assert any("No accessible data to audit." in md.value for md in at.markdown)

    def test_health_shows_priority_actions(self, monkeypatch):
        """Health dashboard must list undocumented tables as priority actions."""
        monkeypatch.setenv("DEMO_DATA", "false")
        sql_returns(make_health_schema_stats(), make_health_col_stats(), make_health_undocumented_df())
        at = authenticated_app(tab="health")
        at.run()
        html = _html(at)
        assert "§ Priority Actions" in html

    def test_health_click_priority_action_reruns(self, monkeypatch):
        """Clicking a priority action must set overrides and switch to search tab."""
        monkeypatch.setenv("DEMO_DATA", "false")
        stats = (make_health_schema_stats(), make_health_col_stats(), make_health_undocumented_df())
        sql_returns(*stats, *stats)
        at = authenticated_app(tab="health")
        at.run()

        # Click the first undocumented table button (customers)
        at.button(key="health_fix_main.sales.customers").click().run()

        # Verify navigation to the search tab
        assert at.query_params["tab"] in ("search", ["search"])

    def test_health_exception_shows_generic_error(self, monkeypatch):
        """When an exception occurs during query execution in render_health,
        the UI must show a generic message."""
        monkeypatch.setenv("DEMO_DATA", "false")
        get_db_cursor().execute.side_effect = RuntimeError("restricted_schema")
        at = authenticated_app(tab="health")
        at.run()

        assert any("Could not load health metrics." in msg.value for msg in at.error)
        assert all("restricted_schema" not in msg.value for msg in at.error)

    def test_health_excludes_global_search_terms(self, monkeypatch):
        """Search terms can name schemas outside an app admin's catalog grants."""
        monkeypatch.setenv("DEMO_DATA", "false")
        monkeypatch.setenv("ADMIN_GROUPS", "finance_dept_id")
        sql_returns(make_health_schema_stats(), make_health_col_stats(), make_health_undocumented_df())

        with patch("src.analytics.get_zero_result_alerts") as alerts:
            at = authenticated_app(tab="health").run()
            assert not at.error and not at.exception
            assert any(button.key == "nav_admin" for button in at.button)
            alerts.assert_not_called()



# ═══════════════════════════════════════════════════════════════════════════════
# 4. Backend Sync — object_tags
# ═══════════════════════════════════════════════════════════════════════════════

class TestSyncObjectTags:

    @pytest.fixture(autouse=True)
    def setup_mocks(self):
        mock_modules = {
            "databricks": __import__("unittest.mock", fromlist=["MagicMock"]).MagicMock(),
            "databricks.sdk": __import__("unittest.mock", fromlist=["MagicMock"]).MagicMock(),
            "databricks.sql": __import__("unittest.mock", fromlist=["MagicMock"]).MagicMock(),
            "dotenv": __import__("unittest.mock", fromlist=["MagicMock"]).MagicMock(),
        }
        with patch.dict("sys.modules", mock_modules):
            yield

    def test_setup_creates_object_tags_table(self):
        """setup_cache_tables must create the object_tags table."""
        from unittest.mock import MagicMock
        mock_conn = MagicMock()
        mock_cursor = MagicMock()

        with patch("scripts.sync_metadata.get_sql_connection") as mock_get_conn:
            mock_get_conn.return_value.__enter__.return_value = mock_conn
            mock_conn.cursor.return_value.__enter__.return_value = mock_cursor

            from scripts.sync_metadata import setup_cache_tables
            setup_cache_tables()

            all_sql = " ".join(call[0][0] for call in mock_cursor.execute.call_args_list)
            assert "object_tags" in all_sql, "setup_cache_tables must create object_tags table"

    def test_sync_extracts_catalog_tags(self):
        """sync() must extract tags from catalog properties."""
        from unittest.mock import MagicMock

        with patch("scripts.sync_metadata.WorkspaceClient") as mock_wc, \
             patch("scripts.sync_metadata.get_sql_connection") as mock_get_conn:

            mock_conn = MagicMock()
            mock_cursor = MagicMock()
            mock_get_conn.return_value.__enter__.return_value = mock_conn
            mock_conn.cursor.return_value.__enter__.return_value = mock_cursor

            mock_w = MagicMock()
            mock_wc.return_value = mock_w

            # Catalog with properties (tags)
            mock_catalog = MagicMock()
            mock_catalog.name = "my_catalog"
            mock_catalog.properties = {"env": "production", "team": "data-eng"}
            mock_w.catalogs.list.return_value = [mock_catalog]

            mock_schema = MagicMock()
            mock_schema.name = "my_schema"
            mock_schema.properties = None
            mock_w.schemas.list.return_value = [mock_schema]
            mock_w.tables.list.return_value = []
            mock_w.grants.get.return_value = None

            from scripts.sync_metadata import sync
            sync()

            # Check that object_tags was truncated
            execute_calls = [call[0][0] for call in mock_cursor.execute.call_args_list]
            assert any("TRUNCATE" in q and "object_tags" in q for q in execute_calls), \
                "sync must TRUNCATE object_tags before reload"

            # Check that tags were inserted via executemany
            executemany_calls = mock_cursor.executemany.call_args_list
            tags_inserts = [c for c in executemany_calls if "object_tags" in c[0][0]]
            assert len(tags_inserts) >= 1, "sync must INSERT tags into object_tags"

            # Verify the tag data
            tag_rows = tags_inserts[0][0][1]
            tag_keys = [r["tag_key"] for r in tag_rows]
            assert "env" in tag_keys
            assert "team" in tag_keys


# ═══════════════════════════════════════════════════════════════════════════════
# Redirect-loop hardening
# ═══════════════════════════════════════════════════════════════════════════════

class TestAuthHardening:
    """Verifies the three redirect-loop failure modes are handled correctly."""

    def test_stale_code_cleared_on_state_mismatch(self, monkeypatch):
        """?code= must be wiped from URL on state mismatch so no retry loop occurs."""
        monkeypatch.setenv("ENABLE_MOCK_AUTH", "false")
        at = AppTest.from_file(APP_PATH, default_timeout=15)
        # Simulate Entra redirect with a code but no matching state in session
        at.query_params["code"]  = "stale_code_xyz"
        at.query_params["state"] = "wrong_state"
        with patch("src.auth.get_msal_app", return_value=_make_mock_msal()):
            at.run()
        # URL must be cleared — no ?code= remaining after mismatch
        assert "code" not in at.query_params
        # An error must be shown
        assert any("Sign-in failed" in (e.value or "") for e in at.error)

    def test_stale_code_cleared_on_token_failure(self, monkeypatch):
        """?code= must be wiped even when acquire_token_by_authorization_code fails."""
        monkeypatch.setenv("ENABLE_MOCK_AUTH", "false")
        monkeypatch.setenv("CLIENT_ID", "test-client")
        monkeypatch.setenv("TENANT_ID", "test-tenant")
        monkeypatch.setenv("CLIENT_SECRET", "test-secret")
        at = AppTest.from_file(APP_PATH, default_timeout=15)
        at.session_state["oauth_state"] = "good_state"
        at.session_state["oauth_nonce"] = "good_nonce"
        at.query_params["code"]  = "bad_code"
        at.query_params["state"] = "good_state"
        mock_app = _make_mock_msal(token_result={
            "error": "invalid_grant",
            "error_description": "AADSTS70008: Code expired.",
        })
        with patch("src.auth.get_msal_app", return_value=mock_app):
            at.run()
        assert "code" not in at.query_params
        assert any("Sign-in failed" in (e.value or "") for e in at.error)

    def test_fresh_token_skips_reauth(self, monkeypatch):
        """A session with a fresh token must pass check_auth without calling MSAL."""
        monkeypatch.setenv("ENABLE_MOCK_AUTH", "false")
        sql_returns(make_tables_df())
        at = AppTest.from_file(APP_PATH, default_timeout=15)
        import time
        at.session_state["auth_token"]       = {"access_token": "valid_token"}
        at.session_state["token_expires_at"] = time.time() + 3600
        at.session_state["authenticated"]    = True
        at.session_state["user_groups"]      = ["SELECT_ALL_USERS"]
        at.session_state["user_name"]        = "Test User"
        at.session_state["user_email"]       = "test@example.com"
        at.session_state["bookmarks"]        = set()
        at.session_state["col_bookmarks"]    = set()
        at.session_state["recent_views"]     = []
        # get_msal_app must NOT be called for a fresh token — if it is, the
        # test fails immediately (raises) so we know the early-return broke.
        def _should_not_be_called():
            raise AssertionError("get_msal_app() was called despite a fresh token")
        with patch("src.auth.get_msal_app", side_effect=_should_not_be_called):
            at.run()
        assert not at.exception, f"Exception: {at.exception}"
        assert at.session_state["authenticated"] is True

    def test_expired_token_triggers_silent_refresh(self, monkeypatch):
        """An expired token must attempt acquire_token_silent before clearing session."""
        monkeypatch.setenv("ENABLE_MOCK_AUTH", "false")
        sql_returns(make_tables_df())
        at = AppTest.from_file(APP_PATH, default_timeout=15)
        import time
        at.session_state["auth_token"]       = {"access_token": "expired_token"}
        at.session_state["token_expires_at"] = time.time() - 10  # already expired
        at.session_state["authenticated"]    = True
        at.session_state["user_groups"]      = ["SELECT_ALL_USERS"]
        at.session_state["user_name"]        = "Test User"
        at.session_state["user_email"]       = "test@example.com"
        at.session_state["bookmarks"]        = set()
        at.session_state["col_bookmarks"]    = set()
        at.session_state["recent_views"]     = []
        mock_app = _make_mock_msal(
            accounts=[{"username": "test@example.com"}],
            silent_result={"access_token": "refreshed_token", "expires_in": 3600},
        )
        with patch("src.auth.get_msal_app", return_value=mock_app):
            at.run()
        assert not at.exception, f"Exception: {at.exception}"
        mock_app.acquire_token_silent.assert_called_once()

    def test_sign_out_renders_control_and_clears_session(self, monkeypatch):
        """Signed-in header renders a sign-out control and resets mock session state on click."""
        monkeypatch.setenv("ENABLE_MOCK_AUTH", "true")
        monkeypatch.setenv("ENVIRONMENT", "development")
        monkeypatch.setenv("DEMO_DATA", "true")
        sql_returns(make_tables_df())

        at = authenticated_app(tab="search", mock_login=True)
        at.session_state["user_email"] = "finance.user@research-org.ca"
        at.session_state["group_filter"] = "finance_group"
        at.session_state["_dd_sticky_nav"] = "main.sales.orders"
        at.run()

        assert not at.exception, f"Exception: {at.exception}"
        signout_btn = next((b for b in at.button if b.key == "nav_sign_out"), None)
        assert signout_btn is not None
        html_bodies = [
            getattr(el.proto, "body", "")
            for el in getattr(at, "main", [])
            if type(el).__name__ in ("Html", "UnknownElement") and getattr(el, "type", "") == "html"
        ]
        assert any("dd-nav-signout" in body and t("nav.sign_out") in body for body in html_bodies)

        signout_btn.click().run()

        assert not at.exception, f"Exception: {at.exception}"
        assert not at.session_state["authenticated"]
        assert "user_groups" not in at.session_state
        assert "user_name" not in at.session_state
        assert "user_email" not in at.session_state
        assert "mock_login" not in at.query_params
        assert len(at.selectbox) > 0  # Mock department selector is back on sign-in screen
