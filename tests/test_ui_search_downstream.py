from unittest.mock import patch
from streamlit.testing.v1 import AppTest
import pandas as pd

def test_multi_hop_lineage_checks_permissions_at_each_hop(monkeypatch):
    import duckdb
    from src.db.duckdb_adapter import _to_duckdb_sql
    from src.db.queries import get_multi_hop_lineage

    with duckdb.connect() as con:
        con.execute("ATTACH ':memory:' AS data_governance")
        con.execute("CREATE SCHEMA data_governance.dictionary_cache")
        con.execute("""CREATE TABLE data_governance.dictionary_cache.lineage_cache AS
            SELECT * FROM (VALUES
                ('root', 'DOWNSTREAM', 'visible', 'TABLE'),
                ('visible', 'downstream', 'public', 'TABLE'),
                ('visible', 'UPSTREAM', 'unrelated', 'TABLE'),
                ('root', 'DOWNSTREAM', 'private', 'PRODUCTION'),
                ('private', 'DOWNSTREAM', 'behind_private', 'TABLE'),
                ('public', 'DOWNSTREAM', 'third_hop', 'TABLE')
            ) AS edges(table_full_name, direction, entity_full_name, entity_type)
        """)
        con.execute("""CREATE TABLE data_governance.dictionary_cache.permissions_cache AS
            SELECT * FROM (VALUES
                ('visible', 'finance'),
                ('public', 'SELECT_ALL_USERS'),
                ('unrelated', 'finance'),
                ('private', 'hr'),
                ('behind_private', 'finance'),
                ('third_hop', 'finance')
            ) AS grants(table_full_name, principal)
        """)

        def query(sql, params):
            return con.execute(*_to_duckdb_sql(sql, params)).fetchdf()

        monkeypatch.setenv("DEMO_DATA", "false")
        monkeypatch.setattr("src.db.queries._duckdb_available", lambda: True)
        monkeypatch.setattr("src.db.queries._run_duckdb_query", query)
        get_multi_hop_lineage.clear()
        try:
            result = get_multi_hop_lineage("root", depth=2, groups=("finance",))
            assert set(result[["entity_full_name", "depth"]].itertuples(index=False, name=None)) == {
                ("visible", 1), ("public", 2),
            }
        finally:
            get_multi_hop_lineage.clear()


def test_search_downstream_critical():
    def render_search():
        import streamlit as st
        from src.pages.search import render_search_page

        st.session_state["user_email"] = "test@example.com"
        st.session_state["dd_nav_select"] = "main.sales.orders"

        # When `dd_nav_select` is set, it executes:
        # _auth_tables = get_authorized_tables(query_groups)
        # _table_results = search_all_metadata(query_groups, _all_tables, st.session_state["catalog_search"])
        # _table_names = _table_results["table_name"].tolist()
        # _nav_name = _nav_target.split(".")[-1]
        # if _nav_name in _table_names:
        #    _nav_idx = _table_names.index(_nav_name)
        # So we need catalog_search to return the table. Let's provide a default catalog_search.
        if "catalog_search" not in st.session_state:
            st.session_state["catalog_search"] = "orders"

        render_search_page(("group1",))

    at = AppTest.from_function(render_search)

    mock_authorized = pd.DataFrame([{
        "full_name": "main.sales.orders",
        "table_name": "orders",
        "catalog_name": "main",
        "schema_name": "sales",
        "dq_score": 100,
        "match_type": "Table",
        "description": "desc"
    }])

    mock_lineage = pd.DataFrame({
        "direction": ["DOWNSTREAM", "downstream", "DOWNSTREAM", "UPSTREAM", "DOWNSTREAM"],
        "entity_type": ["certified dashboard", "TABLE", "TABLE", "TABLE", "TABLE"],
        "entity_full_name": ["dashboard", "summary", "summary", "source", "main.sales.orders"],
    })

    with patch("src.pages.search.get_authorized_tables", return_value=mock_authorized), \
         patch("src.pages.search.search_all_metadata", return_value=mock_authorized), \
         patch("src.pages.search.get_multi_hop_lineage", return_value=mock_lineage), \
         patch("src.pages.search._build_lineage_graph", return_value=([], [])), \
         patch("src.pages.search.get_table_columns", return_value=pd.DataFrame([{"column_name": "id", "data_type": "int", "comment": ""}])), \
         patch("src.pages.search.run_query", return_value=pd.DataFrame([{"grant_group_0": "group1", "principal": "user", "privilege": "SELECT"}])), \
         patch("src.pages.search.get_table_comments", return_value=[]), \
         patch("src.pages.search.get_table_steward", return_value=""), \
         patch("src.pages.search.get_column_overrides", return_value={}), \
         patch("src.pages.search.components.html"), \
         patch("src.pages.search.t", side_effect=lambda k, **kw: "CRITICAL_WARNING_MOCK" if k == "detail.downstream_certified_warning" else k):

        at.run()
        assert not at.exception

        found = False
        for md in at.markdown:
            if md.value and "CRITICAL_WARNING_MOCK" in md.value:
                found = True

        assert found is True, f"Critical warning not found. Markdowns: {[m.value for m in at.markdown]}"
        assert any(
            'dd-section-count">2</span>' in md.value
            for md in at.markdown
            if "detail.section_downstream" in md.value
        )


def test_search_downstream_exception():
    def render_search():
        import streamlit as st
        from src.pages.search import render_search_page

        st.session_state["user_email"] = "test@example.com"
        st.session_state["dd_nav_select"] = "main.sales.orders"

        if "catalog_search" not in st.session_state:
            st.session_state["catalog_search"] = "orders"

        render_search_page(("group1",))

    at = AppTest.from_function(render_search)

    mock_authorized = pd.DataFrame([{
        "full_name": "main.sales.orders",
        "table_name": "orders",
        "catalog_name": "main",
        "schema_name": "sales",
        "dq_score": 100,
        "match_type": "Table",
        "description": "desc"
    }])

    with patch("src.pages.search.get_authorized_tables", return_value=mock_authorized), \
         patch("src.pages.search.search_all_metadata", return_value=mock_authorized), \
         patch("src.pages.search.get_multi_hop_lineage", side_effect=Exception("Database error")), \
         patch("src.pages.search._build_lineage_graph", return_value=([], [])), \
         patch("src.pages.search.get_table_columns", return_value=pd.DataFrame([{"column_name": "id", "data_type": "int", "comment": ""}])), \
         patch("src.pages.search.run_query", return_value=pd.DataFrame([{"grant_group_0": "group1", "principal": "user", "privilege": "SELECT"}])), \
         patch("src.pages.search.get_table_comments", return_value=[]), \
         patch("src.pages.search.get_table_steward", return_value=""), \
         patch("src.pages.search.get_column_overrides", return_value={}), \
         patch("src.pages.search.components.html"), \
         patch("src.pages.search.t", side_effect=lambda k, **kw: k):

        at.run()
        assert not at.exception
        assert any(caption.value == "detail.downstream_unavailable" for caption in at.caption)


def test_search_downstream_renders_related_cards_and_expand_dialog_navigates():
    def render_downstream():
        from src.pages.search import _render_detail_downstream_impact

        _render_detail_downstream_impact("research_org.finance.orders", ("finance_group",))

    mock_lineage = pd.DataFrame({
        "direction": ["DOWNSTREAM", "DOWNSTREAM", "DOWNSTREAM", "DOWNSTREAM", "UPSTREAM"],
        "entity_type": ["certified table", "TABLE", "TABLE", "TABLE", "TABLE"],
        "entity_full_name": [
            "research_org.finance.summary_a",
            "research_org.finance.summary_b",
            "research_org.finance.summary_c",
            "research_org.finance.summary_d",
            "research_org.finance.raw_src",
        ],
        "depth": [1, 1, 2, 2, 1],
    })

    with patch("src.pages.search.get_multi_hop_lineage", return_value=mock_lineage), \
         patch("src.pages.search.t", side_effect=lambda k, **kw: f"{k}:{kw}" if kw else k):
        at = AppTest.from_function(render_downstream)
        at.session_state["group_filter"] = "finance_group"
        at.run()
        assert not at.exception

        # 3 inline cards (.dd-related-card) + expand button + 4-total hint
        ds_cards = [m.value for m in at.markdown if "dd-related-card" in (m.value or "")]
        assert len(ds_cards) == 3
        inline_btns = [b for b in at.button if (b.key or "").startswith("ds_rel_")]
        assert len(inline_btns) == 3
        expand_btn = next((b for b in at.button if b.key == "expand_ds_research_org.finance.orders"), None)
        assert expand_btn is not None

        # Clicking expand opens dialog showing all 4 downstream tables in the same card cells
        expand_btn.click().run()
        assert not at.exception
        dlg_btns = [b for b in at.button if (b.key or "").startswith("ds_dlg_")]
        assert len(dlg_btns) == 4
        dlg_cards = [m.value for m in at.markdown if "dd-related-card" in (m.value or "") and "summary_d" in (m.value or "")]
        assert len(dlg_cards) == 1

        # Clicking Open on a downstream card updates navigation state and clears group_filter
        dlg_btns[0].click().run()
        assert not at.exception
        assert at.session_state["dd_nav_select"] == "research_org.finance.summary_a"
        assert at.session_state["dd_search_override"] == "summary_a"
        assert "group_filter" not in at.session_state
        assert at.query_params["table"] in ("research_org.finance.summary_a", ["research_org.finance.summary_a"])
