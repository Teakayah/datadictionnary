"""Regression tests for datadictionnary performance optimizations."""
from __future__ import annotations

import runpy
import sys
import time
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from streamlit.testing.v1 import AppTest

from src.ui import css, header


def test_css_removes_setinterval_polling_and_caches_brand_css():
    captured_html: list[str] = []

    with (
        patch.object(css.st, "markdown"),
        patch.object(css, "get_active_brand_profile", return_value=css.DEFAULT_BRAND_PROFILE),
        patch.object(css, "get_theme_mode", return_value="light"),
        patch.object(css.components, "html", side_effect=lambda html, **_kw: captured_html.append(html)),
    ):
        css.render_css()

    assert len(captured_html) == 1
    assert "setInterval" not in captured_html[0]
    assert "requestAnimationFrame" in captured_html[0]

    css._cached_brand_theme_css.cache_clear()
    first = css.build_brand_theme_css(css.DEFAULT_BRAND_PROFILE, "light")
    second = css.build_brand_theme_css(css.DEFAULT_BRAND_PROFILE, "light")
    assert first == second
    assert css._cached_brand_theme_css.cache_info().hits >= 1


def test_header_wiring_observer_coalesces_with_request_animation_frame():
    captured_html: list[str] = []

    with (
        patch.object(header.st, "button", return_value=False),
        patch.object(header.st, "container") as mock_ctr,
        patch.object(header.st, "markdown"),
        patch.object(header.st, "html"),
        patch.object(header.components, "html", side_effect=lambda html, **_kw: captured_html.append(html)),
    ):
        mock_ctr.return_value.__enter__ = lambda *_a: None
        mock_ctr.return_value.__exit__ = lambda *_a: False
        header._inject_wiring_js(["search"], theme_mode="light")

    assert len(captured_html) == 1
    assert "requestAnimationFrame" in captured_html[0]
    assert "__ddWirePending" in captured_html[0]


def test_app_skips_repeat_demo_session_http_within_30s(monkeypatch):
    monkeypatch.setenv("ENABLE_MOCK_AUTH", "true")
    monkeypatch.setenv("ENVIRONMENT", "development")
    monkeypatch.setenv("DD_DEMO_HANDOFF_PORTAL_URL", "http://portal.local:8000")
    monkeypatch.setenv("DD_DEMO_HANDOFF_PORTAL_PUBLIC_URL", "http://localhost:8000")

    session_id = "demo-session-" + ("a" * 43)
    resolve_calls = {"n": 0}

    def fake_resolve(sess, url):
        resolve_calls["n"] += 1
        return "finance" if sess == session_id else None

    fake_st = MagicMock()
    fake_st.session_state = {
        "_dd_demo_shared_session": session_id,
        "_dd_demo_session_verified_at": time.monotonic(),
        "authenticated": True,
        "bookmarks": set(),
        "col_bookmarks": set(),
        "recent_views": [],
        "_prefs_loaded": True,
        "user_name": "Finance User",
        "user_groups": ["finance_group"],
    }
    fake_st.context.cookies = {"dd_portal_session": session_id}
    fake_st.query_params = {"tab": "catalog"}

    with (
        patch.dict(sys.modules, {"streamlit": fake_st}),
        patch("src.demo.handoff.resolve_demo_session", side_effect=fake_resolve),
        patch("src.demo.handoff.pop_demo_session_theme", return_value=None),
        patch("src.ui.css.render_css"),
        patch("src.ui.header.render_header"),
        patch("src.pages.catalog.render_catalog_browser"),
    ):
        runpy.run_path("app.py", run_name="__main__")

    assert resolve_calls["n"] == 0


def test_catalog_skips_table_api_http_without_scoped_token(monkeypatch):
    from platform_core import table_api_client
    from src.pages import catalog

    table_api_client.clear_published_apis_cache()
    monkeypatch.setenv("TABLE_DATA_API_URL", "https://table-api.local")
    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.setenv("ENABLE_MOCK_AUTH", "false")
    calls = {"n": 0}
    monkeypatch.setattr(
        table_api_client.httpx,
        "get",
        lambda *_a, **_kw: calls.__setitem__("n", calls["n"] + 1),
    )

    assert (
        catalog.fetch_authorized_published_apis(
            bearer_token=None,
            require_token=True,
            error_ttl_seconds=15.0,
        )
        == {}
    )
    assert calls["n"] == 0
