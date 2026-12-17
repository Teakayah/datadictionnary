import pandas as pd
from unittest.mock import patch
from streamlit.testing.v1 import AppTest

# We must wrap the function to be tested and import inside the function scope
# because AppTest.from_function executes the script in an isolated context
# that does not inherit the global namespace.
def _render_catalog_wrapper(*args, **kwargs):
    # Ensure streamlit is imported in the isolated context
    from src.pages.catalog import render_catalog_browser

    render_catalog_browser(*args, **kwargs)


def test_catalog_requires_catalog_schema_and_table_grants(monkeypatch):
    import duckdb
    from src.db.duckdb_adapter import _to_duckdb_sql

    with duckdb.connect() as db:
        db.execute("ATTACH ':memory:' AS data_governance")
        db.execute("CREATE SCHEMA data_governance.dictionary_cache")
        db.execute("""CREATE TABLE data_governance.dictionary_cache.tables_metadata AS
            SELECT *, 'MANAGED' AS table_type, current_timestamp AS updated_at, '' AS comment
            FROM (VALUES
                ('main.finance.ledger', 'main', 'finance', 'ledger'),
                ('main.finance.payroll', 'main', 'finance', 'payroll'),
                ('main.hr.public_roster', 'main', 'hr', 'public_roster'),
                ('other.finance.public_report', 'other', 'finance', 'public_report')
            ) AS t(full_name, catalog_name, schema_name, table_name)
        """)
        db.execute("""CREATE TABLE data_governance.dictionary_cache.permissions_cache AS
            SELECT * FROM (VALUES
                ('main.finance.ledger', 'finance_group'),
                ('main.finance.payroll', 'hr_group'),
                ('main.hr.public_roster', 'SELECT_ALL_USERS'),
                ('other.finance.public_report', 'SELECT_ALL_USERS')
            ) AS t(table_full_name, principal)
        """)
        db.execute("""CREATE TABLE data_governance.dictionary_cache.namespace_permissions_cache AS
            SELECT * FROM (VALUES
                ('main', NULL, 'main_users', 'USE CATALOG'),
                ('main', 'finance', 'finance_group', 'USE SCHEMA'),
                ('main', 'hr', 'hr_group', 'USE SCHEMA'),
                ('other', 'finance', 'finance_group', 'USE SCHEMA')
            ) AS t(catalog_name, schema_name, principal, privilege)
        """)
        db.execute("""CREATE TABLE data_governance.dictionary_cache.data_quality_cache (
            table_full_name VARCHAR, dq_score VARCHAR, last_run_status VARCHAR
        )""")
        db.execute("""CREATE TABLE data_governance.dictionary_cache.table_metadata_overrides (
            table_full_name VARCHAR, description VARCHAR
        )""")

        def run_sql(sql, params, *, cache=True):
            assert not cache
            return db.execute(*_to_duckdb_sql(sql, params)).fetchdf()

        monkeypatch.setenv("DEMO_DATA", "false")
        monkeypatch.setattr("src.db.queries._base_run_query", run_sql)

        finance = AppTest.from_function(_render_catalog_wrapper, args=(("main_users", "finance_group"),)).run()
        assert not finance.exception and not finance.error
        assert [button.key for button in finance.button] == ["tree_main.finance.ledger"]
        assert [expander.label for expander in finance.expander if expander.label == "main"] == ["main"]

        hr = AppTest.from_function(_render_catalog_wrapper, args=(("main_users", "hr_group"),)).run()
        assert not hr.exception and not hr.error
        assert [button.key for button in hr.button] == ["tree_main.hr.public_roster"]

        db.execute("DELETE FROM data_governance.dictionary_cache.namespace_permissions_cache WHERE principal = 'finance_group'")
        finance.run()
        assert not finance.error and not finance.button
        assert any("No catalogs accessible." in message.value for message in finance.markdown)

        db.execute("DROP TABLE data_governance.dictionary_cache.namespace_permissions_cache")
        hr.run()
        assert not hr.button
        assert [error.value for error in hr.error] == ["Could not load catalog hierarchy."]


def test_catalog_demo_fixtures_are_permission_filtered(monkeypatch):
    monkeypatch.setenv("DEMO_DATA", "true")
    finance = AppTest.from_function(_render_catalog_wrapper, args=(("finance_group",),)).run()
    assert not finance.exception and not finance.error
    assert {button.key for button in finance.button} == {
        "tree_main.analytics.customers",
        "tree_main.analytics.orders",
        "tree_main.analytics.transactions",
    }


@patch("src.pages.catalog.get_catalog_browser_tables")
def test_catalog_browser_normal(mock_get_tables):
    # Arrange
    df = pd.DataFrame({
        "catalog_name": ["main", "main", "analytics"],
        "schema_name": ["public", "internal", "public"],
        "table_name": ["users", "settings", "events"],
        "dq_score": ["A", "B", "C"]
    })
    mock_get_tables.return_value = df

    # Act
    at = AppTest.from_function(_render_catalog_wrapper, args=(("admin",),))
    at.run()

    # Assert
    assert not at.exception
    # Check expanders for catalogs
    expander_labels = [e.label for e in at.expander]
    assert "main" in expander_labels
    assert "analytics" in expander_labels

    # Check buttons for tables
    button_labels = [b.label for b in at.button]
    assert "users" in button_labels
    assert "settings" in button_labels
    assert "events" in button_labels

    at.text_input(key="dd_catalog_filter").set_value("MAIN.internal").run()
    assert [button.label for button in at.button] == ["settings"]

    at.text_input(key="dd_catalog_filter").set_value(".*").run()
    assert not at.button
    assert any("No tables match this filter." in message.value for message in at.markdown)

@patch("src.pages.catalog.get_catalog_browser_tables")
def test_catalog_browser_empty(mock_get_tables):
    # Arrange: empty dataframe
    mock_get_tables.return_value = pd.DataFrame()

    # Act
    at = AppTest.from_function(_render_catalog_wrapper, args=(("admin",),))
    at.run()

    # Assert
    assert not at.exception
    assert len(at.markdown) > 0
    assert any("No catalogs accessible." in m.value for m in at.markdown)

@patch("src.pages.catalog.get_catalog_browser_tables")
def test_catalog_browser_none(mock_get_tables):
    # Arrange: None returned
    mock_get_tables.return_value = None

    # Act
    at = AppTest.from_function(_render_catalog_wrapper, args=(("admin",),))
    at.run()

    # Assert
    assert not at.exception
    assert len(at.markdown) > 0
    assert any("No catalogs accessible." in m.value for m in at.markdown)

@patch("src.pages.catalog.get_catalog_browser_tables")
def test_catalog_browser_truncation(mock_get_tables):
    # Arrange: > 50 tables in one schema
    num_tables = 55
    df = pd.DataFrame({
        "catalog_name": ["main"] * num_tables,
        "schema_name": ["public"] * num_tables,
        "table_name": [f"table_{i}" for i in range(num_tables)],
        "dq_score": ["A"] * num_tables
    })
    mock_get_tables.return_value = df

    # Act
    at = AppTest.from_function(_render_catalog_wrapper, args=(("admin",),))
    at.run()

    # Assert
    assert not at.exception
    # Ensure exactly 50 buttons are rendered, even though there are 55 tables
    assert len(at.button) == 50
    # Ensure the truncation message is shown in markdown
    markdown_values = [m.value for m in at.markdown]
    assert any("and 5 more tables" in m or "...and 5 more tables" in m for m in markdown_values)

@patch("src.pages.catalog.get_catalog_browser_tables")
def test_catalog_browser_error_handling(mock_get_tables):
    # Arrange: Mock to throw Exception
    mock_get_tables.side_effect = Exception("Database connection failed")

    # Act
    at = AppTest.from_function(_render_catalog_wrapper, args=(("admin",),))
    at.run()

    # Assert
    assert not at.exception
    assert len(at.error) > 0
    assert at.error[0].value == "Could not load catalog hierarchy."

@patch("src.pages.catalog.get_catalog_browser_tables")
def test_catalog_browser_button_click(mock_get_tables):
    # Arrange
    df = pd.DataFrame({
        "catalog_name": ["main"],
        "schema_name": ["public"],
        "table_name": ["users"],
        "dq_score": ["A"]
    })
    mock_get_tables.return_value = df

    at = AppTest.from_function(_render_catalog_wrapper, args=(("admin",),))
    at.session_state["group_filter"] = "SELECT_ALL_USERS"
    at.run()

    # Ensure button exists
    assert len(at.button) == 1
    assert at.button[0].label == "users"

    # Act: Click the button
    at.button[0].click().run()

    # Assert: Session state and query params are updated
    assert at.session_state["dd_search_override"] == "users"
    assert at.session_state["dd_nav_select"] == "main.public.users"
    assert "group_filter" not in at.session_state
    assert at.query_params["tab"] in ("search", ["search"])
