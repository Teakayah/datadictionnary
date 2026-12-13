"""Security tests for Data Preview privilege checks and live preview gating."""

from __future__ import annotations

import json
import logging
from unittest.mock import MagicMock, patch

import duckdb
import pandas as pd
from streamlit.testing.v1 import AppTest

from src.db.duckdb_adapter import _to_duckdb_sql
from src.db.queries import get_select_authorized_table_names

with open("locale/en.json", encoding="utf-8") as _f:
    EN_LOCALE = json.load(_f)


def test_select_authorized_tables_filters_browse_and_allows_select(monkeypatch):
    """BROWSE-only grants must NEVER unlock SELECT-authorized table names."""
    with duckdb.connect() as con:
        con.execute("ATTACH ':memory:' AS data_governance")
        con.execute("CREATE SCHEMA data_governance.dictionary_cache")
        con.execute(
            """
            CREATE TABLE data_governance.dictionary_cache.permissions_cache AS
            SELECT * FROM (VALUES
                ('main.fin.browse_only', 'finance_group', 'BROWSE'),
                ('main.fin.select_ok', 'finance_group', 'select'),
                ('main.fin.all_priv_space', 'finance_group', 'ALL PRIVILEGES'),
                ('main.fin.all_priv_underscore', 'finance_group', 'all_privileges'),
                ('main.pub.public_select', 'SELECT_ALL_USERS', 'SELECT'),
                ('main.pub.public_browse', 'SELECT_ALL_USERS', 'BROWSE'),
                ('main.hr.other_group_select', 'hr_group', 'SELECT')
            ) AS p(table_full_name, principal, privilege)
            """
        )

        def query(sql, params):
            return con.execute(*_to_duckdb_sql(sql, params)).fetchdf()

        monkeypatch.setenv("DEMO_DATA", "false")
        monkeypatch.setattr("src.db.queries._duckdb_available", lambda: True)
        monkeypatch.setattr("src.db.queries._run_duckdb_query", query)
        get_select_authorized_table_names.clear()
        try:
            allowed = get_select_authorized_table_names(("finance_group",))
            assert allowed == {
                "main.fin.select_ok",
                "main.fin.all_priv_space",
                "main.fin.all_priv_underscore",
                "main.pub.public_select",
            }
            assert "main.fin.browse_only" not in allowed
            assert "main.pub.public_browse" not in allowed
            assert "main.hr.other_group_select" not in allowed
        finally:
            get_select_authorized_table_names.clear()


def test_select_authorized_tables_python_defense_in_depth(monkeypatch):
    """Even if a backend returns BROWSE rows, Python filter strips non-SELECT privileges."""
    monkeypatch.setenv("DEMO_DATA", "false")
    mock_df = pd.DataFrame([
        {"table_full_name": "main.fin.browse_only", "privilege": "BROWSE"},
        {"table_full_name": "main.fin.select_ok", "privilege": "SELECT"},
    ])
    get_select_authorized_table_names.clear()
    try:
        with patch("src.db.queries.run_query", return_value=mock_df):
            allowed = get_select_authorized_table_names(("finance_group",))
            assert allowed == {"main.fin.select_ok"}
    finally:
        get_select_authorized_table_names.clear()


def test_select_authorized_tables_demo_mode(monkeypatch):
    monkeypatch.setenv("DEMO_DATA", "true")
    demo_grants = {
        "main.fin.browse_only": pd.DataFrame({"principal": ["finance_group"], "privilege": ["BROWSE"]}),
        "main.fin.select_ok": pd.DataFrame({"principal": ["finance_group"], "privilege": ["SELECT"]}),
    }
    get_select_authorized_table_names.clear()
    try:
        with patch("src.db.queries._DEMO_GRANTS", demo_grants):
            allowed = get_select_authorized_table_names(("finance_group",))
            assert allowed == {"main.fin.select_ok"}
    finally:
        get_select_authorized_table_names.clear()


def test_render_data_sample_blocks_browse_only_table(monkeypatch):
    """Table in metadata-authorized set with only BROWSE privilege is denied preview."""
    monkeypatch.setenv("DEMO_DATA", "true")

    def app():
        import streamlit as st
        from src.ui.cards.detail import render_data_sample

        st.session_state["user_groups"] = ["finance_group"]
        render_data_sample("main.fin.browse_only")

    with patch("src.ui.cards.detail.get_select_authorized_table_names", return_value={"main.fin.select_ok"}):
        at = AppTest.from_function(app).run()

    assert not at.exception
    assert len(at.dataframe) == 0
    assert at.error[0].value == EN_LOCALE["detail"]["unauthorized"]


def test_generated_demo_preview_shows_the_selected_table_only_to_select_personas(tmp_path, monkeypatch):
    path = tmp_path / "generated-catalog.duckdb"
    with duckdb.connect(str(path)) as conn:
        conn.execute(
            """
            CREATE SCHEMA dictionary_cache;
            CREATE SCHEMA finance;
            CREATE TABLE finance.encumbrances AS SELECT range AS encumbrance_id FROM range(120);
            CREATE TABLE dictionary_cache.tables_metadata AS
            SELECT 'research_org.finance.encumbrances' AS full_name, 'finance' AS schema_name,
                   'encumbrances' AS table_name;
            CREATE TABLE dictionary_cache.permissions_cache AS
            SELECT 'research_org.finance.encumbrances' AS table_full_name, *
            FROM (VALUES ('finance_group', 'SELECT'), ('hr_group', 'BROWSE')) AS grants(principal, privilege);
            """
        )

    monkeypatch.setenv("ENVIRONMENT", "development")
    monkeypatch.setenv("ENABLE_MOCK_AUTH", "true")
    monkeypatch.setenv("DEMO_DATA", "false")
    monkeypatch.setenv("DEMO_PREVIEW_CATALOG_PATH", str(path))

    def app(persona, group_filter=None):
        import streamlit as st

        from src.auth import apply_demo_persona
        from src.ui.cards.detail import render_data_sample

        apply_demo_persona(persona)
        if group_filter:
            st.session_state["group_filter"] = group_filter
        render_data_sample("research_org.finance.encumbrances")

    finance = AppTest.from_function(app, args=("finance",)).run()
    assert not finance.exception
    assert not finance.error
    assert list(finance.dataframe[0].value.columns) == ["encumbrance_id"]
    assert len(finance.dataframe[0].value) == 100

    for group_filter in (None, "finance_group"):
        hr = AppTest.from_function(app, args=("hr", group_filter)).run()
        assert not hr.exception
        assert not hr.dataframe
        assert hr.error[0].value == EN_LOCALE["detail"]["unauthorized"]

    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.setenv("ENABLE_MOCK_AUTH", "false")
    with patch("src.ui.cards.detail.get_select_authorized_table_names", return_value={
        "research_org.finance.encumbrances"
    }), patch("src.ui.cards.detail.get_generated_demo_preview") as demo_fetch:
        production = AppTest.from_function(app, args=("finance",)).run()
    demo_fetch.assert_not_called()
    assert not production.dataframe
    assert production.info[0].value == EN_LOCALE["detail"]["preview_disabled"]


def test_render_data_sample_prod_never_executes_raw_sql_when_disabled(monkeypatch):
    """In non-demo mode with ENABLE_LIVE_DATA_PREVIEW=false, preview is gated cleanly."""
    monkeypatch.setenv("DEMO_DATA", "false")
    monkeypatch.setenv("ENABLE_LIVE_DATA_PREVIEW", "false")

    def app():
        import streamlit as st
        from src.ui.cards.detail import render_data_sample

        st.session_state["user_groups"] = ["finance_group"]
        st.session_state["auth_token"] = {"access_token": "secret-user-token"}
        render_data_sample("main.fin.select_ok")

    with patch("src.ui.cards.detail.get_select_authorized_table_names", return_value={"main.fin.select_ok"}), \
         patch("src.ui.cards.detail.httpx.post") as mock_post:
        at = AppTest.from_function(app).run()

    mock_post.assert_not_called()
    assert len(at.dataframe) == 0
    assert at.info[0].value == EN_LOCALE["detail"]["preview_disabled"]


def test_render_data_sample_prod_forwards_caller_token_without_logging_secrets(monkeypatch, caplog):
    """Live preview forwards delegated token to Table Data API and never logs tokens or row values."""
    monkeypatch.setenv("DEMO_DATA", "false")
    monkeypatch.setenv("ENABLE_LIVE_DATA_PREVIEW", "true")
    monkeypatch.setenv("TABLE_DATA_API_URL", "https://table-data.internal")

    secret_token = "eyJ_SUPER_SECRET_DELEGATED_TOKEN"
    secret_row_val = "CONFIDENTIAL_ROW_VALUE_999"

    def app():
        import streamlit as st
        from src.ui.cards.detail import render_data_sample

        st.session_state["user_groups"] = ["finance_group"]
        st.session_state["auth_token"] = {"access_token": "eyJ_SUPER_SECRET_DELEGATED_TOKEN"}
        render_data_sample("main.fin.select_ok")

    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = {"rows": [{"customer_name": secret_row_val}]}

    with caplog.at_level(logging.DEBUG), \
         patch("src.ui.cards.detail.get_select_authorized_table_names", return_value={"main.fin.select_ok"}), \
         patch("src.ui.cards.detail.httpx.post", return_value=mock_resp) as mock_post:
        at = AppTest.from_function(app).run()

    mock_post.assert_called_once_with(
        "https://table-data.internal/api/v1/tables/main/fin/select_ok/query",
        json={"page_size": 100},
        headers={
            "Authorization": f"Bearer {secret_token}",
            "Accept": "application/json",
        },
        timeout=10,
        trust_env=False,
    )
    assert len(at.dataframe) == 1
    log_blob = "\n".join(r.getMessage() for r in caplog.records)
    assert secret_token not in log_blob
    assert secret_row_val not in log_blob


def test_render_data_sample_prod_403_returns_unauthorized(monkeypatch):
    monkeypatch.setenv("DEMO_DATA", "false")
    monkeypatch.setenv("ENABLE_LIVE_DATA_PREVIEW", "true")
    monkeypatch.setenv("TABLE_DATA_API_URL", "https://table-data.internal")

    def app():
        import streamlit as st
        from src.ui.cards.detail import render_data_sample

        st.session_state["user_groups"] = ["finance_group"]
        st.session_state["auth_token"] = {"access_token": "tok"}
        render_data_sample("main.fin.select_ok")

    mock_resp = MagicMock()
    mock_resp.status_code = 403

    with patch("src.ui.cards.detail.get_select_authorized_table_names", return_value={"main.fin.select_ok"}), \
         patch("src.ui.cards.detail.httpx.post", return_value=mock_resp):
        at = AppTest.from_function(app).run()

    assert len(at.dataframe) == 0
    assert at.error[0].value == EN_LOCALE["detail"]["unauthorized"]


def test_render_data_sample_blocks_http_table_data_api_in_production(monkeypatch):
    """Non-development environments must refuse plain http:// TABLE_DATA_API_URL."""
    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.setenv("DEMO_DATA", "false")
    monkeypatch.setenv("ENABLE_LIVE_DATA_PREVIEW", "true")
    monkeypatch.setenv("TABLE_DATA_API_URL", "http://table-data.internal")

    def app():
        import streamlit as st
        from src.ui.cards.detail import render_data_sample

        st.session_state["user_groups"] = ["finance_group"]
        st.session_state["auth_token"] = {"access_token": "tok"}
        render_data_sample("main.fin.select_ok")

    with patch("src.ui.cards.detail.get_select_authorized_table_names", return_value={"main.fin.select_ok"}), \
         patch("src.ui.cards.detail.httpx.post") as mock_post:
        at = AppTest.from_function(app).run()

    mock_post.assert_not_called()
    assert len(at.dataframe) == 0
    assert at.error[0].value == EN_LOCALE["detail"]["preview_error"]
