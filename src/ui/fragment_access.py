"""Recheck the Dictionary route and identity before partial Streamlit reruns."""
from __future__ import annotations

from collections.abc import Callable
import os
import time

import streamlit as st
from streamlit.errors import StreamlitAPIException

from src.auth import can_continue_authenticated_run
from src.demo.handoff import SESSION_COOKIE
from src.i18n import get_current_locale


def demo_session_ids() -> tuple[str, str]:
    raw_cookie = st.context.cookies.get(SESSION_COOKIE, "")
    cookie = raw_cookie if isinstance(raw_cookie, str) and raw_cookie.startswith("demo-session-") else ""
    browser_session = cookie or st.session_state.get("_dd_demo_shared_session", "")
    if browser_session == st.session_state.get("_dd_demo_signed_out"):
        browser_session = ""
    return cookie, browser_session


def demo_session_recently_verified(session_id: str) -> bool:
    return bool(
        session_id
        and st.session_state.get("authenticated")
        and st.session_state.get("_dd_demo_shared_session") == session_id
        and time.monotonic() - float(st.session_state.get("_dd_demo_session_verified_at") or 0.0) < 30.0
    )


def _identity_context() -> tuple:
    return (
        st.session_state.get("user_oid"), st.session_state.get("user_email"),
        st.session_state.get("_platform_browser_session"), st.session_state.get("_dd_demo_shared_session"),
        tuple(st.session_state.get("user_groups") or ()), st.session_state.get("group_filter"),
        get_current_locale(),
    )


def fragment_access_guard(tab: str, *, table: str | None = None) -> Callable[[], bool]:
    """Capture the full render's identity and route for follow-up interactions."""
    expected = _identity_context()

    def access_is_current() -> bool:
        if (
            _identity_context() != expected or st.query_params.get("tab", "search") != tab
            or "code" in st.query_params or "demo_handoff" in st.query_params
        ):
            return False
        if tab == "search" and (
            (st.query_params.get("table") or None) != table
            or st.session_state.get("dd_nav_select")
            or st.session_state.get("_dd_sticky_nav") not in (None, table)
        ):
            return False
        if os.getenv("ENABLE_MOCK_AUTH", "false").lower() != "true":
            return can_continue_authenticated_run()
        if os.getenv("ENVIRONMENT", "production").lower() != "development":
            return False
        if not st.session_state.get("authenticated"):
            return False
        if os.getenv("DD_DEMO_HANDOFF_PORTAL_URL", "").strip():
            _, session_id = demo_session_ids()
            if session_id or st.session_state.get("_dd_demo_shared_session"):
                return demo_session_recently_verified(session_id)
        return True

    return access_is_current


def render_guarded_fragment(render: Callable[[], None], access_is_current: Callable[[], bool] | None) -> None:
    """Run the current region alone while its route and authorization are valid."""
    if access_is_current is None:
        render()
        return

    first_render = True

    @st.fragment
    def region() -> None:
        nonlocal first_render
        if not first_render and not access_is_current():
            st.rerun()
            return
        first_render = False
        render()

    region()


def rerun_region() -> None:
    """Refresh the region after a mutation, including during a concurrent full run."""
    try:
        st.rerun(scope="fragment")
    except StreamlitAPIException:
        st.rerun()
