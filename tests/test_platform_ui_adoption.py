"""Adoption and regression tests for ``platform_ui`` delegation and native Streamlit UI patterns."""

from __future__ import annotations

import ast
from pathlib import Path
from unittest.mock import MagicMock, patch

import httpx
from streamlit.testing.v1 import AppTest

from platform_ui.i18n import assert_locale_parity
from platform_ui.tokens import (
    DEFAULT_DARK_TOKENS as PLATFORM_DARK_TOKENS,
    DEFAULT_LIGHT_TOKENS as PLATFORM_LIGHT_TOKENS,
    TOKEN_KEYS,
)
from src.i18n import (
    format_date_locale,
    format_number,
    format_number_locale,
)
from src.ui.css import (
    BRAND_TOKEN_KEYS,
    DEFAULT_BRAND_PROFILE,
    DEFAULT_DARK_TOKENS,
    DEFAULT_LIGHT_TOKENS,
    VALID_THEME_MODES,
    _get_base_css,
    build_brand_theme_css,
    clear_brand_profile_cache,
    contrast_ratio,
    get_active_brand_profile,
    relative_luminance,
    validate_palette_contrast,
)
from src.ui.header import (
    LOGO_MARK_SVG,
    MS_LOGO_SVG,
    _build_brand_logo_html,
    build_header_observer_js,
)

REPO_ROOT = Path(__file__).resolve().parent.parent


def test_css_exports_and_contains_platform_ui_tokens_for_light_and_dark():
    assert BRAND_TOKEN_KEYS == TOKEN_KEYS
    assert DEFAULT_LIGHT_TOKENS == PLATFORM_LIGHT_TOKENS
    assert DEFAULT_DARK_TOKENS == PLATFORM_DARK_TOKENS

    light_css = build_brand_theme_css(DEFAULT_BRAND_PROFILE, "light")
    dark_css = build_brand_theme_css(DEFAULT_BRAND_PROFILE, "dark")
    system_css = build_brand_theme_css(DEFAULT_BRAND_PROFILE, "system")

    for key in TOKEN_KEYS:
        css_var = f"--{key.replace('_', '-')}"
        assert css_var in light_css
        assert css_var in dark_css
        assert css_var in system_css

    for val in PLATFORM_LIGHT_TOKENS.values():
        assert val.lower() in light_css.lower()
    for val in PLATFORM_DARK_TOKENS.values():
        assert val.lower() in dark_css.lower()
    assert "@media (prefers-color-scheme: dark)" in system_css


def test_wcag_aa_contrast_helpers_pass_for_default_palettes():
    passed, checks = validate_palette_contrast(DEFAULT_LIGHT_TOKENS, DEFAULT_DARK_TOKENS)
    assert passed is True, [c for c in checks if not c["passed"]]
    assert contrast_ratio("#14110C", "#FAF7F0") >= 4.5
    assert contrast_ratio("#F5F1E8", "#161412") >= 4.5
    assert 0.0 <= relative_luminance("#14110C") < relative_luminance("#FAF7F0") <= 1.0


def test_airgapped_mode_yields_no_external_font_urls(monkeypatch):
    monkeypatch.setenv("AIRGAPPED_MODE", "true")
    base_css = _get_base_css()
    theme_css = build_brand_theme_css(DEFAULT_BRAND_PROFILE, "system")

    assert "fonts.googleapis.com" not in base_css
    assert "fonts.gstatic.com" not in base_css
    assert "fonts.googleapis.com" not in theme_css
    assert "fonts.gstatic.com" not in theme_css
    assert "Palatino Linotype" in base_css


def test_brand_fallback_when_portal_is_unreachable(monkeypatch):
    clear_brand_profile_cache()
    monkeypatch.setenv("PORTAL_BASE_URL", "https://portal.unreachable.local")

    with patch(
        "platform_ui.theme.httpx.Client.get",
        side_effect=httpx.ConnectError("Portal unreachable"),
    ):
        profile = get_active_brand_profile()

    assert profile["company_name"] == DEFAULT_BRAND_PROFILE["company_name"]
    assert profile["light_tokens"] == DEFAULT_LIGHT_TOKENS
    assert profile["dark_tokens"] == DEFAULT_DARK_TOKENS


def test_brand_consumer_uses_httpx_and_resolves_relative_logo(monkeypatch):
    clear_brand_profile_cache()
    monkeypatch.setenv("PORTAL_BASE_URL", "https://portal.internal")

    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = {
        **DEFAULT_BRAND_PROFILE,
        "version": 7,
        "company_name": "Shared Portal Org",
        "logo_url": "/api/v1/brand/logo/crest.png",
        "logo_alt_en": "Shared Crest",
        "logo_alt_fr": "Blason partagé",
    }

    with patch("platform_ui.theme.httpx.Client.get", return_value=mock_resp) as mock_get:
        prof = get_active_brand_profile()

    mock_get.assert_called_once()
    assert prof["version"] == 7
    assert prof["company_name"] == "Shared Portal Org"
    assert prof["logo_url"] == "https://portal.internal/api/v1/brand/logo/crest.png"


def test_theme_system_light_dark_helpers():
    assert VALID_THEME_MODES == ("system", "light", "dark")

    def app():
        from src.ui.css import get_theme_mode, set_theme_mode

        set_theme_mode("dark")
        assert get_theme_mode() == "dark"
        set_theme_mode("light")
        assert get_theme_mode() == "light"
        set_theme_mode("system")
        assert get_theme_mode() == "system"

    at = AppTest.from_function(app).run()
    assert not at.exception


def test_i18n_delegation_and_locale_parity():
    assert_locale_parity(REPO_ROOT / "locale" / "en.json", REPO_ROOT / "locale" / "fr.json")
    assert format_number_locale(1234.5, locale="fr") == "1\u00a0234,50"
    assert format_number_locale(1234.5, locale="en") == "1,234.50"
    assert format_date_locale("2026-12-01", locale="fr") == "1 déc. 2026"

    with patch("src.i18n.st") as mock_st:
        mock_st.session_state = {"locale": "fr"}
        assert format_number(9876.5) == "9\u00a0876,50"


def test_header_delegates_brand_logo_and_guarded_observer():
    assert "Platform logo" in LOGO_MARK_SVG
    assert 'aria-hidden="true"' in MS_LOGO_SVG
    assert _build_brand_logo_html(DEFAULT_BRAND_PROFILE, "en") == LOGO_MARK_SVG

    logo_html = _build_brand_logo_html(
        {
            **DEFAULT_BRAND_PROFILE,
            "logo_url": "https://portal.internal/logo.png",
            "logo_alt_fr": "Logo FR",
        },
        "fr",
    )
    assert "platform-brand-logo" in logo_html
    assert 'alt="Logo FR"' in logo_html

    js = build_header_observer_js("dark")
    assert "window.__platformHeaderObserver" in js
    assert 'setAttribute("data-theme", "dark")' in js


def test_ast_scan_no_forbidden_imports_in_src_and_app():
    forbidden_everywhere = {"streamlit_js_eval", "streamlit_autorefresh"}
    forbidden_ui_deps = {"requests", "dotenv"}

    files_to_scan = [REPO_ROOT / "app.py", *(REPO_ROOT / "src").rglob("*.py")]
    ui_owned_roots = (
        REPO_ROOT / "app.py",
        REPO_ROOT / "src" / "i18n.py",
    )

    for path in files_to_scan:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        imported_modules: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    imported_modules.add(alias.name.split(".")[0])
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported_modules.add(node.module.split(".")[0])

        bad_global = imported_modules & forbidden_everywhere
        assert not bad_global, f"Forbidden import(s) {bad_global} found in {path}"

        is_ui_owned = path in ui_owned_roots or (
            REPO_ROOT / "src" / "ui" in path.parents
            or REPO_ROOT / "src" / "pages" in path.parents
        )
        if is_ui_owned:
            bad_ui = imported_modules & forbidden_ui_deps
            assert not bad_ui, f"Forbidden UI import(s) {bad_ui} found in {path}"


def test_demo_theme_handoff_helpers_and_sync(monkeypatch):
    import streamlit as st
    from src.demo import handoff
    from src.ui.css import set_theme_mode

    secret = "s" * 48
    monkeypatch.setenv("ENVIRONMENT", "development")
    monkeypatch.setenv("ENABLE_MOCK_AUTH", "true")
    monkeypatch.setenv("DD_DEMO_HANDOFF_SECRET", secret)

    session_id = "demo-session-" + ("A" * 43)
    code = "C" * 43

    class _FakeResp:
        def __init__(self, payload: dict):
            self._payload = payload

        def raise_for_status(self) -> None:
            return None

        def json(self) -> dict:
            return self._payload

    calls: list[tuple[str, dict]] = []

    def _fake_post(url: str, json=None, headers=None, timeout=None, trust_env=None):
        calls.append((url, json or {}))
        if url.endswith("/demo-handoff/redeem"):
            return _FakeResp({
                "persona": "finance",
                "table": "research_org.finance.encumbrances",
                "session": session_id,
                "theme_mode": "dark",
            })
        if url.endswith("/demo-session"):
            return _FakeResp({"persona": "finance", "theme_mode": "light"})
        if url.endswith("/demo-session/theme"):
            return _FakeResp({"theme_mode": (json or {}).get("theme_mode")})
        return _FakeResp({})

    monkeypatch.setattr(handoff.httpx, "post", _fake_post)

    assert handoff.redeem_demo_handoff(code, "http://portal:8000") == (
        "finance",
        "research_org.finance.encumbrances",
        session_id,
    )
    assert handoff.pop_demo_session_theme(session_id) == "dark"
    assert handoff.pop_demo_session_theme(session_id) is None

    assert handoff.resolve_demo_session(session_id, "http://portal:8000") == "finance"
    assert handoff.pop_demo_session_theme(session_id) == "light"

    fake_session = {"_dd_demo_shared_session": session_id}
    fake_qp: dict[str, str] = {}
    monkeypatch.setattr(st, "session_state", fake_session)
    monkeypatch.setattr(st, "query_params", fake_qp)
    monkeypatch.setenv("DD_DEMO_HANDOFF_PORTAL_URL", "http://portal:8000")

    set_theme_mode("dark")
    assert fake_session["theme_mode"] == "dark"
    assert any(u.endswith("/demo-session/theme") and p == {"session": session_id, "theme_mode": "dark"} for u, p in calls)
