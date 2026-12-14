"""Phase 5 tests for Data Dictionary Discovery-to-API self-service UX."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pandas as pd
import pytest
from streamlit.testing.v1 import AppTest

from src.services.table_api_client import (
    build_consumer_snippets,
    clear_published_apis_cache,
    fetch_authorized_published_apis,
    get_caller_table_api_token,
    request_api_publication,
)

_ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture(autouse=True)
def _clear_api_cache():
    clear_published_apis_cache()
    yield
    clear_published_apis_cache()


def test_table_api_client_graceful_fallback_and_requests(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("TABLE_DATA_API_URL", raising=False)
    assert fetch_authorized_published_apis() == {}
    ok_unconfigured, msg_unconfigured = request_api_publication("c", "s", "t", "Need API")
    assert ok_unconfigured is False
    assert "TABLE_DATA_API_URL" in msg_unconfigured

    def _fake_get(url: str, **_kwargs: Any) -> httpx.Response:
        assert url == "http://table-api.local/api/v1/tables"
        return httpx.Response(
            200,
            json=[
                {
                    "dataset_id": "prod_catalog.finance.gl_transactions",
                    "catalog_name": "prod_catalog",
                    "schema_name": "finance",
                    "table_name": "gl_transactions",
                    "allowed_columns": ["transaction_id", "amount"],
                    "primary_key_column": "transaction_id",
                    "allow_pk_lookup": True,
                    "allow_sorting": True,
                    "allow_aggregates": True,
                    "freshness_at": "2026-12-12T06:00:00Z",
                }
            ],
        )

    monkeypatch.setattr(httpx, "get", _fake_get)
    published = fetch_authorized_published_apis(base_url="http://table-api.local", bearer_token="tok")
    assert "prod_catalog.finance.gl_transactions" in published

    snippets = build_consumer_snippets(
        published["prod_catalog.finance.gl_transactions"],
        api_base_url="http://table-api.local",
    )
    assert snippets["query_url"] == "http://table-api.local/api/v1/tables/prod_catalog/finance/gl_transactions/query"
    assert snippets["schema_url"] == "http://table-api.local/api/v1/tables/prod_catalog/finance/gl_transactions/schema"
    assert "PK (transaction_id)" in snippets["capabilities"]
    assert "Aggregate" in snippets["capabilities"]

    def _fake_post(url: str, json: dict[str, Any], **_kwargs: Any) -> httpx.Response:
        assert url == "http://table-api.local/api/v1/tables/publication-requests"
        assert json["catalog"] == "prod_catalog"
        return httpx.Response(201, json={"dataset_id": "prod_catalog.finance.new_tbl", "approval_status": "pending"})

    monkeypatch.setattr(httpx, "post", _fake_post)
    ok, info = request_api_publication(
        "prod_catalog",
        "finance",
        "new_tbl",
        "Self-service API request",
        base_url="http://table-api.local",
        bearer_token="tok",
    )
    assert ok is True
    assert info == "prod_catalog.finance.new_tbl"


def test_render_table_api_section_published_and_request_via_apptest() -> None:
    def _run_published() -> None:
        from src.services.table_api_client import render_table_api_section

        render_table_api_section(
            "prod_catalog.finance.gl_transactions",
            published_map={
                "prod_catalog.finance.gl_transactions": {
                    "catalog_name": "prod_catalog",
                    "schema_name": "finance",
                    "table_name": "gl_transactions",
                    "allowed_columns": ["transaction_id", "amount"],
                    "allow_pk_lookup": True,
                    "primary_key_column": "transaction_id",
                    "freshness_at": "2026-12-12T06:00:00Z",
                }
            },
            base_url="http://table-api.local",
        )
        render_table_api_section(
            "prod_catalog.finance.unpublished_tbl",
            published_map={},
            has_select=True,
            base_url="http://table-api.local",
        )

    at = AppTest.from_function(_run_published).run()
    assert not at.exception
    assert len(at.expander) == 2
    assert any("API" in exp.label for exp in at.expander)

    en = json.loads((_ROOT / "locale" / "en.json").read_text(encoding="utf-8"))
    fr = json.loads((_ROOT / "locale" / "fr.json").read_text(encoding="utf-8"))
    assert set(en["api_ux"].keys()) == set(fr["api_ux"].keys())


def test_select_grant_guardrail_and_session_token_extraction(monkeypatch: pytest.MonkeyPatch) -> None:
    from src.pages.search import _user_has_select_grant
    import src.services.table_api_client as dd_client

    assert _user_has_select_grant(None) is False
    assert _user_has_select_grant(pd.DataFrame([{"principal": "g1", "privilege": "BROWSE"}])) is False
    assert _user_has_select_grant(pd.DataFrame([{"principal": "g1", "privilege": "SELECT"}])) is True
    assert _user_has_select_grant(pd.DataFrame([{"principal": "g1", "privilege": "ALL PRIVILEGES"}])) is True

    monkeypatch.setenv("ENVIRONMENT", "development")
    monkeypatch.setenv("ENABLE_MOCK_AUTH", "true")
    monkeypatch.setattr(dd_client.st, "session_state", {"auth_token": {"access_token": "msal-tok-123"}})
    assert get_caller_table_api_token() == "msal-tok-123"
    monkeypatch.setenv("ENABLE_MOCK_AUTH", "false")
    assert get_caller_table_api_token() is None
    monkeypatch.setattr(dd_client.st, "session_state", {"table_api_token": "scoped-api-tok"})
    assert get_caller_table_api_token() == "scoped-api-tok"
