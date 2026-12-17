"""Tests for the FastAPI REST endpoints (src/api/main.py).

All tests use FastAPI's dependency_overrides to inject a fake authenticated
user, bypassing JWT validation entirely.  The DB layer is patched at the
queries module so no real database connection is required.

Coverage:
  - GET /health                    → 200 + {"status": "ok"}
  - GET /api/v1/tables             → 401 without token, 200 with valid token
  - GET /api/v1/tables             → returns serialised table list
  - GET /api/v1/tables/{c}/{s}/{t} → 404 when table not found
  - GET /api/v1/tables/{c}/{s}/{t} → 200 with column list
  - GET /api/v1/search?q=          → 401 without token, 200 with results
  - GET /api/v1/lineage/{c}/{s}/{t}→ returns edge list
  - Cache: hit path returns cached value, skips queries call
"""

from __future__ import annotations

from contextlib import ExitStack, contextmanager
from dataclasses import replace
from unittest.mock import AsyncMock, patch

import duckdb
import pandas as pd
import pytest
from fastapi.testclient import TestClient

from src.api.auth import AuthenticatedUser
from src.api.deps import get_current_user
from src.api.main import app


# ── Shared fixtures ───────────────────────────────────────────────────────────

FAKE_USER = AuthenticatedUser(
    oid="test-oid",
    email="test@example.com",
    name="Test User",
    groups=["group-a"],
)

FAKE_TABLES = [
    {
        "full_name": "cat.schema.orders",
        "catalog_name": "cat",
        "schema_name": "schema",
        "table_name": "orders",
        "table_description": "Order records",
        "table_type": "TABLE",
        "dq_score": "A",
        "dq_status": "passed",
        "updated_at": "2026-01-01",
    }
]

FAKE_COLS = pd.DataFrame([
    {"column_name": "id", "data_type": "BIGINT", "description": "Primary key"},
    {"column_name": "amount", "data_type": "DECIMAL", "description": "Order total"},
])

FAKE_SEARCH_RESULTS = [
    {
        "full_name": "cat.schema.orders",
        "name": "orders",
        "match_type": "Table",
        "description": "Order records",
        "catalog_name": "cat",
        "schema_name": "schema",
        "table_name": "orders",
        "dq_score": "A",
    }
]

FAKE_LINEAGE = [
    {
        "table_full_name": "cat.schema.orders",
        "direction": "upstream",
        "entity_full_name": "cat.raw.raw_orders",
        "entity_type": "TABLE",
        "depth": 1,
    }
]


@pytest.fixture()
def client():
    """TestClient with auth override injecting FAKE_USER."""
    app.dependency_overrides[get_current_user] = lambda: FAKE_USER
    with TestClient(app, raise_server_exceptions=True) as c:
        yield c
    app.dependency_overrides.clear()


@pytest.fixture()
def client_no_auth():
    """TestClient with no dependency overrides — real auth required."""
    app.dependency_overrides.clear()
    with TestClient(app, raise_server_exceptions=False) as c:
        yield c


@contextmanager
def _no_cache():
    """Context manager that forces Redis cache misses so the DB layer is exercised."""
    with ExitStack() as stack:
        stack.enter_context(patch("src.api.routers.tables.redis_cache.get", AsyncMock(return_value=None)))
        stack.enter_context(patch("src.api.routers.tables.redis_cache.set", AsyncMock()))
        stack.enter_context(patch("src.api.routers.search.redis_cache.get", AsyncMock(return_value=None)))
        stack.enter_context(patch("src.api.routers.search.redis_cache.set", AsyncMock()))
        stack.enter_context(patch("src.api.routers.search.redis_cache.get_ranked_page", AsyncMock(return_value=None)))
        stack.enter_context(patch("src.api.routers.search.redis_cache.set_ranked_rows", AsyncMock()))
        stack.enter_context(patch("src.api.routers.lineage.redis_cache.get", AsyncMock(return_value=None)))
        stack.enter_context(patch("src.api.routers.lineage.redis_cache.set", AsyncMock()))
        yield


# ── Health ────────────────────────────────────────────────────────────────────

def test_health_returns_200(client):
    resp = client.get("/health/live")
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok"}


def test_health_no_auth_required(client_no_auth):
    resp = client_no_auth.get("/health/live")
    assert resp.status_code == 200

def test_health_ready_returns_200(client):
    resp = client.get("/health/ready")
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok"}


@pytest.fixture()
def duckdb_catalog_paths(monkeypatch, tmp_path):
    from src.db import duckdb_adapter

    catalog = tmp_path / "catalog.duckdb"
    snapshot = tmp_path / "user-data.duckdb"
    monkeypatch.setenv("DEMO_DATA", "false")
    monkeypatch.setenv("WRITE_BEHIND_ENABLED", "false")
    monkeypatch.setattr(duckdb_adapter, "DUCKDB_PATH", str(catalog))
    monkeypatch.setattr(duckdb_adapter, "USER_DATA_PATH", str(snapshot))
    duckdb_adapter._get_shared_duckdb_connection.clear()
    yield catalog, snapshot
    duckdb_adapter._get_shared_duckdb_connection.clear()


def _create_search_catalog(path):
    with duckdb.connect(str(path)) as connection:
        connection.execute("CREATE SCHEMA dictionary_cache")
        connection.execute("CREATE TABLE dictionary_cache.tables_metadata (full_name VARCHAR)")
        connection.execute("CREATE TABLE dictionary_cache.columns_metadata (table_full_name VARCHAR)")
        connection.execute("CREATE TABLE dictionary_cache.permissions_cache (principal VARCHAR)")
        connection.execute("CREATE TABLE dictionary_cache.data_quality_cache (table_full_name VARCHAR)")


def test_api_lifespan_warms_duckdb_before_a_request(duckdb_catalog_paths):
    from src.db import duckdb_adapter

    catalog, _ = duckdb_catalog_paths
    _create_search_catalog(catalog)
    with TestClient(app) as client:
        assert duckdb_adapter._shared_connection is not None
        assert client.get("/health/ready").status_code == 200


def test_api_ready_recovers_after_invalid_catalog_is_replaced(duckdb_catalog_paths):
    catalog, _ = duckdb_catalog_paths
    duckdb.connect(str(catalog)).close()
    with TestClient(app) as client:
        assert client.get("/health/live").status_code == 200
        assert client.get("/health/ready").status_code == 503

        replacement = catalog.with_name("replacement.duckdb")
        _create_search_catalog(replacement)
        replacement.replace(catalog)
        assert client.get("/health/ready").status_code == 200


def test_streamlit_write_behind_requires_working_catalog(monkeypatch, duckdb_catalog_paths):
    from src import streamlit_app

    catalog, snapshot = duckdb_catalog_paths
    duckdb.connect(str(catalog)).close()
    duckdb.connect(str(snapshot)).close()
    monkeypatch.setenv("WRITE_BEHIND_ENABLED", "true")
    monkeypatch.setattr(streamlit_app, "streamlit_main", lambda *_a, **_kw: pytest.fail("Server started"))
    with pytest.raises(RuntimeError, match="Dictionary search catalog is not ready"):
        streamlit_app.main()


def test_streamlit_prepares_catalog_and_ui_before_start(monkeypatch):
    from src import streamlit_app

    steps = []
    monkeypatch.setattr(streamlit_app, "write_behind_active", lambda: False)
    monkeypatch.setattr(streamlit_app, "browser_auth", lambda: steps.append("auth"))
    monkeypatch.setattr(streamlit_app, "warm_search_catalog", lambda **_: steps.append("catalog"))
    monkeypatch.setattr(streamlit_app, "_prepare_ui", lambda: steps.append("ui"))
    monkeypatch.setattr(streamlit_app, "streamlit_main", lambda *_a, **_kw: steps.append("server"))
    streamlit_app.main()
    assert steps == ["catalog", "auth", "ui", "server"]


def test_write_behind_readiness_waits_for_catalog_and_user_data(client, monkeypatch, duckdb_catalog_paths):
    from platform_core.db import build_snapshot_db
    from platform_core.redis_client import InMemoryRedisClient
    from src.api.routers import health
    from src.db.write_behind import DictionaryWriteBehindRuntime

    catalog, snapshot = duckdb_catalog_paths
    runtime = DictionaryWriteBehindRuntime(redis_client=InMemoryRedisClient(), snapshot_path=snapshot)
    monkeypatch.setattr(health, "write_behind_active", lambda: True)
    monkeypatch.setattr(health, "get_write_behind_runtime", lambda: runtime)
    assert client.get("/health/live").status_code == 200
    assert client.get("/health/ready").status_code == 503
    _create_search_catalog(catalog)
    assert client.get("/health/ready").status_code == 503
    build_snapshot_db(
        snapshot, {"table_metadata_overrides": [], "business_name_overrides": []}, "2026-12-01T00:00:00+00:00",
        table_columns={table: {"table_full_name": "VARCHAR"} for table in (
            "table_metadata_overrides", "business_name_overrides",
        )},
    )
    try:
        assert client.get("/health/ready").status_code == 200
    finally:
        runtime.snapshot.close()



# ── Search ────────────────────────────────────────────────────────────────────

def test_search_requires_auth(client_no_auth):
    resp = client_no_auth.get("/api/v1/search?q=orders")
    assert resp.status_code == 401
    assert client_no_auth.get("/api/v1/search/datasets?q=orders").status_code == 401


def test_search_requires_q_param(client):
    resp = client.get("/api/v1/search")
    assert resp.status_code == 422  # FastAPI validation error


def test_search_returns_results(client):
    expected_df = pd.DataFrame(FAKE_SEARCH_RESULTS)
    with patch("src.api.routers.search.queries.search_metadata", return_value=expected_df), \
         _no_cache():
        resp = client.get("/api/v1/search?q=orders")
    assert resp.status_code == 200
    data = resp.json()
    assert len(data) == 1
    assert data[0]["match_type"] == "Table"


def test_search_returns_cache_hit(client):
    """When Redis returns a cached value, the DB layer is not called."""
    with patch("src.api.routers.search.redis_cache.get", AsyncMock(return_value=FAKE_SEARCH_RESULTS)), \
         patch("src.api.routers.search.queries.search_metadata") as no_db:
        resp = client.get("/api/v1/search?q=orders")
    assert resp.status_code == 200
    no_db.assert_not_called()
    assert resp.json() == FAKE_SEARCH_RESULTS


def test_search_passes_query_to_db(client):
    with patch("src.api.routers.search.queries.search_metadata", return_value=pd.DataFrame()) as mock_q, \
         _no_cache():
        client.get("/api/v1/search?q=revenue")
    mock_q.assert_called_once()
    args, _ = mock_q.call_args
    assert args[0] == "revenue"


def test_search_does_not_cache_an_unavailable_catalog_as_empty_results(client):
    with patch("src.db.queries._duckdb_available", return_value=True), patch(
        "src.db.duckdb_adapter._get_shared_duckdb_connection", return_value=None
    ), patch(
        "src.api.routers.search.redis_cache.get", AsyncMock(return_value=None)
    ), patch(
        "src.api.routers.search.redis_cache.set", AsyncMock()
    ) as cache:
        response = client.get("/api/v1/search?q=encumbrances")

    assert response.status_code == 503
    cache.assert_not_called()


def test_dataset_search_ranks_unique_authorized_tables_before_pagination(client, monkeypatch):
    import duckdb

    from src.db.duckdb_adapter import _to_duckdb_sql
    from src.db.queries import find_datasets

    monkeypatch.setenv("DEMO_DATA", "false")
    monkeypatch.setenv("ENABLE_SEMANTIC_SEARCH", "false")
    with duckdb.connect() as db:
        db.execute("""
            ATTACH ':memory:' AS data_governance;
            ATTACH ':memory:' AS user_data;
            CREATE SCHEMA data_governance.dictionary_cache;
            CREATE TABLE data_governance.dictionary_cache.tables_metadata AS
            SELECT 'cat.fin.' || name AS full_name, 'cat' AS catalog_name, 'fin' AS schema_name,
                   name AS table_name, 'Definition' AS comment,
                   NULL::VARCHAR AS business_name_en, business_name AS business_name_fr,
                   NULL::VARCHAR AS business_definition_en, NULL::VARCHAR AS business_definition_fr
            FROM (VALUES ('encumbrances', 'Engagements'), ('encumbrances_summary', NULL),
                         ('spending', NULL), ('hidden', 'Engagements')) AS t(name, business_name);
            CREATE TABLE data_governance.dictionary_cache.permissions_cache AS
            SELECT full_name AS table_full_name,
                   CASE WHEN table_name = 'hidden' THEN 'g2' ELSE 'SELECT_ALL_USERS' END AS principal
            FROM data_governance.dictionary_cache.tables_metadata;
            CREATE TABLE data_governance.dictionary_cache.data_quality_cache (table_full_name VARCHAR, dq_score VARCHAR);
            CREATE TABLE data_governance.dictionary_cache.columns_metadata AS
            SELECT 'cat.fin.spending' AS table_full_name, 'encumbrances_' || i AS column_name, 'Amount' AS comment
            FROM range(550) AS n(i)
            UNION ALL SELECT 'cat.fin.hidden', 'encumbrances', 'Restricted';
            CREATE TABLE user_data.business_name_overrides
                (table_full_name VARCHAR, column_name VARCHAR, business_name VARCHAR, definition VARCHAR, status VARCHAR);
            CREATE TABLE user_data.table_metadata_overrides (table_full_name VARCHAR, description VARCHAR);
        """)

        def execute(sql, params=None, *, cache=True):
            return db.cursor().execute(*_to_duckdb_sql(sql, params or {})).fetchdf()

        monkeypatch.setattr("src.db.queries._duckdb_available", lambda: True)
        monkeypatch.setattr("src.db.queries._base_run_query", execute)
        monkeypatch.setattr("src.db.queries.get_glossary_terms", lambda: pd.DataFrame())
        with _no_cache():
            params = {"q": " Encumbrances ", "limit": 2}
            first = client.get("/api/v1/search/datasets", params=params)
            second = client.get("/api/v1/search/datasets", params={**params, "offset": 2})
            exact = client.get("/api/v1/search/datasets", params={"q": "cat.fin.encumbrances", "limit": 1})
            french = client.get("/api/v1/search/datasets", params={"q": "ENGAGEMENTS"})
            literal = client.get("/api/v1/search/datasets", params={"q": "%"})
        ui = find_datasets("encumbrances", ())

    assert first.status_code == second.status_code == exact.status_code == french.status_code == literal.status_code == 200
    assert first.json()["total_count"] == second.json()["total_count"] == 3
    hits = first.json()["results"] + second.json()["results"]
    assert [row["full_name"] for row in hits] == ui["full_name"].tolist() == [
        "cat.fin.encumbrances", "cat.fin.encumbrances_summary", "cat.fin.spending",
    ]
    assert hits[2]["match_type"] == "Column"
    assert exact.json()["results"][0]["full_name"] == "cat.fin.encumbrances"
    assert [row["full_name"] for row in french.json()["results"]] == ["cat.fin.encumbrances"]
    assert literal.json() == {"results": [], "total_count": 0}


def test_dataset_search_reuses_ranking_across_pages_without_sharing_permissions(client):
    from src.api.routers import search

    rankings = {}

    async def get_page(key, offset, limit):
        if key in rankings:
            rows = rankings[key]
            return {"total_count": len(rows), "results": rows[offset:offset + limit]}
        return None

    async def save_rows(key, rows):
        rankings[key] = rows

    def rank(query, groups):
        if groups != ("group-a",):
            return pd.DataFrame()
        order = FAKE_SEARCH_RESULTS[0]
        return pd.DataFrame([order, {**order, "full_name": "cat.schema.items"}])

    with (
        patch.object(search.redis_cache, "get", AsyncMock(return_value=None)),
        patch.object(search.redis_cache, "set", AsyncMock()),
        patch.object(search.redis_cache, "get_cache_epoch", AsyncMock(return_value="7")),
        patch.object(search.redis_cache, "get_ranked_page", side_effect=get_page),
        patch.object(search.redis_cache, "set_ranked_rows", side_effect=save_rows),
        patch.object(search, "find_datasets", side_effect=rank) as find,
    ):
        params = {"q": "Orders", "limit": 1}
        first = client.get("/api/v1/search/datasets", params=params)
        second = client.get("/api/v1/search/datasets", params={**params, "offset": 1})
        find.assert_called_once()
        app.dependency_overrides[get_current_user] = lambda: replace(FAKE_USER, groups=["group-b"])
        other = client.get("/api/v1/search/datasets", params=params)

    assert [first.status_code, second.status_code, other.status_code] == [200, 200, 200]
    assert first.json()["results"][0]["full_name"] == "cat.schema.orders"
    assert second.json()["results"][0]["full_name"] == "cat.schema.items"
    assert first.json()["total_count"] == second.json()["total_count"] == 2
    assert other.json() == {"total_count": 0, "results": []}


# ── Lineage ───────────────────────────────────────────────────────────────────

def test_lineage_returns_edges(client):
    expected_df = pd.DataFrame(FAKE_LINEAGE)
    with patch("src.api.routers.lineage.queries.get_lineage", return_value=expected_df), \
         _no_cache():
        resp = client.get("/api/v1/lineage/cat/schema/orders")
    assert resp.status_code == 200
    data = resp.json()
    assert len(data) == 1
    assert data[0]["direction"] == "upstream"


def test_lineage_returns_cache_hit(client):
    """When Redis returns a cached value, the DB layer is not called."""
    with patch("src.api.routers.lineage.redis_cache.get", AsyncMock(return_value=FAKE_LINEAGE)), \
         patch("src.api.routers.lineage.queries.get_lineage") as no_db:
        resp = client.get("/api/v1/lineage/cat/schema/orders")
    assert resp.status_code == 200
    no_db.assert_not_called()
    assert resp.json() == FAKE_LINEAGE


def test_lineage_default_depth_is_1(client):
    with patch("src.api.routers.lineage.queries.get_lineage", return_value=pd.DataFrame()) as mock_q, \
         _no_cache():
        client.get("/api/v1/lineage/cat/schema/orders")
    _, kwargs = mock_q.call_args
    assert kwargs.get("depth", mock_q.call_args[0][1] if len(mock_q.call_args[0]) > 1 else 1) == 1


def test_lineage_rejects_depth_above_5(client):
    with patch("src.api.routers.lineage.queries.get_lineage", return_value=pd.DataFrame()), \
         _no_cache():
        resp = client.get("/api/v1/lineage/cat/schema/orders?depth=10")
    assert resp.status_code == 422


def test_lineage_accepts_depth_5(client):
    with patch("src.api.routers.lineage.queries.get_lineage", return_value=pd.DataFrame()) as mock_q, \
         _no_cache():
        resp = client.get("/api/v1/lineage/cat/schema/orders?depth=5")
    assert resp.status_code == 200
    mock_q.assert_called_once_with("cat.schema.orders", 5, ("group-a",))


# ── Coverage gaps ─────────────────────────────────────────────────────────────

def test_mcp_auth_no_token(client):
    resp = client.post("/mcp")
    assert resp.status_code == 401
    assert resp.json() == {"detail": "Authentication required"}

def test_mcp_auth_value_error(client):
    with patch("src.api.main.validate_token", AsyncMock(side_effect=ValueError("Sensitive token error"))):
        resp = client.post("/mcp", headers={"Authorization": "Bearer bad-token"})
    assert resp.status_code == 401
    assert resp.json() == {"detail": "Invalid or expired token"}

def test_mcp_auth_runtime_error(client):
    with patch("src.api.main.validate_token", AsyncMock(side_effect=RuntimeError("Misconfig"))):
        resp = client.post("/mcp", headers={"Authorization": "Bearer some-token"})
    assert resp.status_code == 500
    assert resp.json() == {"detail": "Authentication service misconfigured"}

def test_mcp_auth_success(client):
    with patch("src.api.main.validate_token", AsyncMock(return_value={"sub": "user123"})):
        resp = client.post("/mcp", headers={"Authorization": "Bearer good-token"}, json={})
    # Since MCP sub-app handler is mounted, it returns a 404 because
    # the streamable_http_app() has no route for basic POST /, only standard MCP.
    # We assert it's NOT a 401.
    assert resp.status_code != 401

@pytest.mark.anyio
async def test_mcp_auth_middleware_lifespan():
    from src.api.main import _MCPAuthMiddleware
    app_mock = AsyncMock()
    middleware = _MCPAuthMiddleware(app_mock)

    send_mock = AsyncMock()
    await middleware({"type": "lifespan"}, None, send_mock)
    app_mock.assert_called_once()

@pytest.mark.anyio
async def test_security_headers_middleware_lifespan():
    from platform_core.middleware import SecurityHeadersMiddleware
    app_mock = AsyncMock()
    middleware = SecurityHeadersMiddleware(app_mock)
    send_mock = AsyncMock()
    await middleware({"type": "lifespan"}, None, send_mock)
    app_mock.assert_called_once()

@pytest.mark.anyio
async def test_lifespan():
    from src.api.main import lifespan, app
    with patch("src.api.main._validate_auth_config") as mock_validate:
        async with lifespan(app):
            pass
        mock_validate.assert_called_once()


def test_tables_list_and_detail_return_enriched_fields(client):
    tables_df = pd.DataFrame([{
        **FAKE_TABLES[0],
        "steward_email": "steward@research-org.ca",
    }])
    meta = {
        "description": "Order records",
        "steward_email": "steward@research-org.ca",
        "domain": "Schema",
        "dq_score": "A",
        "dq_status": "passed",
        "table_type": "TABLE",
        "updated_at": "2026-01-01",
    }
    with patch("src.api.routers.tables.queries.get_authorized_tables", return_value=tables_df), \
         patch("src.api.routers.tables.queries.get_table_details", return_value=FAKE_COLS), \
         patch("src.api.routers.tables.queries.get_table_metadata", return_value=meta), \
         _no_cache():
        list_resp = client.get("/api/v1/tables")
        detail_resp = client.get("/api/v1/tables/cat/schema/orders")

    assert list_resp.status_code == 200
    list_row = list_resp.json()[0]
    assert list_row["steward_email"] == "steward@research-org.ca"
    assert list_row["domain"] == "Schema"

    assert detail_resp.status_code == 200
    detail = detail_resp.json()
    assert detail["description"] == "Order records"
    assert detail["steward_email"] == "steward@research-org.ca"
    assert detail["domain"] == "Schema"
    assert detail["dq_score"] == "A"
    assert detail["dq_status"] == "passed"
    assert detail["table_type"] == "TABLE"
    assert detail["updated_at"] == "2026-01-01"


def test_link_authorization_rechecks_grants_and_binds_names(client, monkeypatch):
    from src.db.duckdb_adapter import _to_duckdb_sql
    url = "/api/v1/tables/authorized-names"
    with duckdb.connect() as db:
        db.execute("""
            ATTACH ':memory:' AS data_governance;
            CREATE SCHEMA data_governance.dictionary_cache;
            CREATE TABLE data_governance.dictionary_cache.tables_metadata AS
              SELECT * FROM (VALUES ('a.b.one'), ('a.b.two'), ('a.b.three'), ('a.b.other')) t(full_name);
            CREATE TABLE data_governance.dictionary_cache.permissions_cache AS
              SELECT * FROM (VALUES ('a.b.one','group-a'), ('a.b.two','group-b'),
                ('a.b.three','SELECT_ALL_USERS'), ('a.b.other','group-a')) t(table_full_name, principal);
        """)
        def execute(sql, params, *, cache):
            assert cache is False
            return db.cursor().execute(*_to_duckdb_sql(sql, params)).fetchdf()

        monkeypatch.setattr("src.api.queries._base_run_query", execute)
        payload = {"names": ["a.b.one", "a.b.one", "a.b.two", "a.b.three", "a.b.'%"]}
        response = client.post(url, json=payload)
        assert response.status_code == 200
        assert response.headers["cache-control"] == "no-store"
        assert sorted(response.json()) == ["a.b.one", "a.b.three"]
        db.execute("DELETE FROM data_governance.dictionary_cache.permissions_cache WHERE principal='group-a'")
        assert client.post(url, json=payload).json() == ["a.b.three"]
    for invalid in ([], ["x"] * 101, ["x" * 1025]):
        assert client.post(url, json={"names": invalid}).status_code == 422
    assert client.post(url, json={**payload, "groups": ["group-b"]}).status_code == 422


def test_link_authorization_requires_auth(client_no_auth):
    assert client_no_auth.post("/api/v1/tables/authorized-names", json={"names": ["a.b.c"]}).status_code == 401
