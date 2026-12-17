from types import SimpleNamespace
from unittest.mock import Mock

import duckdb

from src import auth
from src.db import duckdb_adapter, queries
from src.pages import search


def test_catalog_fragment_revalidates_before_rereading_data(monkeypatch):
    callbacks = []

    def fragment(callback):
        callbacks.append(callback)
        return callback

    st = SimpleNamespace(fragment=fragment, session_state={}, query_params={}, rerun=Mock())
    monkeypatch.setattr(search, "st", st)
    render = Mock()
    monkeypatch.setattr(search, "_render_search_page", render)
    access = Mock(side_effect=[True, False])

    search.render_search_page(("finance",), access_is_current=access)
    access.assert_not_called()
    callbacks[0]()
    assert render.call_count == 2
    render.assert_called_with(("finance",), results_only=True, access_is_current=access)

    callbacks[0]()
    st.rerun.assert_called_once_with()
    assert render.call_count == 2


def test_browser_overage_refreshes_and_drops_stale_groups_on_failure(monkeypatch):
    class SessionState(dict):
        __setattr__ = dict.__setitem__

    record = {"oid": "employee", "groups_overage": True}
    manager = Mock()
    manager.get_session.return_value = record
    state = SessionState(_platform_browser_session="sess", user_oid="employee", user_groups=["finance"])
    st = SimpleNamespace(session_state=state, context=SimpleNamespace(cookies={"auth": "sess"}))
    monkeypatch.setattr(auth, "st", st)

    group_response = ["research"]

    async def load_groups(session):
        assert session is record
        if not group_response:
            raise RuntimeError("Group directory unavailable")
        return group_response

    browser_auth = SimpleNamespace(manager=manager, session_cookie="auth", groups=load_groups)
    monkeypatch.setattr(auth, "browser_auth", lambda: browser_auth)

    assert not auth.can_continue_authenticated_run()
    auth.check_auth()
    assert state["user_groups"] == ["research"]
    assert auth.can_continue_authenticated_run()

    group_response = []
    assert not auth.can_continue_authenticated_run()
    auth.check_auth()
    assert state["user_groups"] == []
    assert auth.can_continue_authenticated_run()
    manager.get_session.return_value = None
    assert not auth.can_continue_authenticated_run()


def test_live_search_options_observe_a_revoked_catalog_grant(monkeypatch):
    monkeypatch.setenv("DEMO_DATA", "false")
    monkeypatch.setattr(queries, "_duckdb_available", lambda: True)
    with duckdb.connect() as connection:
        connection.execute("ATTACH ':memory:' AS data_governance")
        connection.execute("CREATE SCHEMA data_governance.dictionary_cache")
        connection.execute("""
            CREATE TABLE data_governance.dictionary_cache.tables_metadata AS
            SELECT 'cat.fin.ledger' AS full_name, 'ledger' AS table_name;
            CREATE TABLE data_governance.dictionary_cache.permissions_cache AS
            SELECT 'cat.fin.ledger' AS table_full_name, 'finance' AS principal;
        """)

        def run_duckdb_query(sql, params):
            query, arguments = duckdb_adapter._to_duckdb_sql(sql, params)
            return connection.execute(query, arguments).fetchdf()

        monkeypatch.setattr(queries, "_run_duckdb_query", run_duckdb_query)
        before = queries.fetch_authorized_tables(("finance",), search_options=True)
        assert before.to_dict("records") == [{"full_name": "cat.fin.ledger", "table_name": "ledger"}]

        connection.execute("DELETE FROM data_governance.dictionary_cache.permissions_cache")
        assert queries.fetch_authorized_tables(("finance",), search_options=True).empty
