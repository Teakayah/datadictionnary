from __future__ import annotations

import streamlit as st
from streamlit_js_eval import streamlit_js_eval
import os
from urllib.parse import urlencode
from dotenv import load_dotenv
load_dotenv()  # must run before any src.* import so os.getenv() reads .env values

from src.auth import apply_demo_persona, check_auth, is_admin, is_pipeline_user, render_signin_page, sign_out  # noqa: E402
from src.demo.handoff import SESSION_COOKIE, redeem_demo_handoff, resolve_demo_session  # noqa: E402
from src.demo.personas import DEMO_PERSONAS  # noqa: E402
from src.ui.header import render_header, render_footer, LOGO_MARK_SVG  # noqa: E402

# ── Internationalisation (i18n) ───────────────────────────────────────────────



from src.i18n import t  # noqa: E402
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

st.set_page_config(
    page_title="Data Dictionary",
    page_icon="assets/favicon.png",
    layout="wide",
)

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

# The sync worker runs as a sidecar process (k8s/deployment-sync-worker.yaml,
# `python -m src.sync.daemon`). The Streamlit app only enqueues into
# user_data.pending_sync; draining + DR resync are no longer in-process.

if ENABLE_MOCK_AUTH and ENVIRONMENT == "development":
    _handoff_url = os.getenv("DD_DEMO_HANDOFF_PORTAL_URL", "").strip()
    _public_portal_url = os.getenv("DD_DEMO_HANDOFF_PORTAL_PUBLIC_URL", "").strip()
    _browser_session = (
        st.session_state.get("_dd_demo_shared_session", "") or st.context.cookies.get(SESSION_COOKIE, "")
    ) if _handoff_url else ""
    if _browser_session == st.session_state.get("_dd_demo_signed_out"):
        _browser_session = ""
    _has_handoff = _handoff_url and "demo_handoff" in st.query_params
    _shared_persona = resolve_demo_session(_browser_session, _handoff_url) if _browser_session and not _has_handoff else None
    if _has_handoff:
        _handoff_code = st.query_params["demo_handoff"]
        sign_out(clear_query_params=False)
        _handoff = redeem_demo_handoff(_handoff_code, _handoff_url)
        if _handoff is None:
            st.query_params.clear()
            st.warning(t("auth.demo_handoff_failed"))
        else:
            _persona_id, _handoff_table, _shared_session = _handoff
            apply_demo_persona(_persona_id)
            if _shared_session:
                st.session_state["_dd_demo_shared_session"] = _shared_session
            st.query_params.from_dict({"table": _handoff_table} if _handoff_table else {})
    elif _shared_persona:
        if st.session_state.get("_dd_demo_shared_session") != _browser_session:
            sign_out(clear_query_params=False)
            apply_demo_persona(_shared_persona)
            st.session_state["_dd_demo_shared_session"] = _browser_session
    elif st.session_state.get("_dd_demo_shared_session"):
        sign_out(clear_query_params=False)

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
        st.html(f'''
<div class="dd-header">
  <div class="dd-header-inner">
    <span class="dd-logo-link">
      {LOGO_MARK_SVG}
      <span class="dd-logo-text">{t("common.app_title")}</span>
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
            st.link_button(t("auth.signin_through_portal"), f"{_public_portal_url.rstrip('/')}/?{_return_query}")
        else:
            render_signin_page(mock=True)
        st.markdown("</div>", unsafe_allow_html=True)
        render_footer()
        st.stop()
else:
    check_auth()

# The viewport component triggers a rerun when it responds. Mount it after
# the sign-in code has been redeemed, the session set, and the URL cleaned.
if "viewport_height" not in st.session_state:
    _vh = streamlit_js_eval(js_expressions="window.innerHeight", key="_dd_vh")
    if _vh:
        st.session_state["viewport_height"] = int(_vh)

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
