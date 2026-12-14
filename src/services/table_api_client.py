"""Optional Table Data API integration client for Discovery-to-API self-service UX."""
from __future__ import annotations

from typing import Any
import os

import streamlit as st
from platform_core.config import is_mock_auth_enabled
from platform_core.table_api_client import (
    build_consumer_snippets,
    clear_published_apis_cache,
    fetch_authorized_published_apis,
    get_table_api_base_url,
    request_api_publication,
)

from src.i18n import t

__all__ = [
    "build_consumer_snippets",
    "clear_published_apis_cache",
    "fetch_authorized_published_apis",
    "get_caller_table_api_token",
    "get_table_api_base_url",
    "render_table_api_section",
    "request_api_publication",
]


def get_caller_table_api_token() -> str | None:
    """Return a Table-API-scoped Entra bearer token for the signed-in caller.

    Outside mock-auth development mode, generic OIDC / Graph ``auth_token``
    values are never forwarded to ``table-data-api``.
    """
    try:
        explicit = st.session_state.get("table_api_token")
        if isinstance(explicit, str) and explicit.strip():
            return explicit.strip()

        from src.platform_auth import browser_auth  # noqa: PLC0415

        auth = browser_auth()
        scope = (
            os.getenv("PLATFORM_AUTH_TABLE_API_SCOPE", "").strip()
            or os.getenv("PLATFORM_AUTH_TABLE_SCOPE", "").strip()
        )
        if auth is not None and scope:
            sid = ""
            try:
                sid = st.context.cookies.get(auth.session_cookie, "")
            except Exception:
                sid = ""
            if not sid:
                raw_sid = st.session_state.get("_dd_msal_session_id")
                sid = raw_sid if isinstance(raw_sid, str) else ""
            if sid:
                result = auth.manager.acquire_token_silent(sid, (scope,))
                if isinstance(result, dict):
                    tok = str(result.get("access_token") or "").strip()
                    if tok:
                        return tok

        if is_mock_auth_enabled():
            mock_alt = st.session_state.get("access_token")
            if isinstance(mock_alt, str) and mock_alt.strip():
                return mock_alt.strip()
            auth_tok = st.session_state.get("auth_token")
            if isinstance(auth_tok, dict):
                access_tok = auth_tok.get("access_token")
                if isinstance(access_tok, str) and access_tok.strip():
                    return access_tok.strip()
            elif isinstance(auth_tok, str) and auth_tok.strip():
                return auth_tok.strip()
    except Exception:
        return None
    return None


def render_table_api_section(
    full_name: str,
    *,
    published_map: dict[str, dict[str, Any]],
    has_select: bool = True,
    columns: list[str] | None = None,
    bearer_token: str | None = None,
    base_url: str | None = None,
    key_prefix: str = "dd_api",
) -> None:
    """Render API Available snippet drawer OR Request API Publication action for a table."""
    resolved_base = (base_url if base_url is not None else get_table_api_base_url()).strip().rstrip("/")
    effective_token = bearer_token if bearer_token is not None else get_caller_table_api_token()
    summary = published_map.get(full_name)
    if summary is not None:
        snippets = build_consumer_snippets(summary, api_base_url=resolved_base)
        dep = str(summary.get("deprecation_status") or "active") == "deprecated"
        freshness = str(summary.get("freshness_at") or "—")
        badge_label = t("api_ux.deprecated_badge") if dep else t("api_ux.available_badge")
        with st.expander(f"{badge_label} · {snippets['capabilities']}", expanded=False):
            st.caption(t("api_ux.freshness_caption", freshness=freshness))
            st.caption(f"{t('api_ux.schema_label')}: `{snippets['schema_url']}`")
            st.code(snippets["curl"], language="bash")
            st.code(snippets["python"], language="python")
        return

    if not has_select or not resolved_base:
        return

    parts = full_name.split(".", 2)
    if len(parts) != 3:
        return
    with st.expander(t("api_ux.request_btn"), expanded=False):
        just = st.text_input(
            t("api_ux.request_justification"),
            key=f"{key_prefix}_just_{full_name}",
            placeholder=t("api_ux.request_placeholder"),
        )
        if st.button(t("api_ux.request_submit"), key=f"{key_prefix}_sub_{full_name}", type="primary"):
            if len(just.strip()) < 5:
                st.warning(t("api_ux.request_too_short"))
            else:
                ok, info = request_api_publication(
                    parts[0],
                    parts[1],
                    parts[2],
                    just,
                    requested_columns=columns,
                    bearer_token=effective_token,
                    base_url=resolved_base,
                )
                if ok:
                    st.success(t("api_ux.request_success", dataset_id=info))
                else:
                    st.error(t("api_ux.request_error", detail=info))
