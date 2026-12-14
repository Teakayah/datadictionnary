from __future__ import annotations

import streamlit as st
import html as _html
import os
import time
from urllib.parse import urlencode

from pathlib import Path
from platform_ui.chrome import append_theme_query_param, build_header_observer_js, format_brand_title
from platform_ui.icons import get_favicon_data_uri
from src.auth import apply_demo_persona, check_auth, is_admin, is_pipeline_user, render_signin_page, sign_out  # noqa: E402
from src.demo.handoff import (  # noqa: E402
    SESSION_COOKIE,
    pop_demo_session_theme,
    redeem_demo_handoff,
    resolve_demo_session,
    was_last_exchange_transient_error,
)
from src.demo.personas import DEMO_PERSONAS  # noqa: E402
from src.ui.header import render_header, render_footer, LOGO_MARK_SVG  # noqa: E402

# ── Internationalisation (i18n) ───────────────────────────────────────────────



from src.i18n import get_current_locale, t  # noqa: E402
from src.config import (  # noqa: E402
    MOCK_DEPT,
    pipelines_enabled,
)
# Runtime flags kept as inline reads so per-test env overrides are picked up
# on every AppTest execution without hitting the src.config module cache.
ENABLE_MOCK_AUTH = os.getenv("ENABLE_MOCK_AUTH", "false").lower() == "true"
ENVIRONMENT      = os.getenv("ENVIRONMENT", "production").lower()

# Defense-in-depth: refuse to start if mock auth is on outside development.
# A single env-var typo would otherwise expose the auth bypass in prod.
if ENABLE_MOCK_AUTH and ENVIRONMENT != "development":
    raise RuntimeError(
        f"ENABLE_MOCK_AUTH=true requires ENVIRONMENT=development "
        f"(got ENVIRONMENT={ENVIRONMENT!r}). Refusing to start."
    )

_LOCAL_FAVICON = Path(__file__).resolve().parent / "assets" / "favicon.png"
_PAGE_ICON = get_favicon_data_uri() or (str(_LOCAL_FAVICON) if _LOCAL_FAVICON.exists() else None)
st.set_page_config(
    page_title="Data Dictionary",
    page_icon=_PAGE_ICON,
    layout="wide",
)

# Resolve demo handoff / shared session BEFORE render_css() so Portal theme applies on first pass without st.rerun().
_handoff_url = ""
_public_portal_url = ""
_handoff_failed = False
if ENABLE_MOCK_AUTH and ENVIRONMENT == "development":
    _handoff_url = os.getenv("DD_DEMO_HANDOFF_PORTAL_URL", "").strip()
    _public_portal_url = os.getenv("DD_DEMO_HANDOFF_PORTAL_PUBLIC_URL", "").strip()
    _raw_cookie_session = st.context.cookies.get(SESSION_COOKIE, "") if _handoff_url else ""
    _cookie_session = (
        _raw_cookie_session
        if isinstance(_raw_cookie_session, str) and _raw_cookie_session.startswith("demo-session-")
        else ""
    )
    _browser_session = (
        _cookie_session or st.session_state.get("_dd_demo_shared_session", "")
    ) if _handoff_url else ""
    if _browser_session == st.session_state.get("_dd_demo_signed_out"):
        _browser_session = ""
    _has_handoff = _handoff_url and "demo_handoff" in st.query_params
    _now_mono = time.monotonic()
    _already_verified = bool(
        _browser_session
        and not _has_handoff
        and st.session_state.get("authenticated")
        and st.session_state.get("_dd_demo_shared_session") == _browser_session
        and (_now_mono - float(st.session_state.get("_dd_demo_session_verified_at") or 0.0)) < 30.0
    )
    if _already_verified:
        _shared_persona = None
    else:
        _shared_persona = (
            resolve_demo_session(_browser_session, _handoff_url)
            if _browser_session and not _has_handoff
            else None
        )
    _portal_theme: str | None = None
    if _has_handoff:
        _handoff_code = st.query_params["demo_handoff"]
        _handoff = redeem_demo_handoff(_handoff_code, _handoff_url)
        if _handoff is not None:
            sign_out(clear_query_params=False)
            _persona_id, _handoff_table, _shared_session = _handoff
            apply_demo_persona(_persona_id)
            if _shared_session:
                st.session_state["_dd_demo_shared_session"] = _shared_session
                st.session_state["_dd_demo_session_verified_at"] = time.monotonic()
                _portal_theme = pop_demo_session_theme(_shared_session)
            st.query_params.from_dict({"table": _handoff_table} if _handoff_table else {})
        else:
            _fallback_persona = (
                resolve_demo_session(_cookie_session, _handoff_url) if _cookie_session else None
            )
            if _fallback_persona:
                _portal_theme = pop_demo_session_theme(_cookie_session)
                st.session_state["_dd_demo_session_verified_at"] = time.monotonic()
                if (
                    not st.session_state.get("authenticated")
                    or st.session_state.get("_dd_demo_shared_session") != _cookie_session
                ):
                    sign_out(clear_query_params=False)
                    apply_demo_persona(_fallback_persona)
                    st.session_state["_dd_demo_shared_session"] = _cookie_session
                _keep_table = st.query_params.get("table", "")
                st.query_params.from_dict({"table": _keep_table} if _keep_table else {})
            else:
                sign_out(clear_query_params=False)
                st.query_params.clear()
                _handoff_failed = True
    elif _shared_persona:
        _portal_theme = pop_demo_session_theme(_browser_session)
        st.session_state["_dd_demo_session_verified_at"] = time.monotonic()
        if st.session_state.get("_dd_demo_shared_session") != _browser_session:
            sign_out(clear_query_params=False)
            apply_demo_persona(_shared_persona)
            st.session_state["_dd_demo_shared_session"] = _browser_session
    elif not _already_verified and st.session_state.get("_dd_demo_shared_session"):
        st.session_state.pop("_dd_demo_session_verified_at", None)
        if not was_last_exchange_transient_error():
            sign_out(clear_query_params=False)

    _cookie_theme = st.context.cookies.get("platform_theme_mode")
    _has_cookie_theme = (
        isinstance(_cookie_theme, str)
        and _cookie_theme.strip().lower() in ("system", "light", "dark")
    )
    if (
        _portal_theme in ("light", "dark")
        and not st.session_state.get("_platform_theme_explicit")
        and not _has_cookie_theme
        and not st.session_state.get("_dd_portal_theme_synced")
    ):
        st.session_state["_dd_portal_theme_synced"] = True
        st.session_state["_platform_theme_mode"] = _portal_theme
        st.session_state["theme_mode"] = _portal_theme
        st.session_state["_platform_theme_sync_cookie"] = True

# ── Design system CSS ──────────────────────────────────────────────────────────
from src.ui.css import render_css  # noqa: E402
render_css()  # inject design-system CSS on every render

from src.personalization import (  # noqa: E402
    _sync_prefs_to_session
)

# render_header, render_footer imported from src.ui.header

# ── Databricks query helper ────────────────────────────────────────────────────
# ── DuckDB local-cache adapter ────────────────────────────────────────────────
# When DUCKDB_PATH points to an existing file (written by the sync job), all
# read queries and app writes are served locally — no network round-trip.
# The adapter translates the existing %(name)s pyformat SQL into DuckDB's
# $name named-parameter style so no query code needs to change.


# _user_oid, _pref_*, _sync_prefs_to_session imported from src.personalization (Phase 7)
# is_admin imported from src.auth (Phase 5)


# export_schema_to_csv imported from src.db.queries


from src.ui.cards.discovery import render_discovery  # noqa: E402
from src.ui.cards.health import render_health  # noqa: E402
from src.ui.cards.admin import render_admin_page  # noqa: E402
from src.ui.cards.pipelines import render_pipelines_page  # noqa: E402
from src.pages.catalog import render_catalog_browser  # noqa: E402
from src.pages.glossary import render_glossary  # noqa: E402
from src.pages.search import render_search_page  # noqa: E402

# The sync worker runs as a dedicated sidecar/worker process (`python -m src.sync.daemon`).
# The Streamlit app only enqueues writes; draining + RO snapshot rebuilds run out-of-process.

if ENABLE_MOCK_AUTH and ENVIRONMENT == "development":
    if _handoff_failed:
        st.warning(t("auth.demo_handoff_failed"))

    if "authenticated" not in st.session_state:
        st.session_state.authenticated = False
    if "bookmarks" not in st.session_state:
        st.session_state.bookmarks = set()
    if "col_bookmarks" not in st.session_state:
        st.session_state.col_bookmarks = set()
    if "recent_views" not in st.session_state:
        st.session_state.recent_views = []
    if not st.session_state.get("_prefs_loaded"):
        _sync_prefs_to_session()
        st.session_state["_prefs_loaded"] = True

    # Auto-login from a URL param — used by screenshot scripts and load tests
    if not _handoff_url and st.query_params.get("mock_login") == "true" and not st.session_state.authenticated:
        _ql_dept = st.query_params.get("mock_dept", MOCK_DEPT).lower()
        apply_demo_persona(_ql_dept if _ql_dept in DEMO_PERSONAS else "admin")

    if not st.session_state.get("authenticated"):
        from src.ui.css import get_active_brand_profile, get_theme_mode
        _unauth_profile = get_active_brand_profile()
        _unauth_title = format_brand_title(t("common.app_title"), _unauth_profile)
        _unauth_theme = get_theme_mode(_unauth_profile)
        st.html(f'''
<div class="dd-header" data-theme="{_html.escape(str(_unauth_theme), quote=True)}">
  <div class="dd-header-inner">
    <span class="dd-logo-link">
      {LOGO_MARK_SVG}
      <span class="dd-logo-text">{_html.escape(str(_unauth_title))}</span>
      <span class="dd-pill">{t("common.beta")}</span>
    </span>
  </div>
</div>
''')
        st.markdown('<div class="dd-page" role="main" aria-live="polite">', unsafe_allow_html=True)
        if _handoff_url and _public_portal_url:
            _return_query = urlencode({
                "open_dictionary": "1",
                "table": st.query_params.get("table", ""),
            })
            _return_url = append_theme_query_param(
                f"{_public_portal_url.rstrip('/')}/?{_return_query}",
                _unauth_theme,
            ) or f"{_public_portal_url.rstrip('/')}/?{_return_query}"
            st.link_button(t("auth.signin_through_portal"), _return_url)
        else:
            render_signin_page(mock=True)
        st.markdown("</div>", unsafe_allow_html=True)
        st.html(
            build_header_observer_js(
                _unauth_theme,
                locale=get_current_locale(),
                page_title=_unauth_title,
                enable_search_shortcut=False,
                persist_cookie=False,
            ),
            unsafe_allow_javascript=True,
        )
        render_footer()
        st.stop()
else:
    check_auth()

st.session_state.setdefault("viewport_height", 800)

# ── Authenticated: header with user ───────────────────────────────────────────
current_tab = st.query_params.get("tab", "search")
render_header(
    user_name=st.session_state.get("user_name", ""),
    active_tab=current_tab,
    show_admin=is_admin(),
    show_pipelines=pipelines_enabled() and (is_pipeline_user() or is_admin()),
)
st.markdown('<div class="dd-page" role="main" aria-live="polite">', unsafe_allow_html=True)

groups = tuple(st.session_state.get("user_groups", [])) if st.session_state.get("user_groups") else ("none",)
active_group = st.session_state.get("group_filter")
if active_group and active_group != "SELECT_ALL_USERS" and active_group not in groups:
    st.session_state.pop("group_filter", None)
    active_group = None
query_groups = (active_group,) if active_group else groups


# Detect tab change — clear transient state so edits don't bleed across tabs
_prev_tab = st.session_state.get("_dd_current_tab")
if _prev_tab is not None and _prev_tab != current_tab:
    st.session_state.pop("dd_col_edit_mode", None)
    for k in [k for k in st.session_state if str(k).startswith("dd_comment_open_")]:
        del st.session_state[k]
    if current_tab != "search":
        st.query_params.pop("table", None)
st.session_state["_dd_current_tab"] = current_tab

if current_tab == "search":
    render_search_page(groups if st.query_params.get("table") else query_groups)
elif current_tab == "catalog":
    render_catalog_browser(groups)
elif current_tab == "glossary":
    render_glossary(query_groups)
elif current_tab == "discovery":
    render_discovery(query_groups)
elif current_tab == "health":
    render_health(groups)
elif current_tab == "pipelines":
    render_pipelines_page()
elif current_tab == "admin":
    render_admin_page()

st.markdown("</div>", unsafe_allow_html=True)
render_footer()
