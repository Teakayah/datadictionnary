from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import Mock

import duckdb
import pandas as pd
import pytest
from streamlit.testing.v1 import AppTest

from src.db import duckdb_adapter, queries
from src.pages import search


@pytest.fixture
def suggestion_catalog(monkeypatch):
    monkeypatch.setenv("DEMO_DATA", "false")
    monkeypatch.setattr(queries, "_duckdb_available", lambda: True)
    with duckdb.connect() as connection:
        connection.execute("ATTACH ':memory:' AS data_governance")
        connection.execute("CREATE SCHEMA data_governance.dictionary_cache")
        namespace = "data_governance.dictionary_cache"
        connection.execute(f"CREATE TABLE {namespace}.tables_metadata (full_name VARCHAR, table_name VARCHAR)")
        connection.execute(f"CREATE TABLE {namespace}.permissions_cache (table_full_name VARCHAR, principal VARCHAR)")
        entries = [
            ("cat.fin.orders", "orders", "finance"),
            ("cat.public.orders", "orders", "SELECT_ALL_USERS"),
            ("cat.hr.orders", "orders", "hr"),
            ("cat.fin.order%archive", "order%archive", "finance"),
            *((f"cat.fin.orders_{i:02}", f"orders_{i:02}", "finance") for i in range(15)),
        ]
        connection.executemany(f"INSERT INTO {namespace}.tables_metadata VALUES (?, ?)", [
            (full_name, name) for full_name, name, _ in entries
        ])
        connection.executemany(f"INSERT INTO {namespace}.permissions_cache VALUES (?, ?)", [
            (full_name, principal) for full_name, _, principal in entries
        ])
        connection.execute(f"INSERT INTO {namespace}.permissions_cache VALUES ('cat.fin.orders', 'finance')")

        def execute(sql, params):
            query, arguments = duckdb_adapter._to_duckdb_sql(sql, params)
            return connection.execute(query, arguments).fetchdf()

        monkeypatch.setattr(queries, "_run_duckdb_query", execute)
        yield connection


def test_suggestions_are_ranked_bounded_and_disambiguate_duplicate_names(suggestion_catalog):
    results = queries.suggest_authorized_tables(" ORDERS ", ("finance",))

    assert len(results) == 10
    assert results[:2] == [
        {"full_name": "cat.fin.orders", "table_name": "orders"},
        {"full_name": "cat.public.orders", "table_name": "orders"},
    ]
    assert {row["full_name"] for row in results}.isdisjoint({"cat.hr.orders"})
    assert queries.suggest_authorized_tables("cat.fin.orders_01", ("finance",)) == [
        {"full_name": "cat.fin.orders_01", "table_name": "orders_01"},
    ]
    assert queries.suggest_authorized_tables("order%", ("finance",)) == [
        {"full_name": "cat.fin.order%archive", "table_name": "order%archive"},
    ]


def test_suggestions_recheck_permissions_on_persona_change_and_revocation(suggestion_catalog):
    def names(groups):
        return [item["full_name"] for item in queries.suggest_authorized_tables("orders", groups)]

    assert names(("hr",)) == ["cat.hr.orders", "cat.public.orders"]
    assert names(()) == ["cat.public.orders"]
    suggestion_catalog.execute("""
        DELETE FROM data_governance.dictionary_cache.permissions_cache
        WHERE table_full_name = 'cat.fin.orders'
    """)
    assert "cat.fin.orders" not in names(("finance",))
    assert queries.fetch_authorized_tables(
        ("finance",), full_names=("cat.fin.orders",), search_options=True,
    ).empty


def test_blank_or_oversized_suggestion_input_does_not_query(monkeypatch):
    query = Mock()
    monkeypatch.setattr(queries, "run_query", query)

    assert queries.suggest_authorized_tables(" ", ("finance",)) == []
    assert queries.suggest_authorized_tables("a" * 1000, ("finance",)) == []
    query.assert_not_called()


def _search_app():
    from src.pages.search import render_search_page

    render_search_page(("finance",))


def test_draft_does_not_repeat_submitted_search_or_log_analytics(monkeypatch):
    callbacks = []

    def fragment(callback):
        callbacks.append(callback)
        return callback

    suggestions = [{"full_name": "cat.fin.customers", "table_name": "customers"}]
    access = Mock(side_effect=[True, False])
    find = Mock()
    suggest = Mock(return_value=suggestions)
    track = Mock()
    render = Mock()
    rerun = Mock()
    monkeypatch.setattr(search, "st", SimpleNamespace(
        fragment=fragment, container=lambda **_: nullcontext(), rerun=rerun,
    ))
    monkeypatch.setattr(search, "autocomplete_request", lambda _: ("suggest", "cust", 2))
    monkeypatch.setattr(search, "search_all_metadata", find)
    monkeypatch.setattr(search, "suggest_authorized_tables", suggest)
    monkeypatch.setattr(search, "track_search", track)
    monkeypatch.setattr(search, "render_suggestion_transport", render)

    search._render_search_suggestions("draft", ("finance",), access)
    suggest.assert_not_called()
    callbacks[0]()
    callbacks[0]()

    find.assert_not_called()
    track.assert_not_called()
    suggest.assert_called_once_with("cust", ("finance",))
    render.assert_called_with("draft", 2, suggestions)
    rerun.assert_called_once_with()


def test_selecting_a_revoked_suggestion_cannot_open_detail(monkeypatch):
    catalog = Mock(return_value=pd.DataFrame())
    detail = Mock()
    monkeypatch.setattr(search, "autocomplete_request", lambda _: ("select", "cat.fin.orders", 2))
    monkeypatch.setattr(search, "get_authorized_tables", catalog)
    monkeypatch.setattr(search, "_render_detail_panel", detail)

    app = AppTest.from_function(_search_app).run()

    assert not app.exception
    assert app.error
    assert "table" not in app.query_params
    detail.assert_not_called()
    catalog.assert_called_once_with(("finance",), full_names=("cat.fin.orders",))
