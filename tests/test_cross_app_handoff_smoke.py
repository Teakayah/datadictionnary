"""Cross-app handoff, BFF nginx proxy, theme toggle, search auto-open, and preview smoke tests."""
from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
import pandas as pd
from streamlit.testing.v1 import AppTest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]


def _make_handoff_client(monkeypatch, *, env: str = "development", mock_auth: str = "true"):
    from src.api.main import app

    monkeypatch.setenv("ENVIRONMENT", env)
    monkeypatch.setenv("ENABLE_MOCK_AUTH", mock_auth)
    monkeypatch.setenv("DD_DEMO_HANDOFF_PORTAL_URL", "http://dd-portal:8000")
    return app


def test_demo_handoff_http_endpoint_disabled_outside_dev_mock(monkeypatch):
    app = _make_handoff_client(monkeypatch, env="production", mock_auth="false")
    with patch("src.api.main._validate_auth_config"), TestClient(app) as client:
        resp = client.get("/api/v1/auth/demo-handoff?demo_handoff=abc", follow_redirects=False)
    assert resp.status_code == 404


def test_demo_handoff_http_exchange_sets_cookies_and_strips_code(monkeypatch):
    app = _make_handoff_client(monkeypatch)
    session_id = "demo-session-" + ("e" * 43)
    with (
        patch("src.api.main._validate_auth_config"),
        patch("src.api.routers.browser_auth.redeem_demo_handoff", return_value=("finance", "research_org.finance.encumbrances", session_id)),
        patch("src.api.routers.browser_auth.pop_demo_session_theme", return_value="dark"),
        TestClient(app) as client,
    ):
        resp = client.get(
            "/api/v1/auth/demo-handoff?demo_handoff=valid-code&table=research_org.finance.encumbrances",
            follow_redirects=False,
        )

    assert resp.status_code == 303
    assert resp.headers["location"] == "/?table=research_org.finance.encumbrances"
    assert "demo_handoff" not in resp.headers["location"]
    assert resp.headers["cache-control"] == "no-store"
    assert resp.cookies.get("dd_portal_session") == session_id
    assert resp.cookies.get("platform_theme_mode") == "dark"
    set_cookie_hdr = " ".join(resp.headers.get_list("set-cookie")).lower()
    assert "httponly" in set_cookie_hdr
    assert "samesite=lax" in set_cookie_hdr


def test_demo_handoff_http_spent_code_preserves_valid_cookie_and_rejects_unauthenticated(monkeypatch):
    app = _make_handoff_client(monkeypatch)
    session_id = "demo-session-" + ("f" * 43)

    with (
        patch("src.api.main._validate_auth_config"),
        patch("src.api.routers.browser_auth.redeem_demo_handoff", return_value=None),
        patch("src.api.routers.browser_auth.resolve_demo_session", side_effect=lambda sess, _url: "finance" if sess == session_id else None),
        TestClient(app) as client,
    ):
        # Valid Portal session cookie + spent code -> keep session, drop code
        client.cookies.set("dd_portal_session", session_id)
        warm = client.get(
            "/api/v1/auth/demo-handoff?demo_handoff=spent-code&table=research_org.finance.encumbrances",
            follow_redirects=False,
        )
        assert warm.status_code == 303
        assert warm.headers["location"] == "/?table=research_org.finance.encumbrances"

        # Missing/invalid cookie + invalid code -> redirect cleanly to "/" without setting cookie
        client.cookies.clear()
        anon = client.get("/api/v1/auth/demo-handoff?demo_handoff=bad-code", follow_redirects=False)
        assert anon.status_code == 303
        assert anon.headers["location"] == "/"
        assert "dd_portal_session" not in anon.cookies


def test_dictionary_smoke_journey_handoff_theme_tab_return_search_preview(monkeypatch):
    """End-to-end AppTest smoke: cookie auth -> Dark theme -> spent handoff -> single hit auto-open -> preview."""
    import streamlit as st

    monkeypatch.setenv("ENABLE_MOCK_AUTH", "true")
    monkeypatch.setenv("ENVIRONMENT", "development")
    monkeypatch.setenv("DEMO_DATA", "true")
    monkeypatch.setenv("DD_DEMO_HANDOFF_PORTAL_URL", "http://portal.local:8000")
    monkeypatch.setenv("DD_DEMO_HANDOFF_PORTAL_PUBLIC_URL", "http://localhost:8000")

    session_id = "demo-session-" + ("g" * 43)
    monkeypatch.setattr(type(st.context), "cookies", property(lambda _self: {"dd_portal_session": session_id}))
    monkeypatch.setattr("src.demo.handoff.resolve_demo_session", lambda s, _u: "finance" if s == session_id else None)

    tables_df = pd.DataFrame([{
        "full_name": "research_org.finance.encumbrances",
        "table_name": "encumbrances",
        "catalog_name": "research_org",
        "schema_name": "finance",
        "table_description": "Finance encumbrances",
        "dq_score": 92,
        "match_type": "Table",
        "name": "encumbrances",
        "description": "Finance encumbrances",
    }])
    cols_df = pd.DataFrame([{"column_name": "encumbrance_id", "data_type": "BIGINT", "comment": "PK"}])
    sample_df = pd.DataFrame([{"encumbrance_id": 101}])

    with (
        patch("src.pages.search.get_authorized_tables", return_value=tables_df),
        patch("src.pages.search_detail.fetch_authorized_tables", return_value=tables_df),
        patch("src.pages.search.search_all_metadata", return_value=tables_df),
        patch("src.pages.search.get_table_columns", return_value=cols_df),
        patch("src.pages.search.get_table_comments", return_value=[]),
        patch("src.pages.search.get_table_steward", return_value="fin@research-org.ca"),
        patch("src.pages.search.get_column_overrides", return_value={}),
        patch("src.pages.search.run_query", return_value=pd.DataFrame()),
        patch("src.pages.search.get_multi_hop_lineage", return_value=pd.DataFrame()),
        patch("src.pages.search._build_lineage_graph", return_value=([], [])),
        patch("src.pages.search.track_search"),
        patch("src.pages.search._pref_upsert"),
        patch("src.pages.search.render_data_sample", side_effect=lambda fn: st.dataframe(sample_df)) as mock_preview,
    ):
        # 1. Cookie session authenticates & switch theme to Dark
        at = AppTest.from_file(str(REPO_ROOT / "app.py"), default_timeout=15).run()
        assert not at.exception
        assert at.session_state["authenticated"] is True
        at.button(key="theme_btn_dark").click().run()
        assert at.session_state["theme_mode"] == "dark"

        # 2. Simulate returning to a tab with a spent ?demo_handoff= URL -> auth + Dark theme stay intact
        with patch("src.demo.handoff.redeem_demo_handoff", return_value=None):
            at.query_params["demo_handoff"] = "spent-code"
            at.run()
        assert not at.exception
        assert at.session_state["authenticated"] is True
        assert "demo_handoff" not in at.query_params

        # 3. Single authorized search match auto-opens detail panel directly & Preview works
        at.session_state["catalog_search"] = "encumbrances"
        at.run()
        assert not at.exception
        assert at.session_state["_dd_sticky_nav"] == "research_org.finance.encumbrances"
        assert not [b for b in at.button if b.key and b.key.startswith("view_")]
        preview_btn = next(b for b in at.button if b.key == "preview_research_org.finance.encumbrances")
        preview_btn.click().run()
        assert not at.exception
        mock_preview.assert_called_once_with("research_org.finance.encumbrances")


def test_bff_nginx_and_compose_routing_hardening():
    nginx_conf = (REPO_ROOT / "deploy" / "demo" / "dictionary-nginx.conf").read_text(encoding="utf-8")
    assert "location ~ ^/(api/v1/auth/|health/)" in nginx_conf
    assert "proxy_pass $api;" in nginx_conf
    assert "$arg_demo_handoff" in nginx_conf
    assert "rewrite ^/$ /api/v1/auth/demo-handoff last;" in nginx_conf
    assert "proxy_pass $ui;" in nginx_conf

    for compose_name in ("compose.full-platform.yml", "compose.joint-demo.yml"):
        data = yaml.safe_load((REPO_ROOT / compose_name).read_text(encoding="utf-8"))
        services = data["services"]
        assert "dd-web" in services
        dd_web = services["dd-web"]
        assert dd_web["ports"] == ["127.0.0.1:8501:8080"]
        assert dd_web["read_only"] is True
        assert dd_web["cap_drop"] == ["ALL"]
        assert "no-new-privileges:true" in dd_web["security_opt"]
        assert "./deploy/demo/dictionary-nginx.conf:/etc/nginx/demo.conf:ro" in dd_web["volumes"]
        assert "ports" not in services["dd-app"]
        assert services["dd-api"]["environment"]["DD_DEMO_HANDOFF_PORTAL_URL"] == "http://dd-portal:8000"
        assert "demo-handoff:/demo-handoff:ro" in services["dd-api"]["volumes"]
