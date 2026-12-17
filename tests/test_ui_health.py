import pandas as pd
from unittest.mock import patch, MagicMock
from src.ui.cards.health import _render_priority_actions, render_health


def test_health_hides_schemas_without_grants_and_counts_visible_tables_once(monkeypatch):
    import duckdb
    from streamlit.testing.v1 import AppTest
    from src.db.duckdb_adapter import _to_duckdb_sql

    def dashboard(groups):
        from src.ui.cards.health import render_health
        render_health(groups)

    with duckdb.connect() as db:
        db.execute("ATTACH ':memory:' AS data_governance")
        db.execute("CREATE SCHEMA data_governance.dictionary_cache")
        db.execute("""CREATE TABLE data_governance.dictionary_cache.tables_metadata AS
            SELECT * FROM (VALUES
                ('catalog.finance.ledger', 'catalog', 'finance', 'ledger', 'Documented'),
                ('catalog.finance.budget', 'catalog', 'finance', 'budget', NULL),
                ('catalog.finance.payroll', 'catalog', 'finance', 'payroll', NULL),
                ('catalog.hr.public_table', 'catalog', 'hr', 'public_table', NULL),
                ('other.finance.other_table', 'other', 'finance', 'other_table', NULL)
            ) AS t(full_name, catalog_name, schema_name, table_name, comment)
        """)
        db.execute("""CREATE TABLE data_governance.dictionary_cache.permissions_cache AS
            SELECT * FROM (VALUES
                ('catalog.finance.ledger', 'health_finance'),
                ('catalog.finance.ledger', 'SELECT_ALL_USERS'),
                ('catalog.finance.budget', 'SELECT_ALL_USERS'),
                ('catalog.finance.payroll', 'health_hr'),
                ('catalog.hr.public_table', 'SELECT_ALL_USERS'),
                ('other.finance.other_table', 'health_finance')
            ) AS t(table_full_name, principal)
        """)
        db.execute("""CREATE TABLE data_governance.dictionary_cache.namespace_permissions_cache AS
            SELECT * FROM (VALUES
                ('catalog', NULL, 'health_catalog', 'USE CATALOG'),
                ('catalog', 'finance', 'health_finance', 'USE SCHEMA'),
                ('catalog', NULL, 'health_hr', 'USE SCHEMA'),
                ('other', 'finance', 'health_finance', 'USE SCHEMA')
            ) AS t(catalog_name, schema_name, principal, privilege)
        """)
        db.execute("""CREATE TABLE data_governance.dictionary_cache.columns_metadata AS
            SELECT full_name AS table_full_name, comment
            FROM data_governance.dictionary_cache.tables_metadata
        """)

        def run_sql(sql, params, *, cache):
            assert not cache
            return db.execute(*_to_duckdb_sql(sql, params)).fetchdf()

        monkeypatch.setenv("DEMO_DATA", "false")
        monkeypatch.setattr("src.ui.cards.health.run_query", run_sql)
        finance = AppTest.from_function(dashboard, args=(("health_catalog", "health_finance"),)).run()
        assert not finance.exception and not finance.error
        assert finance.dataframe[0].value[["schema_name", "total"]].values.tolist() == [["finance", 2]]
        assert [button.key for button in finance.button] == ["health_fix_catalog.finance.budget"]
        assert any("1 of 2 defined" in md.value for md in finance.markdown)

        hr = AppTest.from_function(dashboard, args=(("health_catalog", "health_hr"),)).run()
        assert not hr.exception and not hr.error
        assert set(hr.dataframe[0].value["schema_name"]) == {"finance", "hr"}

        no_schema = AppTest.from_function(dashboard, args=(("health_catalog",),)).run()
        assert not no_schema.exception and not no_schema.error
        assert not no_schema.dataframe and not no_schema.button

        db.execute("""
            DELETE FROM data_governance.dictionary_cache.namespace_permissions_cache
            WHERE principal = 'health_finance' AND catalog_name = 'catalog'
        """)
        finance.run()
        assert not finance.error and not finance.dataframe and not finance.button

        db.execute("DROP TABLE data_governance.dictionary_cache.namespace_permissions_cache")
        finance.run()
        assert not finance.exception and not finance.dataframe and not finance.button
        assert finance.error[0].value == "Could not load health metrics."


def test_render_priority_actions_empty():
    with patch("src.ui.cards.health.st.markdown"), \
         patch("src.ui.cards.health.st.success") as mock_success:
        df = pd.DataFrame()
        _render_priority_actions(df)
        mock_success.assert_called_once()

def test_render_priority_actions_with_data():
    with patch("src.ui.cards.health.st.markdown"), \
         patch("src.ui.cards.health.st.warning") as mock_warning, \
         patch("src.ui.cards.health.st.button") as mock_button:
        df = pd.DataFrame([{"table_name": "t1", "full_name": "c.s.t1"}])
        mock_button.return_value = False
        _render_priority_actions(df)
        mock_warning.assert_called_once()
        mock_button.assert_called_once()

def test_render_health_empty():
    with patch("src.ui.cards.health._get_table_health_stats") as mock_stats, \
         patch("src.ui.cards.health._render_empty_state") as mock_empty:
        mock_stats.return_value = pd.DataFrame()
        render_health(("cat1",))
        mock_empty.assert_called_once()

def test_render_health_metrics_happy_path():
    with patch("src.ui.cards.health._get_table_health_stats") as mock_stats, \
         patch("src.ui.cards.health._get_column_health_stats") as mock_col_stats, \
         patch("src.ui.cards.health._get_undocumented_priority") as mock_undoc, \
         patch("src.ui.cards.health._render_health_hero_metrics") as mock_hero, \
         patch("src.ui.cards.health._render_schema_coverage") as mock_schema, \
         patch("src.ui.cards.health._render_priority_actions") as mock_priority, \
         patch("src.ui.cards.health.st.columns") as mock_columns:

        mock_stats.return_value = pd.DataFrame({"total": [10, 20], "described": [5, 10]})
        mock_col_stats.return_value = (100, 50)
        mock_undoc.return_value = pd.DataFrame([{"table_name": "t1", "full_name": "c.s.t1"}])
        mock_cols = [MagicMock(), MagicMock()]
        mock_columns.return_value = mock_cols

        # Test __enter__/__exit__ for columns mock
        mock_cols[0].__enter__.return_value = mock_cols[0]
        mock_cols[1].__enter__.return_value = mock_cols[1]

        render_health(("cat1",))

        mock_hero.assert_called_once()
        metrics_arg = mock_hero.call_args[0][0]
        assert metrics_arg.table_coverage == 50.0
        assert metrics_arg.n_desc == 15
        assert metrics_arg.n_tables == 30
        assert metrics_arg.col_coverage == 50.0
        assert metrics_arg.n_col_desc == 50
        assert metrics_arg.n_cols == 100

        mock_schema.assert_called_once()
        mock_priority.assert_called_once()

def test_render_health_exception():
    with patch("src.ui.cards.health._get_table_health_stats") as mock_stats, \
         patch("src.ui.cards.health.st.error") as mock_error:
        mock_stats.side_effect = Exception("DB Error")

        render_health(("cat1",))

        mock_error.assert_called_once()

def test_render_health_hero_metrics():
    with patch("src.ui.cards.health.st.columns") as mock_columns:
        mock_cols = [MagicMock(), MagicMock(), MagicMock()]
        mock_columns.return_value = mock_cols

        # Test __enter__/__exit__ for columns mock
        mock_cols[0].__enter__.return_value = mock_cols[0]
        mock_cols[1].__enter__.return_value = mock_cols[1]
        mock_cols[2].__enter__.return_value = mock_cols[2]

        from src.ui.cards.health import _render_health_hero_metrics, HealthMetrics
        metrics = HealthMetrics(
            table_coverage=50.0,
            n_desc=10,
            n_tables=20,
            col_coverage=25.0,
            n_col_desc=100,
            n_cols=400,
        )
        _render_health_hero_metrics(metrics)

        assert len(mock_cols[0].mock_calls) > 0
        assert len(mock_cols[1].mock_calls) > 0
        assert len(mock_cols[2].mock_calls) > 0

def test_render_schema_coverage_empty():
    with patch("src.ui.cards.health._render_empty_state") as mock_empty:
        from src.ui.cards.health import _render_schema_coverage
        _render_schema_coverage(pd.DataFrame())
        mock_empty.assert_called_once()

def test_render_schema_coverage_with_data():
    with patch("src.ui.cards.health.st.dataframe") as mock_dataframe:
        from src.ui.cards.health import _render_schema_coverage
        df = pd.DataFrame({"schema_name": ["s1"], "total": [10], "described": [5]})
        _render_schema_coverage(df)
        mock_dataframe.assert_called_once()


def test_health_catalog_filter_preserves_total_diagnostics(monkeypatch):
    from streamlit.testing.v1 import AppTest

    def dashboard():
        from src.ui.cards.health import render_health
        render_health(("finance",), access_is_current=lambda: True)

    stats = pd.DataFrame([
        {"catalog_name": "main", "schema_name": "finance", "total": 2, "described": 1},
        {"catalog_name": "other", "schema_name": "payroll", "total": 4, "described": 3},
    ])
    monkeypatch.setattr("src.ui.cards.health._get_table_health_stats", lambda groups: stats)
    monkeypatch.setattr("src.ui.cards.health._get_column_health_stats", lambda groups: (0, 0))
    monkeypatch.setattr("src.ui.cards.health._get_undocumented_priority", lambda groups: pd.DataFrame())

    at = AppTest.from_function(dashboard).run()
    assert at.dataframe[0].value["catalog_name"].tolist() == ["other", "main"]

    at.selectbox(key="dd_health_catalog").select("main").run()
    assert at.dataframe[0].value["catalog_name"].tolist() == ["main"]
    assert any("4 of 6 described" in message.value for message in at.markdown)
    assert not at.exception

def test_get_table_health_stats_demo():
    from src.ui.cards.health import _get_table_health_stats
    with patch("src.ui.cards.health.is_demo_mode", return_value=True):
        df = _get_table_health_stats(("finance_group",))
        assert df[["schema_name", "total"]].values.tolist() == [["analytics", 3]]
        assert _get_table_health_stats(("hr_group",)).empty

def test_get_table_health_stats_db():
    from src.ui.cards.health import _get_table_health_stats
    with patch("src.ui.cards.health.is_demo_mode", return_value=False), \
         patch("src.ui.cards.health.run_query") as mock_run:
        mock_run.return_value = pd.DataFrame([{"total": 10}])
        df = _get_table_health_stats(("cat1",))
        assert not df.empty

def test_get_column_health_stats_demo():
    from src.ui.cards.health import _get_column_health_stats
    with patch("src.ui.cards.health.is_demo_mode", return_value=True):
        res = _get_column_health_stats(("cat1",))
        assert res == (0, 0)

def test_get_column_health_stats_db():
    from src.ui.cards.health import _get_column_health_stats
    with patch("src.ui.cards.health.is_demo_mode", return_value=False), \
         patch("src.ui.cards.health.run_query") as mock_run:
        mock_run.return_value = pd.DataFrame([{"total": 10, "with_desc": 5}])
        res = _get_column_health_stats(("cat1",))
        assert res == (10, 5)

def test_get_undocumented_priority_demo():
    from src.ui.cards.health import _get_undocumented_priority
    with patch("src.ui.cards.health.is_demo_mode", return_value=True):
        df = _get_undocumented_priority(("cat1",))
        assert isinstance(df, pd.DataFrame)

def test_get_undocumented_priority_db():
    from src.ui.cards.health import _get_undocumented_priority
    with patch("src.ui.cards.health.is_demo_mode", return_value=False), \
         patch("src.ui.cards.health.run_query") as mock_run:
        mock_run.return_value = pd.DataFrame([{"table_name": "t1"}])
        df = _get_undocumented_priority(("cat1",))
        assert not df.empty

def test_get_column_health_stats_db_empty():
    from src.ui.cards.health import _get_column_health_stats
    with patch("src.ui.cards.health.is_demo_mode", return_value=False), \
         patch("src.ui.cards.health.run_query") as mock_run:
        mock_run.return_value = pd.DataFrame()
        res = _get_column_health_stats(("cat1",))
        assert res == (0, 0)

def test_priority_actions_button_click():
    import streamlit as st
    with patch("src.ui.cards.health.st.markdown"), \
         patch("src.ui.cards.health.st.warning"), \
         patch("src.ui.cards.health.st.button", return_value=True), \
         patch.object(st.session_state, '__setitem__'), \
         patch("src.ui.cards.health.st.rerun") as mock_rerun, \
         patch.object(st.query_params, '__setitem__'):
        from src.ui.cards.health import _render_priority_actions
        df = pd.DataFrame([{"table_name": "t1", "full_name": "c.s.t1"}])
        _render_priority_actions(df)
        mock_rerun.assert_called_once()
        # Verify state was set

def test_priority_actions_more_than_50():
    with patch("src.ui.cards.health.st.markdown"), \
         patch("src.ui.cards.health.st.warning"), \
         patch("src.ui.cards.health.st.info") as mock_info, \
         patch("src.ui.cards.health.st.button", return_value=False):
        from src.ui.cards.health import _render_priority_actions
        # create 51 items
        items = [{"table_name": f"t{i}", "full_name": f"c.s.t{i}"} for i in range(51)]
        df = pd.DataFrame(items)
        _render_priority_actions(df)
        mock_info.assert_called_once()
