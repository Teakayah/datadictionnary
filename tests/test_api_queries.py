"""Tests for src/api/queries.py.

Coverage:
  - _group_clause: empty tuple produces no-match placeholder
  - _group_clause: builds correct IN placeholders and params dict
  - get_authorized_tables: returns DataFrame from _base_run_query
  - get_table_details: returns None when access check finds 0 rows
  - get_table_details: returns columns DataFrame when access is granted
  - search_metadata: passes LIKE param and returns combined results
  - get_lineage: passes fn and depth params
"""

from __future__ import annotations

from unittest.mock import patch

import pandas as pd

from src.api.queries import (
    _group_clause,
    _overrides_tables,
    get_authorized_tables,
    get_lineage,
    get_table_details,
    get_table_metadata,
    search_metadata,
)
from src.db.queries import get_authorized_table_names


# ── _group_clause ─────────────────────────────────────────────────────────────

class TestGroupClause:
    def test_empty_groups_returns_no_match_placeholder(self):
        ph, params = _group_clause(())
        assert ph == "'__no_match__'"
        assert params == {}

    def test_single_group(self):
        ph, params = _group_clause(("g1",))
        assert "%(group_0)s" in ph
        assert params == {"group_0": "g1"}

    def test_multiple_groups(self):
        ph, params = _group_clause(("g1", "g2", "g3"))
        assert ph.count("%(group_") == 3
        assert params == {"group_0": "g1", "group_1": "g2", "group_2": "g3"}


# ── get_authorized_tables ─────────────────────────────────────────────────────

class TestGetAuthorizedTables:
    def test_returns_dataframe_from_query(self):
        expected = pd.DataFrame([{"full_name": "c.s.t", "catalog_name": "c"}])
        with patch("src.api.queries._base_run_query", return_value=expected) as mock_q:
            result = get_authorized_tables(("g1", "g2"))
        assert mock_q.call_count == 1
        sql, params = mock_q.call_args[0]
        assert "tables_metadata" in sql
        assert "SELECT_ALL_USERS" in sql
        assert params["group_0"] == "g1"
        pd.testing.assert_frame_equal(result, expected)

    def test_empty_groups_uses_no_match_placeholder(self):
        with patch("src.api.queries._base_run_query", return_value=pd.DataFrame()) as mock_q:
            get_authorized_tables(())
        sql, params = mock_q.call_args[0]
        assert "__no_match__" in sql
        assert params == {}

    def test_includes_coalesced_steward_email(self):
        with patch("src.api.queries._base_run_query", return_value=pd.DataFrame()) as mock_q:
            get_authorized_tables(("g1",))
        sql, _ = mock_q.call_args[0]
        assert "COALESCE(o.steward_email, m.steward_email) AS steward_email" in sql


# ── get_authorized_table_names ────────────────────────────────────────────────

class TestGetAuthorizedTableNames:
    def test_returns_unique_full_names_as_set(self):
        # Arrange
        df = pd.DataFrame([
            {"full_name": "cat.sch.table1"},
            {"full_name": "cat.sch.table2"},
            {"full_name": "cat.sch.table1"}
        ])
        with patch("src.db.queries.get_authorized_tables", return_value=df) as mock_gat:
            # Act
            result = get_authorized_table_names(("group1",))
            # Assert
            mock_gat.assert_called_once_with(("group1",))
            assert result == {"cat.sch.table1", "cat.sch.table2"}

    def test_returns_empty_set_when_no_tables_authorized(self):
        # Arrange
        with patch("src.db.queries.get_authorized_tables", return_value=pd.DataFrame()) as mock_gat:
            # Act
            result = get_authorized_table_names(("group1",))
            # Assert
            mock_gat.assert_called_once_with(("group1",))
            assert result == set()

    def test_returns_empty_set_when_none_returned(self):
        # Arrange
        with patch("src.db.queries.get_authorized_tables", return_value=None) as mock_gat:
            # Act
            result = get_authorized_table_names(("group1",))
            # Assert
            mock_gat.assert_called_once_with(("group1",))
            assert result == set()


# ── get_table_details ─────────────────────────────────────────────────────────

class TestGetTableDetails:
    def test_returns_none_when_not_authorized(self):
        access_denied = pd.DataFrame([{"n": 0}])
        with patch("src.api.queries._base_run_query", return_value=access_denied):
            result = get_table_details("c.s.t", ("g1",))
        assert result is None

    def test_returns_none_when_access_check_empty(self):
        with patch("src.api.queries._base_run_query", return_value=pd.DataFrame()):
            result = get_table_details("c.s.t", ("g1",))
        assert result is None

    def test_returns_columns_when_authorized(self):
        access_ok = pd.DataFrame([{"n": 1}])
        cols = pd.DataFrame([
            {"column_name": "id", "data_type": "BIGINT", "description": "PK"},
        ])
        call_count = 0

        def _side_effect(sql, params):
            nonlocal call_count
            call_count += 1
            return access_ok if call_count == 1 else cols

        with patch("src.api.queries._base_run_query", side_effect=_side_effect):
            result = get_table_details("c.s.t", ("g1",))

        assert result is not None
        assert list(result["column_name"]) == ["id"]

    def test_second_query_passes_full_name(self):
        access_ok = pd.DataFrame([{"n": 1}])
        cols = pd.DataFrame([{"column_name": "x", "data_type": "INT", "description": ""}])
        calls = []

        def _side_effect(sql, params):
            calls.append(params)
            return access_ok if len(calls) == 1 else cols

        with patch("src.api.queries._base_run_query", side_effect=_side_effect):
            get_table_details("cat.schema.tbl", ("g1",))

        assert calls[1] == {"fn": "cat.schema.tbl"}

    @patch("src.api.queries._duckdb_available", return_value=False)
    def test_uses_overrides_tables_helper_for_databricks(self, _mock_duckdb):
        access_ok = pd.DataFrame([{"n": 1}])
        cols = pd.DataFrame([{"column_name": "x", "data_type": "INT", "description": ""}])
        sqls = []

        def _side_effect(sql, params):
            sqls.append(sql)
            return access_ok if len(sqls) == 1 else cols

        with patch("src.api.queries._base_run_query", side_effect=_side_effect):
            get_table_details("cat.schema.tbl", ("g1",))

        assert "user_data." not in sqls[1]
        assert "business_name_overrides ob" in sqls[1]


# ── get_table_metadata ────────────────────────────────────────────────────────

class TestGetTableMetadata:
    def test_returns_none_when_empty(self):
        with patch("src.api.queries._base_run_query", return_value=pd.DataFrame()):
            result = get_table_metadata("research_org.finance.encumbrances", ("finance_group",))
        assert result is None

    def test_returns_normalized_metadata_and_uses_overrides_tables(self):
        row_df = pd.DataFrame([{
            "full_name": "research_org.finance.encumbrances",
            "schema_name": "finance",
            "description": "Committed funds",
            "steward_email": "finance.steward@research-org.ca",
            "table_type": "MANAGED",
            "updated_at": pd.Timestamp("2026-01-15 10:00:00"),
            "dq_score": "92%",
            "dq_status": "PASS",
        }])
        with patch("src.api.queries._duckdb_available", return_value=False), \
             patch("src.api.queries._base_run_query", return_value=row_df) as mock_q:
            result = get_table_metadata("research_org.finance.encumbrances", ("finance_group",))

        sql, params = mock_q.call_args[0]
        assert "user_data." not in sql
        assert "table_metadata_overrides" in sql
        assert "data_quality_cache" in sql
        assert params["fn"] == "research_org.finance.encumbrances"
        assert params["group_0"] == "finance_group"
        assert result == {
            "description": "Committed funds",
            "steward_email": "finance.steward@research-org.ca",
            "domain": "Finance",
            "dq_score": "92%",
            "dq_status": "PASS",
            "table_type": "MANAGED",
            "updated_at": "2026-01-15 10:00:00",
        }

    def test_normalizes_nan_values_to_none(self):
        row_df = pd.DataFrame([{
            "full_name": "research_org.hr.employees",
            "schema_name": "hr",
            "description": float("nan"),
            "steward_email": None,
            "table_type": "EXTERNAL",
            "updated_at": pd.NaT,
            "dq_score": "",
            "dq_status": float("nan"),
        }])
        with patch("src.api.queries._base_run_query", return_value=row_df):
            result = get_table_metadata("research_org.hr.employees", ("hr_group",))

        assert result == {
            "description": None,
            "steward_email": None,
            "domain": "Hr",
            "dq_score": None,
            "dq_status": None,
            "table_type": "EXTERNAL",
            "updated_at": None,
        }


# ── search_metadata ───────────────────────────────────────────────────────────

class TestSearchMetadata:
    def test_passes_like_param(self):
        with patch("src.api.queries._base_run_query", return_value=pd.DataFrame()) as mock_q:
            search_metadata("revenue", ("g1",))
        _, params = mock_q.call_args[0]
        assert params["q"] == "%revenue%"

    def test_returns_results_dataframe(self):
        expected = pd.DataFrame([
            {"full_name": "a.b.c", "name": "revenue_table", "match_type": "Table"}
        ])
        with patch("src.api.queries._base_run_query", return_value=expected):
            result = search_metadata("revenue", ("g1",))
        pd.testing.assert_frame_equal(result, expected)

    def test_sql_contains_union_for_columns(self):
        with patch("src.api.queries._base_run_query", return_value=pd.DataFrame()) as mock_q:
            search_metadata("col", ("g1",))
        sql, _ = mock_q.call_args[0]
        assert "UNION ALL" in sql
        assert "columns_metadata" in sql

    def test_sql_uses_case_insensitive_ansi_like_on_tables_and_columns(self):
        with patch("src.api.queries._base_run_query", return_value=pd.DataFrame()) as mock_q:
            search_metadata("Encumbrances", ("g1",))
        sql, params = mock_q.call_args[0]
        assert params["q"] == "%Encumbrances%"
        for expr in (
            "LOWER(COALESCE(m.full_name, '')) LIKE LOWER(%(q)s)",
            "LOWER(COALESCE(m.table_name, '')) LIKE LOWER(%(q)s)",
            "LOWER(COALESCE(m.comment, '')) LIKE LOWER(%(q)s)",
            "LOWER(COALESCE(o.description, '')) LIKE LOWER(%(q)s)",
            "LOWER(COALESCE(c.column_name, '')) LIKE LOWER(%(q)s)",
            "LOWER(COALESCE(c.comment, '')) LIKE LOWER(%(q)s)",
            "LOWER(COALESCE(ob.business_name, '')) LIKE LOWER(%(q)s)",
            "LOWER(COALESCE(ob.definition, '')) LIKE LOWER(%(q)s)",
        ):
            assert expr in sql


# ── get_lineage ───────────────────────────────────────────────────────────────

class TestGetLineage:
    def test_passes_fn_and_depth(self):
        with patch("src.api.queries._base_run_query", return_value=pd.DataFrame()) as mock_q:
            get_lineage("c.s.t", depth=3)
        _, params = mock_q.call_args[0]
        assert params["fn"] == "c.s.t"
        assert params["depth"] == 3

    def test_sql_contains_recursive_cte(self):
        with patch("src.api.queries._base_run_query", return_value=pd.DataFrame()) as mock_q:
            get_lineage("c.s.t")
        sql, _ = mock_q.call_args[0]
        assert "RECURSIVE" in sql
        assert "lineage_cache" in sql

    def test_returns_dataframe_from_query(self):
        # Arrange
        expected = pd.DataFrame([{"table_full_name": "c.s.t", "direction": "UPSTREAM", "entity_full_name": "c.s.t2", "entity_type": "TABLE", "depth": 1}])
        with patch("src.api.queries._base_run_query", return_value=expected):
            # Act
            result = get_lineage("c.s.t")
        # Assert
        pd.testing.assert_frame_equal(result, expected)

    def test_default_depth_is_one(self):
        with patch("src.api.queries._base_run_query", return_value=pd.DataFrame()) as mock_q:
            get_lineage("c.s.t")
        _, params = mock_q.call_args[0]
        assert params["depth"] == 1

    def test_filters_by_groups_when_provided(self):
        with patch("src.api.queries._base_run_query", return_value=pd.DataFrame()) as mock_q:
            get_lineage("c.s.t", depth=2, groups=("grp-finance",))
        sql, params = mock_q.call_args[0]
        assert "permissions_cache" in sql
        assert "SELECT_ALL_USERS" in sql
        assert params["group_0"] == "grp-finance"
        assert params["fn"] == "c.s.t"
        assert params["depth"] == 2

    def test_empty_groups_blocks_unauthorized_lineage(self):
        with patch("src.api.queries._base_run_query", return_value=pd.DataFrame()) as mock_q:
            get_lineage("c.s.t", depth=1, user_groups=[])
        sql, params = mock_q.call_args[0]
        assert "__no_match__" in sql
        assert "permissions_cache" in sql
        assert params == {"fn": "c.s.t", "depth": 1}


# ── _overrides_tables ─────────────────────────────────────────────────────────

class TestOverridesTables:
    @patch("src.api.queries._duckdb_available", return_value=True)
    def test_overrides_tables_duckdb(self, mock_duckdb):
        t1, t2 = _overrides_tables()
        assert t1 == "user_data.table_metadata_overrides"
        assert t2 == "user_data.business_name_overrides"

    @patch("src.api.queries._duckdb_available", return_value=False)
    def test_overrides_tables_databricks(self, mock_duckdb):
        t1, t2 = _overrides_tables()
        assert "table_metadata_overrides" in t1
        assert "business_name_overrides" in t2
        assert "user_data" not in t1


class TestDuckDBExecution:
    def test_api_queries_execute_end_to_end_on_duckdb(self, monkeypatch):
        import duckdb
        from src.db.duckdb_adapter import _initialize_schema, _to_duckdb_sql

        with duckdb.connect() as db:
            db.execute("ATTACH ':memory:' AS data_governance")
            db.execute("ATTACH ':memory:' AS user_data")
            _initialize_schema(db)
            db.execute("CREATE SCHEMA data_governance.dictionary_cache")
            db.execute("""
                CREATE TABLE data_governance.dictionary_cache.tables_metadata AS
                SELECT
                    'research_org.finance.encumbrances' AS full_name,
                    'research_org' AS catalog_name,
                    'finance' AS schema_name,
                    'encumbrances' AS table_name,
                    'MANAGED' AS table_type,
                    'Committed but unspent funds' AS comment,
                    TIMESTAMP '2026-01-15 10:00:00' AS updated_at,
                    'finance.steward@research-org.ca' AS steward_email
            """)
            db.execute("""
                CREATE TABLE data_governance.dictionary_cache.columns_metadata AS
                SELECT
                    'research_org.finance.encumbrances' AS table_full_name,
                    'encumbrance_id' AS column_name,
                    'BIGINT' AS data_type,
                    'Primary key' AS comment
            """)
            db.execute("""
                CREATE TABLE data_governance.dictionary_cache.permissions_cache AS
                SELECT
                    'research_org.finance.encumbrances' AS table_full_name,
                    'finance_group' AS principal,
                    'SELECT' AS privilege
            """)
            db.execute("""
                CREATE TABLE data_governance.dictionary_cache.data_quality_cache AS
                SELECT
                    'research_org.finance.encumbrances' AS table_full_name,
                    '94%' AS dq_score,
                    'PASS' AS last_run_status,
                    '2h ago' AS freshness
            """)

            monkeypatch.setattr("src.api.queries._duckdb_available", lambda: True)
            monkeypatch.setattr(
                "src.api.queries._base_run_query",
                lambda sql, params=None: db.execute(*_to_duckdb_sql(sql, params or {})).fetchdf(),
            )

            tbls = get_authorized_tables(("finance_group",))
            assert len(tbls) == 1
            assert tbls.iloc[0]["steward_email"] == "finance.steward@research-org.ca"

            cols = get_table_details("research_org.finance.encumbrances", ("finance_group",))
            assert cols is not None and list(cols["column_name"]) == ["encumbrance_id"]

            meta = get_table_metadata("research_org.finance.encumbrances", ("finance_group",))
            assert meta == {
                "description": "Committed but unspent funds",
                "steward_email": "finance.steward@research-org.ca",
                "domain": "Finance",
                "dq_score": "94%",
                "dq_status": "PASS",
                "table_type": "MANAGED",
                "updated_at": "2026-01-15 10:00:00",
            }

            hits = search_metadata("Encumbrances", ("finance_group",))
            assert "research_org.finance.encumbrances" in set(hits["full_name"])
            assert get_table_metadata("research_org.finance.encumbrances", ("hr_group",)) is None

    def test_pending_column_overrides_excluded_from_details_and_search(self, monkeypatch):
        import duckdb
        from src.db.duckdb_adapter import _initialize_schema, _to_duckdb_sql

        with duckdb.connect() as db:
            db.execute("ATTACH ':memory:' AS data_governance")
            db.execute("ATTACH ':memory:' AS user_data")
            _initialize_schema(db)
            db.execute("CREATE SCHEMA data_governance.dictionary_cache")
            db.execute("""
                CREATE TABLE data_governance.dictionary_cache.tables_metadata AS
                SELECT
                    'cat.fin.orders' AS full_name,
                    'cat' AS catalog_name,
                    'fin' AS schema_name,
                    'orders' AS table_name,
                    'MANAGED' AS table_type,
                    'Orders table' AS comment,
                    TIMESTAMP '2026-01-15 10:00:00' AS updated_at,
                    'steward@example.com' AS steward_email
            """)
            db.execute("""
                CREATE TABLE data_governance.dictionary_cache.columns_metadata AS
                SELECT 'cat.fin.orders' AS table_full_name, 'id' AS column_name, 'BIGINT' AS data_type, 'Base ID comment' AS comment
                UNION ALL
                SELECT 'cat.fin.orders', 'amount', 'DOUBLE', 'Base amount comment'
            """)
            db.execute("""
                CREATE TABLE data_governance.dictionary_cache.permissions_cache AS
                SELECT 'cat.fin.orders' AS table_full_name, 'finance_group' AS principal, 'SELECT' AS privilege
            """)
            db.execute("""
                CREATE TABLE data_governance.dictionary_cache.data_quality_cache AS
                SELECT 'cat.fin.orders' AS table_full_name, '95%' AS dq_score, 'PASS' AS last_run_status, '1h' AS freshness
            """)
            db.execute("""
                INSERT INTO user_data.business_name_overrides
                    (table_full_name, column_name, business_name, definition, edited_by, status)
                VALUES
                    ('cat.fin.orders', 'id', 'Published ID', 'Published ID def', 'admin', 'published'),
                    ('cat.fin.orders', 'amount', 'Secret Draft Amount', 'Unapproved draft def', 'editor', 'pending_approval')
            """)

            monkeypatch.setattr("src.api.queries._duckdb_available", lambda: True)
            monkeypatch.setattr(
                "src.api.queries._base_run_query",
                lambda sql, params=None: db.execute(*_to_duckdb_sql(sql, params or {})).fetchdf(),
            )

            cols = get_table_details("cat.fin.orders", ("finance_group",))
            assert cols is not None
            desc_map = dict(zip(cols["column_name"], cols["description"]))
            assert desc_map["id"] == "Published ID def"
            assert desc_map["amount"] == "Base amount comment"

            draft_hits = search_metadata("Secret Draft Amount", ("finance_group",))
            assert draft_hits.empty
            pub_hits = search_metadata("Published ID", ("finance_group",))
            assert "Published ID" in set(pub_hits["name"])
