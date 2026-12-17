"""Regression tests for datadictionnary performance optimizations."""
from __future__ import annotations

import time
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from pathlib import Path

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


def test_header_wiring_uses_single_delegated_click_guard():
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
    assert "__ddHeaderDelegatedClick" in captured_html[0]
    assert "__ddHeaderTabMap" in captured_html[0]
    assert "MutationObserver" not in captured_html[0]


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

    at = AppTest.from_file(Path(__file__).resolve().parents[1] / "app.py", default_timeout=15)
    at.session_state["_dd_demo_shared_session"] = session_id
    at.session_state["_dd_demo_session_verified_at"] = time.monotonic()
    at.session_state["authenticated"] = True
    at.session_state["bookmarks"] = set()
    at.session_state["col_bookmarks"] = set()
    at.session_state["recent_views"] = []
    at.session_state["_prefs_loaded"] = True
    at.session_state["user_name"] = "Finance User"
    at.session_state["user_groups"] = ["finance_group"]
    at.query_params["tab"] = "catalog"

    with (
        patch("src.demo.handoff.resolve_demo_session", side_effect=fake_resolve),
        patch("src.demo.handoff.pop_demo_session_theme", return_value=None),
        patch("src.pages.catalog.render_catalog_browser"),
    ):
        at.run()

    assert not at.exception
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


def test_write_behind_read_merged_caches_by_epoch_and_invalidates_on_write(tmp_path):
    from platform_core.db import build_snapshot_db
    from platform_core.outbox import utc_now_iso
    from platform_core.redis_client import InMemoryRedisClient
    from src.db.write_behind import DictionaryWriteBehindRuntime

    snap = tmp_path / "ro_snap.duckdb"
    build_snapshot_db(
        snap,
        {
            "site_settings": [
                {"key": "editing_enabled", "value": "1", "updated_at": "2026-01-01T00:00:00Z", "updated_by": "a@b.com"}
            ]
        },
        utc_now_iso(),
        generation=0,
    )
    rt = DictionaryWriteBehindRuntime(redis_client=InMemoryRedisClient(), snapshot_path=snap)
    with patch.object(rt.snapshot, "read_table_with_generation", wraps=rt.snapshot.read_table_with_generation) as m_snap:
        first = rt.read_merged("site_settings")
        second = rt.read_merged("site_settings", pk_value="editing_enabled")
        assert len(first) == 1
        assert len(second) == 1 and second[0]["value"] == "1"
        assert m_snap.call_count == 1

        rt.upsert("site_settings", {"key": "editing_enabled", "value": "0"}, actor="a@b.com")
        third = rt.read_merged("site_settings", pk_value="editing_enabled")
        assert third[0]["value"] == "0"
        assert m_snap.call_count == 2
        rt.snapshot.close()


def test_sync_prefs_to_session_single_read_merged_call(monkeypatch):
    from src import personalization as pers

    monkeypatch.setattr(pers, "is_demo_mode", lambda: False)
    monkeypatch.setattr(pers, "write_behind_active", lambda: True)
    fake_rt = MagicMock()
    fake_rt.read_merged.return_value = [
        {"user_oid": "u1", "table_full_name": "cat.sch.t1", "pref_type": "bookmark", "last_interacted": "2026-01-02T00:00:00Z"},
        {"user_oid": "u1", "table_full_name": "cat.sch.t2::col1", "pref_type": "col_bookmark", "last_interacted": "2026-01-02T00:00:00Z"},
        {"user_oid": "u1", "table_full_name": "cat.sch.t3", "pref_type": "recent", "last_interacted": "2026-01-03T00:00:00Z"},
        {"user_oid": "other", "table_full_name": "cat.sch.t9", "pref_type": "bookmark", "last_interacted": "2026-01-04T00:00:00Z"},
    ]
    monkeypatch.setattr(pers, "get_write_behind_runtime", lambda: fake_rt)

    class _SessionDict(dict):
        def __getattr__(self, name):
            try:
                return self[name]
            except KeyError as exc:
                raise AttributeError(name) from exc

        def __setattr__(self, name, value):
            self[name] = value

    fake_session = _SessionDict({"user_oid": "u1"})
    with patch.object(pers.st, "session_state", fake_session) as ss:
        pers._sync_prefs_to_session()
        assert fake_rt.read_merged.call_count == 1
        assert ss.bookmarks == {"cat.sch.t1"}
        assert ss.col_bookmarks == {"cat.sch.t2::col1"}
        assert ss.recent_views == ["cat.sch.t3"]


def test_compute_live_completeness_uses_preloaded_dataframe():
    import pandas as pd
    from src.ui.cards._shared import _compute_live_completeness

    cols_df = pd.DataFrame([
        {"column_name": "c1", "data_type": "INT", "comment": "Defined in UC"},
        {"column_name": "c2", "data_type": "STRING", "comment": ""},
        {"column_name": "c3", "data_type": "STRING", "comment": None},
        {"column_name": "c4", "data_type": "STRING", "comment": ""},
    ])
    with patch("src.ui.cards._shared.run_query") as mock_q:
        score = _compute_live_completeness(
            "cat.sch.tbl",
            cols_df=cols_df,
            col_overrides={"c3": {"definition": "Defined via override"}},
        )
    assert score == 50.0
    mock_q.assert_not_called()


def test_app_applies_demo_handoff_theme_before_render_css_without_rerun(monkeypatch):
    import streamlit as st

    monkeypatch.setenv("ENABLE_MOCK_AUTH", "true")
    monkeypatch.setenv("ENVIRONMENT", "development")
    monkeypatch.setenv("DD_DEMO_HANDOFF_PORTAL_URL", "http://portal.local:8000")
    monkeypatch.setenv("DD_DEMO_HANDOFF_PORTAL_PUBLIC_URL", "http://localhost:8000")

    session_id = "demo-session-" + ("b" * 43)
    observed: list[tuple[str, str | None]] = []
    orig_render_css = css.render_css
    orig_rerun = st.rerun
    rerun_calls = {"n": 0}

    def _recording_render_css():
        observed.append(("render_css", st.session_state.get("_platform_theme_mode")))
        return orig_render_css()

    def _recording_rerun(*args, **kwargs):
        rerun_calls["n"] += 1
        return orig_rerun(*args, **kwargs)

    at = AppTest.from_file(Path(__file__).resolve().parents[1] / "app.py", default_timeout=15)
    at.query_params["demo_handoff"] = "code-123"
    at.query_params["tab"] = "catalog"

    with (
        patch("src.demo.handoff.redeem_demo_handoff", return_value=("finance", "research_org.finance.encumbrances", session_id)),
        patch("src.demo.handoff.pop_demo_session_theme", return_value="dark"),
        patch("src.ui.css.render_css", side_effect=_recording_render_css),
        patch("src.personalization._sync_prefs_to_session"),
        patch.object(st, "rerun", side_effect=_recording_rerun),
        patch("src.pages.search.render_search_page"),
    ):
        at.run()

    assert not at.exception
    assert observed == [("render_css", "dark")]
    assert rerun_calls["n"] == 0
    assert at.session_state["_platform_theme_mode"] == "dark"
    assert at.session_state["_platform_theme_sync_cookie"] is True


def test_api_tables_cache_hit_returns_json_response(monkeypatch):
    import asyncio
    from fastapi.responses import JSONResponse
    from src.api.routers import tables as api_tables

    cached_rows = [{"full_name": "c.s.t", "catalog_name": "c", "schema_name": "s", "table_name": "t"}]

    class _FakeRedisCache:
        @staticmethod
        def normalize_groups(g):
            return tuple(sorted(g))

        @staticmethod
        async def get_cache_epoch():
            return 1

        @staticmethod
        def cache_key(*parts):
            return ":".join(str(p) for p in parts)

        @staticmethod
        async def get(_key):
            return cached_rows

    monkeypatch.setattr(api_tables, "redis_cache", _FakeRedisCache())
    resp = asyncio.run(api_tables.list_tables(user=SimpleNamespace(groups=["fin"])))
    assert isinstance(resp, JSONResponse)
    assert resp.status_code == 200
    assert b'"full_name":"c.s.t"' in resp.body


def test_generated_demo_preview_reuses_ro_connection_and_handles_missing_sample(tmp_path):
    import duckdb
    from src.db.queries import clear_preview_connection_cache, get_generated_demo_preview

    path = tmp_path / "preview-cache.duckdb"
    with duckdb.connect(str(path)) as conn:
        conn.execute(
            """
            CREATE SCHEMA dictionary_cache;
            CREATE SCHEMA finance;
            CREATE TABLE finance.encumbrances AS SELECT range AS encumbrance_id FROM range(50);
            CREATE TABLE dictionary_cache.tables_metadata AS
            SELECT * FROM (VALUES
                ('research_org.finance.encumbrances', 'finance', 'encumbrances'),
                ('research_org.finance.missing_tbl', 'finance', 'missing_tbl')
            ) AS m(full_name, schema_name, table_name);
            CREATE TABLE dictionary_cache.permissions_cache AS
            SELECT * FROM (VALUES
                ('research_org.finance.encumbrances', 'finance_group', 'SELECT'),
                ('research_org.finance.missing_tbl', 'finance_group', 'SELECT')
            ) AS p(table_full_name, principal, privilege);
            """
        )

    clear_preview_connection_cache()
    try:
        with patch("duckdb.connect", wraps=duckdb.connect) as mock_connect:
            df1 = get_generated_demo_preview(str(path), "research_org.finance.encumbrances", ("finance_group",))
            df2 = get_generated_demo_preview(str(path), "research_org.finance.encumbrances", ("finance_group",))
            missing = get_generated_demo_preview(str(path), "research_org.finance.missing_tbl", ("finance_group",))
            denied = get_generated_demo_preview(str(path), "research_org.finance.encumbrances", ("hr_group",))

        assert mock_connect.call_count == 1
        assert df1 is not None and len(df1) == 50
        assert df2 is not None and len(df2) == 50
        assert missing is not None and missing.empty
        assert denied is None
    finally:
        clear_preview_connection_cache()
