from __future__ import annotations
"""Table detail cards, unified editorial dialog, and hardened data preview."""

import logging
import os
import re
import threading
from urllib.parse import quote, urlparse

import httpx
from platform_core.http_client import service_tls_context
import pandas as pd
import streamlit as st

from src.audit import (
    get_table_business_name_override,
    save_table_business_name,
    save_table_metadata,
)
import src.auth
from src.config import MAX_BUSINESS_NAME_LEN, MAX_DEFINITION_LEN, get_demo_preview_catalog_path, is_demo_mode
from src.db.queries import get_generated_demo_preview, get_select_authorized_table_names
from src.demo.data import DEMO_PREVIEW_ROWS
from src.i18n import t
from src.ui.cards._shared import _render_empty_state
from src.ui.css import VIS_WIDE_CSS

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_ORIG_HTTPX_POST = httpx.post
_PREVIEW_HTTP_LOCK = threading.Lock()
_PREVIEW_HTTP_CLIENT: httpx.Client | None = None


def _get_preview_http_client() -> httpx.Client:
    """Return a shared keep-alive ``httpx.Client`` for Table Data API live previews."""
    global _PREVIEW_HTTP_CLIENT
    with _PREVIEW_HTTP_LOCK:
        if _PREVIEW_HTTP_CLIENT is None or _PREVIEW_HTTP_CLIENT.is_closed:
            _PREVIEW_HTTP_CLIENT = httpx.Client(verify=service_tls_context(), timeout=10.0, trust_env=False)
        return _PREVIEW_HTTP_CLIENT


def _validate_table_metadata_inputs(description: str, steward_email: str) -> list[str]:
    """Return actionable field-level validation errors for table metadata."""
    errors: list[str] = []
    desc = (description or "").strip()
    stew = (steward_email or "").strip()
    if not desc and not stew:
        errors.append(t("detail.validation_metadata_required"))
    if len(desc) > MAX_DEFINITION_LEN:
        errors.append(
            t(
                "detail.validation_max_len",
                field=t("detail.table_description"),
                max_len=MAX_DEFINITION_LEN,
                actual=len(desc),
            )
        )
    if stew and not _EMAIL_RE.match(stew):
        errors.append(t("detail.invalid_email"))
    return errors


def _validate_friendly_name_inputs(
    name_en: str,
    name_fr: str,
    def_en: str,
    def_fr: str,
) -> list[str]:
    """Return actionable field-level validation errors for bilingual friendly names."""
    errors: list[str] = []
    n_en = (name_en or "").strip()
    n_fr = (name_fr or "").strip()
    d_en = (def_en or "").strip()
    d_fr = (def_fr or "").strip()
    if not any([n_en, n_fr, d_en, d_fr]):
        errors.append(t("detail.validation_friendly_name_required"))
    for label_key, val in (("detail.friendly_name_en", n_en), ("detail.friendly_name_fr", n_fr)):
        if len(val) > MAX_BUSINESS_NAME_LEN:
            errors.append(
                t(
                    "detail.validation_max_len",
                    field=t(label_key),
                    max_len=MAX_BUSINESS_NAME_LEN,
                    actual=len(val),
                )
            )
    for label_key, val in (("detail.friendly_definition_en", d_en), ("detail.friendly_definition_fr", d_fr)):
        if len(val) > MAX_DEFINITION_LEN:
            errors.append(
                t(
                    "detail.validation_max_len",
                    field=t(label_key),
                    max_len=MAX_DEFINITION_LEN,
                    actual=len(val),
                )
            )
    return errors


def _render_table_metadata_form(
    table_full_name: str,
    current_desc: str,
    current_steward: str,
    *,
    key_prefix: str = "",
) -> None:
    """Shared form body for table description and steward email."""
    new_desc = st.text_area(
        t("detail.table_description"),
        value=current_desc,
        placeholder=t("detail.table_desc_placeholder"),
        height=150,
        key=f"{key_prefix}meta_desc" if key_prefix else None,
    )
    new_stew = st.text_input(
        t("detail.steward_email"),
        value=current_steward,
        placeholder=t("detail.steward_email_placeholder"),
        key=f"{key_prefix}meta_steward" if key_prefix else None,
    )

    c1, c2 = st.columns([1, 1])
    with c1:
        save_key = f"{key_prefix}save_table_meta" if key_prefix else "save_table_meta"
        if st.button(t("common.save"), help=t("help.btn_common_save"), type="primary", use_container_width=True, key=save_key):
            errors = _validate_table_metadata_inputs(new_desc, new_stew)
            if errors:
                for err in errors:
                    st.error(err)
            else:
                try:
                    with st.spinner(t("common.saving")):
                        save_table_metadata(
                            table_full_name,
                            description=new_desc,
                            steward_email=new_stew,
                        )
                    st.toast(t("common.saved"))
                    st.rerun()
                except PermissionError:
                    st.error(t("detail.unauthorized"))
                except ValueError as e:
                    logging.warning("Validation failed for %s: %s", table_full_name, e)
                    st.error(str(e) or t("detail.validation_invalid_input"))
                except Exception as e:
                    logging.error("Save failed for %s: %s", table_full_name, e, exc_info=True)
                    st.error(t("common.error"))
    with c2:
        cancel_key = f"{key_prefix}cancel_table_meta" if key_prefix else None
        if st.button(t("common.cancel"), help=t("help.btn_common_cancel"), use_container_width=True, key=cancel_key):
            st.rerun()


def _render_table_friendly_name_form(
    table_full_name: str,
    current_name_en: str = "",
    current_name_fr: str = "",
    current_def_en: str = "",
    current_def_fr: str = "",
    *,
    key_prefix: str = "",
) -> None:
    """Shared form body for bilingual table friendly name and definition."""
    if not any([current_name_en, current_name_fr, current_def_en, current_def_fr]):
        try:
            override = get_table_business_name_override(table_full_name)
            current_name_en = override.get("business_name_en", "")
            current_name_fr = override.get("business_name_fr", "")
            current_def_en = override.get("business_definition_en", "")
            current_def_fr = override.get("business_definition_fr", "")
        except Exception as exc:
            logging.warning("Could not load existing friendly name for %s: %s", table_full_name, exc)

    if not src.auth.is_admin():
        st.info(t("detail.friendly_name_pending_notice"))

    new_name_en = st.text_input(
        t("detail.friendly_name_en"),
        value=current_name_en,
        placeholder=t("detail.friendly_name_en_placeholder"),
        key=f"{key_prefix}fn_en" if key_prefix else None,
    )
    new_name_fr = st.text_input(
        t("detail.friendly_name_fr"),
        value=current_name_fr,
        placeholder=t("detail.friendly_name_fr_placeholder"),
        key=f"{key_prefix}fn_fr" if key_prefix else None,
    )
    new_def_en = st.text_area(
        t("detail.friendly_definition_en"),
        value=current_def_en,
        height=120,
        placeholder=t("detail.friendly_definition_en_placeholder"),
        key=f"{key_prefix}fd_en" if key_prefix else None,
    )
    new_def_fr = st.text_area(
        t("detail.friendly_definition_fr"),
        value=current_def_fr,
        height=120,
        placeholder=t("detail.friendly_definition_fr_placeholder"),
        key=f"{key_prefix}fd_fr" if key_prefix else None,
    )

    c1, c2 = st.columns([1, 1])
    with c1:
        save_key = f"{key_prefix}save_friendly_name" if key_prefix else None
        if st.button(t("common.save"), help=t("help.btn_common_save"), type="primary", use_container_width=True, key=save_key):
            errors = _validate_friendly_name_inputs(new_name_en, new_name_fr, new_def_en, new_def_fr)
            if errors:
                for err in errors:
                    st.error(err)
            else:
                with st.spinner(t("common.saving")):
                    try:
                        save_table_business_name(
                            table_full_name,
                            new_name_en.strip(),
                            new_name_fr.strip(),
                            new_def_en.strip(),
                            new_def_fr.strip(),
                        )
                        st.toast(t("common.saved"))
                        st.rerun()
                    except PermissionError:
                        st.error(t("detail.unauthorized"))
                    except ValueError as e:
                        logging.warning("Validation error for %s: %s", table_full_name, e)
                        st.error(str(e) or t("detail.validation_invalid_input"))
                    except Exception as e:
                        logging.error("Friendly-name save failed for %s: %s", table_full_name, e, exc_info=True)
                        st.error(t("common.error"))
    with c2:
        cancel_key = f"{key_prefix}cancel_friendly_name" if key_prefix else None
        if st.button(t("common.cancel"), help=t("help.btn_common_cancel"), use_container_width=True, key=cancel_key):
            st.rerun()


@st.dialog(t("detail.edit_table_unified"), width="large")
def render_unified_table_editor(
    table_full_name: str,
    current_desc: str = "",
    current_steward: str = "",
    current_name_en: str = "",
    current_name_fr: str = "",
    current_def_en: str = "",
    current_def_fr: str = "",
) -> None:
    """Unified tabbed dialog for table metadata and bilingual friendly name."""
    st.markdown(f"**{table_full_name}**")
    tab_meta, tab_friendly = st.tabs([
        t("detail.editor_tab_metadata"),
        t("detail.editor_tab_friendly_name"),
    ])
    with tab_meta:
        _render_table_metadata_form(
            table_full_name,
            current_desc,
            current_steward,
            key_prefix="unified_meta_",
        )
    with tab_friendly:
        _render_table_friendly_name_form(
            table_full_name,
            current_name_en=current_name_en,
            current_name_fr=current_name_fr,
            current_def_en=current_def_en,
            current_def_fr=current_def_fr,
            key_prefix="unified_fn_",
        )


@st.dialog(t("detail.edit_table"), width="large")
def render_table_metadata_editor(table_full_name: str, current_desc: str, current_steward: str):
    """Editor for table-level metadata (description, steward)."""
    st.markdown(f"**{table_full_name}**")
    _render_table_metadata_form(table_full_name, current_desc, current_steward)


@st.dialog(t("detail.edit_friendly_name"), width="large")
def render_table_business_name_editor(
    table_full_name: str,
    current_name_en: str = "",
    current_name_fr: str = "",
    current_def_en: str = "",
    current_def_fr: str = "",
):
    """Editor for the bilingual table-level friendly name + definition."""
    st.markdown(f"**{table_full_name}**")
    _render_table_friendly_name_form(
        table_full_name,
        current_name_en=current_name_en,
        current_name_fr=current_name_fr,
        current_def_en=current_def_en,
        current_def_fr=current_def_fr,
    )


def _get_caller_bearer_token() -> str:
    """Extract the caller's Table-API-scoped delegated OAuth access token."""
    from platform_core.config import is_mock_auth_enabled  # noqa: PLC0415
    from src.platform_auth import browser_auth  # noqa: PLC0415

    explicit = st.session_state.get("table_api_token")
    if isinstance(explicit, str) and explicit.strip():
        return explicit.strip()

    auth = browser_auth()
    if auth is not None:
        scope = (
            os.getenv("PLATFORM_AUTH_TABLE_API_SCOPE", "").strip()
            or os.getenv("PLATFORM_AUTH_TABLE_SCOPE", "").strip()
        )
        session_id = st.context.cookies.get(auth.session_cookie, "")
        if not scope or not session_id:
            return ""
        result = auth.manager.acquire_token_silent(session_id, (scope,))
        return str(result["access_token"]) if result else ""

    if not is_mock_auth_enabled():
        return ""
    auth_token = st.session_state.get("auth_token")
    if isinstance(auth_token, dict):
        tok = str(auth_token.get("access_token") or "").strip()
        if tok:
            return tok
    elif isinstance(auth_token, str) and auth_token.strip():
        return auth_token.strip()
    alt = st.session_state.get("access_token")
    if isinstance(alt, str) and alt.strip():
        return alt.strip()
    return ""


def _fetch_live_preview_from_table_api(
    table_full_name: str,
    table_data_api_url: str,
    bearer_token: str,
) -> tuple[pd.DataFrame | None, str | None]:
    """Query caller-scoped Table Data API for a bounded 100-row sample.

    Returns (dataframe, error_locale_key). Never logs tokens or row values.
    """
    parts = [p.strip() for p in table_full_name.split(".")]
    if len(parts) != 3 or any(not p for p in parts):
        return None, "detail.preview_error"
    parsed = urlparse(table_data_api_url.strip())
    env = os.getenv("ENVIRONMENT", "production").strip().lower() or "production"
    allowed_schemes = ("http", "https") if env == "development" else ("https",)
    if parsed.scheme.lower() not in allowed_schemes or not parsed.netloc:
        logging.warning("Refusing invalid TABLE_DATA_API_URL for live preview (scheme=%r).", parsed.scheme)
        return None, "detail.preview_error"
    cat, sch, tbl = parts
    endpoint = (
        f"{table_data_api_url.strip().rstrip('/')}/api/v1/tables/"
        f"{quote(cat, safe='')}/{quote(sch, safe='')}/{quote(tbl, safe='')}/query"
    )
    headers = {
        "Authorization": f"Bearer {bearer_token}",
        "Accept": "application/json",
    }
    if httpx.post is _ORIG_HTTPX_POST:
        resp = _get_preview_http_client().post(endpoint, json={"page_size": 100}, headers=headers)
    else:
        resp = httpx.post(
            endpoint,
            json={"page_size": 100},
            headers=headers,
            timeout=10,
            trust_env=False,
        )
    if resp.status_code in (401, 403):
        return None, "detail.unauthorized"
    if resp.status_code != 200:
        logging.warning(
            "Table Data API preview returned HTTP %s for %s",
            resp.status_code,
            table_full_name,
        )
        return None, "detail.preview_error"
    payload = resp.json()
    if isinstance(payload, dict):
        rows = payload.get("rows")
        if rows is None:
            rows = payload.get("data", [])
    elif isinstance(payload, list):
        rows = payload
    else:
        rows = []
    return pd.DataFrame(rows or []), None


def render_data_sample(table_full_name: str):
    st.dialog(t("detail.data_sample"), width="large")(_render_data_sample)(table_full_name)


def _render_data_sample(table_full_name: str) -> None:
    st.markdown(VIS_WIDE_CSS, unsafe_allow_html=True)
    st.markdown(f"**{table_full_name}**")

    # Defense in depth: strictly require SELECT-level privilege (never BROWSE-only).
    groups = (
        tuple(st.session_state.get("user_groups", []))
        if st.session_state.get("user_groups") else ("none",)
    )
    active_group = st.session_state.get("group_filter")
    query_groups = (active_group,) if active_group in groups else groups

    try:
        demo_catalog = get_demo_preview_catalog_path()
        if demo_catalog:
            df = get_generated_demo_preview(demo_catalog, table_full_name, query_groups)
            if df is None:
                st.error(t("detail.unauthorized"))
                return
        elif table_full_name not in get_select_authorized_table_names(query_groups):
            st.error(t("detail.unauthorized"))
            return
        elif is_demo_mode():
            df = pd.DataFrame(DEMO_PREVIEW_ROWS.get(table_full_name, []))
        else:
            if os.getenv("ENABLE_LIVE_DATA_PREVIEW", "false").strip().lower() != "true":
                st.info(t("detail.preview_disabled"))
                return
            table_data_api_url = os.getenv("TABLE_DATA_API_URL", "").strip()
            if not table_data_api_url:
                st.info(t("detail.preview_api_unconfigured"))
                return
            caller_token = _get_caller_bearer_token()
            if not caller_token:
                st.warning(t("detail.preview_token_required"))
                return
            df, err_key = _fetch_live_preview_from_table_api(
                table_full_name,
                table_data_api_url,
                caller_token,
            )
            if err_key:
                st.error(t(err_key))
                return

        if df is not None and not df.empty:
            _preview_height = min(600, max(160, (len(df) + 1) * 35 + 16))
            st.dataframe(df, use_container_width=True, height=_preview_height)
        else:
            _render_empty_state("--", t("detail.preview_needs_data"))
    except Exception as e:
        logging.error(
            "Error fetching data sample for %s: %s", table_full_name, type(e).__name__,
        )
        st.error(t("detail.preview_error"))
