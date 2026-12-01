from __future__ import annotations

from contextlib import ExitStack, contextmanager
from unittest.mock import AsyncMock, patch

import pandas as pd
import pytest
from fastapi.testclient import TestClient

from src.api.auth import AuthenticatedUser
from src.api.deps import get_current_user
from src.api.main import app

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

@pytest.fixture()
def client():
    app.dependency_overrides[get_current_user] = lambda: FAKE_USER
    with TestClient(app, raise_server_exceptions=True) as c:
        yield c
    app.dependency_overrides.clear()

@pytest.fixture()
def client_no_auth():
    app.dependency_overrides.clear()
    with TestClient(app, raise_server_exceptions=False) as c:
        yield c

@contextmanager
def _no_cache():
    with ExitStack() as stack:
        stack.enter_context(patch("src.api.routers.tables.redis_cache.get", AsyncMock(return_value=None)))
        stack.enter_context(patch("src.api.routers.tables.redis_cache.set", AsyncMock()))
        yield

# ── Table list ────────────────────────────────────────────────────────────────

def test_list_tables_requires_auth(client_no_auth):
    resp = client_no_auth.get("/api/v1/tables")
    assert resp.status_code == 401


def test_list_tables_returns_data(client):
    expected_df = pd.DataFrame(FAKE_TABLES)
    with patch("src.api.routers.tables.queries.get_authorized_tables", return_value=expected_df), \
         _no_cache():
        resp = client.get("/api/v1/tables")
    assert resp.status_code == 200
    data = resp.json()
    assert len(data) == 1
    assert data[0]["full_name"] == "cat.schema.orders"


def test_list_tables_returns_cache_hit(client):
    with patch("src.api.routers.tables.redis_cache.get", AsyncMock(return_value=FAKE_TABLES)), \
         patch("src.api.routers.tables.queries.get_authorized_tables") as no_db:
        resp = client.get("/api/v1/tables")
    assert resp.status_code == 200
    no_db.assert_not_called()


def test_list_tables_returns_empty_list_when_no_results(client):
    with patch("src.api.routers.tables.queries.get_authorized_tables", return_value=pd.DataFrame()), \
         _no_cache():
        resp = client.get("/api/v1/tables")
    assert resp.status_code == 200
    assert resp.json() == []


def test_list_tables_populates_domain_and_normalizes_nan_and_timestamps(client):
    df = pd.DataFrame([
        {
            "full_name": "research_org.finance.encumbrances",
            "catalog_name": "research_org",
            "schema_name": "finance",
            "table_name": "encumbrances",
            "table_description": float("nan"),
            "steward_email": float("nan"),
            "table_type": "MANAGED",
            "dq_score": "88%",
            "dq_status": "PASS",
            "updated_at": pd.Timestamp("2026-02-01 12:30:00"),
        }
    ])
    with patch("src.api.routers.tables.queries.get_authorized_tables", return_value=df), \
         _no_cache():
        resp = client.get("/api/v1/tables")
    assert resp.status_code == 200
    row = resp.json()[0]
    assert row["domain"] == "Finance"
    assert row["updated_at"] == "2026-02-01 12:30:00"
    assert row["table_description"] is None
    assert row["steward_email"] is None


# ── Table detail ──────────────────────────────────────────────────────────────

def test_get_table_404_when_not_found(client):
    with patch("src.api.routers.tables.queries.get_table_details", return_value=None), \
         _no_cache():
        resp = client.get("/api/v1/tables/cat/schema/orders")
    assert resp.status_code == 404


def test_get_table_returns_columns(client):
    with patch("src.api.routers.tables.queries.get_table_details", return_value=FAKE_COLS), \
         _no_cache():
        resp = client.get("/api/v1/tables/cat/schema/orders")
    assert resp.status_code == 200
    data = resp.json()
    assert data["full_name"] == "cat.schema.orders"
    assert len(data["columns"]) == 2
    assert data["columns"][0]["column_name"] == "id"
    assert data["columns"][0]["data_type"] == "BIGINT"


def test_get_table_populates_enriched_metadata(client):
    meta = {
        "description": "Committed funds",
        "steward_email": "finance.steward@research-org.ca",
        "domain": "Finance",
        "dq_score": "92%",
        "dq_status": "PASS",
        "table_type": "MANAGED",
        "updated_at": "2026-02-01 12:30:00",
    }
    with patch("src.api.routers.tables.queries.get_table_details", return_value=FAKE_COLS), \
         patch("src.api.routers.tables.queries.get_table_metadata", return_value=meta), \
         _no_cache():
        resp = client.get("/api/v1/tables/research_org/finance/encumbrances")
    assert resp.status_code == 200
    data = resp.json()
    assert data["full_name"] == "research_org.finance.encumbrances"
    assert data["description"] == "Committed funds"
    assert data["steward_email"] == "finance.steward@research-org.ca"
    assert data["domain"] == "Finance"
    assert data["dq_score"] == "92%"
    assert data["dq_status"] == "PASS"
    assert data["table_type"] == "MANAGED"
    assert data["updated_at"] == "2026-02-01 12:30:00"
    assert len(data["columns"]) == 2


def test_get_table_handles_none_metadata_gracefully(client):
    with patch("src.api.routers.tables.queries.get_table_details", return_value=FAKE_COLS), \
         patch("src.api.routers.tables.queries.get_table_metadata", return_value=None), \
         _no_cache():
        resp = client.get("/api/v1/tables/research_org/finance/encumbrances")
    assert resp.status_code == 200
    data = resp.json()
    assert data["domain"] == "Finance"
    assert data["description"] is None
    assert data["steward_email"] is None
    assert data["dq_score"] is None


def test_get_table_returns_cache_hit(client):
    cached_data = {
        "full_name": "cat.schema.orders",
        "description": None,
        "steward_email": None,
        "domain": None,
        "dq_score": None,
        "dq_status": None,
        "table_type": None,
        "updated_at": None,
        "columns": [{"column_name": "id", "data_type": "BIGINT", "description": None}],
    }
    with patch("src.api.routers.tables.redis_cache.get", AsyncMock(return_value=cached_data)), \
         patch("src.api.routers.tables.queries.get_table_details") as no_db:
        resp = client.get("/api/v1/tables/cat/schema/orders")
    assert resp.status_code == 200
    no_db.assert_not_called()
    assert resp.json() == cached_data
