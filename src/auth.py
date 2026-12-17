"""Authentication and authorization logic.

Handles Microsoft Entra ID (OIDC) via MSAL, mock authentication for development,
and role-based access control (RBAC) checks.

Public API:
    get_msal_app()         — cached MSAL ConfidentialClientApplication singleton
    render_signin_page()   — two-column editorial sign-in layout
    check_auth()           — main auth gate (OIDC flow + session init)
    is_power_user()        — True if user is in EDITOR_GROUPS
    is_admin()             — True if user is in ADMIN_GROUPS

Dependencies: msal, streamlit, src.config, src.i18n, src.ui.header
ENABLE_MOCK_AUTH and ENVIRONMENT are NOT imported here — they are inline
os.getenv() reads in app.py so per-test env overrides work correctly.

Redirect-loop hardening
-----------------------
Three failure modes are guarded against:

1. Stale ?code in URL — query params are cleared on EVERY code-processing
   attempt (success or failure) so a second render never retries a spent code.

2. Token expiry — on each render the stored access token's expiry is checked.
   If it is within TOKEN_REFRESH_BUFFER_S of expiry, acquire_token_silent() is
   attempted first; if that fails the session is cleared for a clean re-auth.

3. State/nonce mismatch on session loss — the error path now clears params
   before stopping so the user lands on a clean sign-in page rather than an
   error loop.
"""
from __future__ import annotations
from typing import Optional
import hmac
import html
import logging
import functools
import json
import os
import secrets
import time
from urllib.parse import parse_qs, urlencode, urlsplit

from platform_core.config import get_environment

import msal
import streamlit as st
from platform_core.auth import (
    RedisMSALSessionManager,
    sanitize_return_to,
)
from platform_core.redis_client import get_redis_client
from platform_ui.state import run_async

from src.config import (
    CLIENT_ID, AUTHORITY, CLIENT_SECRET, SCOPE, REDIRECT_URI, TENANT_ID, MOCK_DEPT, is_demo_mode,
)
from src.demo.personas import DEMO_PERSONAS
from src.i18n import t
from src.platform_auth import browser_auth
from src.ui.header import render_footer, MS_LOGO_SVG

# Trigger a silent token refresh this many seconds before actual expiry.
TOKEN_REFRESH_BUFFER_S = 300  # 5 minutes

_SESSION_MANAGERS: dict[tuple[str, str, str, str, str], RedisMSALSessionManager] = {}


def _build_msal_app_factory(**kwargs):
    return msal.ConfidentialClientApplication(
        kwargs["client_id"],
        authority=kwargs["authority"],
        client_credential=kwargs["client_credential"],
        token_cache=kwargs["token_cache"],
    )


def get_session_manager() -> RedisMSALSessionManager:
    """Return a ``RedisMSALSessionManager`` scoped to the current Entra config."""
    redis_url = os.getenv("REDIS_URL", "").strip()
    env = get_environment()
    key = (
        str(CLIENT_ID or ""),
        str(AUTHORITY or ""),
        str(CLIENT_SECRET or ""),
        str(TENANT_ID or ""),
        f"{env}:{redis_url}",
    )
    mgr = _SESSION_MANAGERS.get(key)
    if mgr is None:
        allow_mem = env == "development" or "PYTEST_CURRENT_TEST" in os.environ
        redis_client = get_redis_client(
            redis_url or None,
            allow_in_memory_fallback=allow_mem,
            password=os.getenv("REDIS_PASSWORD") or None,
            ssl_ca_certs=os.getenv("REDIS_TLS_CA_FILE") or None,
        )
        mgr = RedisMSALSessionManager(
            redis_client=redis_client,
            client_id=CLIENT_ID or "",
            client_secret=CLIENT_SECRET or "",
            tenant_id=TENANT_ID or "",
            authority=AUTHORITY,
            key_prefix="ddic",
            msal_app_factory=_build_msal_app_factory,
        )
        _SESSION_MANAGERS[key] = mgr
    return mgr


def _load_session_token_cache():
    """Load the per-session MSAL SerializableTokenCache from Redis via RedisMSALSessionManager."""
    mgr = get_session_manager()
    sid = st.session_state.get("_dd_msal_session_id")
    serialized = None
    if isinstance(sid, str) and sid:
        record = mgr._get_session_record(sid)
        if isinstance(record, dict):
            serialized = record.get("msal_cache")
    if not serialized:
        legacy = st.session_state.get("_msal_token_cache")
        if isinstance(legacy, str) and legacy:
            serialized = legacy
    try:
        return mgr._deserialize_cache(serialized)
    except Exception as exc:
        logging.warning("Failed to deserialize session MSAL token cache: %s", exc)
        return msal.SerializableTokenCache()


def _persist_session_token_cache(msal_app) -> None:
    """Persist the per-session MSAL token cache into Redis via RedisMSALSessionManager."""
    cache = getattr(msal_app, "token_cache", None)
    if cache is None or not hasattr(cache, "serialize"):
        return
    if not getattr(cache, "has_state_changed", True):
        return
    serialized = cache.serialize()
    if not isinstance(serialized, str):
        return
    mgr = get_session_manager()
    sid = st.session_state.get("_dd_msal_session_id")
    user_info = {
        "oid": st.session_state.get("user_oid") or "",
        "home_account_id": st.session_state.get("home_account_id") or "",
        "email": st.session_state.get("user_email") or "",
        "name": st.session_state.get("user_name") or "",
        "groups": st.session_state.get("user_groups") or [],
    }
    if isinstance(sid, str) and sid:
        record = mgr._get_session_record(sid)
        if isinstance(record, dict):
            record["msal_cache"] = serialized
            for k, v in user_info.items():
                if v:
                    record[k] = v
            mgr.redis.set(
                mgr._session_key(sid),
                json.dumps(record),
                ex=mgr.session_ttl_seconds,
            )
            return
    sid = mgr.create_session(
        user_info=user_info,
        token_cache=cache,
        return_to=st.session_state.get("_post_login_return_to"),
    )
    st.session_state["_dd_msal_session_id"] = sid


def get_msal_app():
    """Build a per-session MSAL ConfidentialClientApplication via RedisMSALSessionManager."""
    mgr = get_session_manager()
    cache = _load_session_token_cache()
    return mgr._build_msal_app(cache)


def _clear_msal_app_cache() -> None:
    sid = st.session_state.pop("_dd_msal_session_id", None)
    if isinstance(sid, str) and sid:
        get_session_manager().delete_session(sid)
    st.session_state.pop("_msal_token_cache", None)


get_msal_app.clear = _clear_msal_app_cache


def _clear_auth_session() -> None:
    """Wipe all auth-related session keys so the next render starts clean.

    Also drops the user's entry from the Graph groups cache so a fresh
    sign-in re-fetches their group membership instead of reading a stale
    1h-cached list. This is the piece that makes "sign out, sign back in"
    actually pick up new Entra group assignments.
    """
    user_oid = st.session_state.get("user_oid", "")
    if user_oid:
        from src.auth_graph import clear_groups_cache  # noqa: PLC0415
        clear_groups_cache(user_oid)
    sid = st.session_state.pop("_dd_msal_session_id", None)
    if isinstance(sid, str) and sid:
        get_session_manager().delete_session(sid)
    for key in ("auth_token", "token_expires_at", "authenticated",
                "user_groups", "user_name", "user_email", "user_oid",
                "home_account_id", "_msal_token_cache", "_groups_overage",
                "_post_login_query_params", "_post_login_return_to",
                "oauth_state", "oauth_nonce", "_prefs_loaded", "_platform_browser_session"):
        st.session_state.pop(key, None)


def sign_out(*, clear_query_params: bool = True) -> None:
    """Sign out the current user and reset auth/navigation session state."""
    auth = browser_auth()
    if auth is not None:
        auth.manager.delete_session(st.context.cookies.get(auth.session_cookie, ""))
    _clear_auth_session()
    for key in (
        "group_filter",
        "_dd_sticky_nav",
        "dd_nav_select",
        "dd_search_override",
        "catalog_search",
        "_dd_current_search_query",
        "bookmarks",
        "col_bookmarks",
        "recent_views",
        "dd_col_edit_mode",
        "_editing_enabled_cache",
        "_dd_demo_shared_session",
        "_dd_portal_theme_synced",
        "_platform_theme_sync_cookie",
    ):
        st.session_state.pop(key, None)
    if clear_query_params:
        st.query_params.clear()


def apply_demo_persona(persona_id: str) -> None:
    persona = DEMO_PERSONAS[persona_id]
    st.session_state.authenticated = True
    st.session_state.user_groups = list(persona["groups"])
    st.session_state.user_name = persona["name"]
    st.session_state.user_email = persona["email"]


def _resolve_user_groups(claims: dict, access_token: str) -> list[str]:
    """Return the user's security-group membership list.

    WHY IT EXISTS:
    Entra ID limits the number of groups returned in the `groups` claim of an ID token
    (typically ~150). If a user belongs to more groups, Entra ID omits the `groups` claim
    and instead provides a `_claim_names.groups` pointer. This function abstracts that
    complexity, checking the inline claim first, and automatically falling back to an explicit
    Microsoft Graph API call (`getMemberObjects`) if an overage is detected. Without this
    logic, power users with many group assignments would silently lose access to all tables.

    Three branches:
      1. ID token has inline ``groups`` claim → use it (the common case).
      2. ID token signals overage (``_claim_names.groups`` set, no inline
         list) → fetch via Graph getMemberObjects. Affects users in
         >~150 groups; without this they would see zero tables.
      3. Neither → empty list. Logged once at INFO so a tenant misconfig
         (no groups at all) is visible in logs.

    Args:
        claims (dict): The decoded claims from the Entra ID token.
        access_token (str): The valid MSAL access token required for Graph API fallback.

    Returns:
        list[str]: A list of Entra ID group Object IDs the user belongs to.
    """
    inline = claims.get("groups")
    if inline is not None:
        return list(inline)

    from src.auth_graph import fetch_member_groups, has_groups_overage  # noqa: PLC0415
    if has_groups_overage(claims):
        oid = claims.get("oid", "")
        logging.info("Groups overage detected for %s; fetching from Graph.", oid or "<no oid>")
        return fetch_member_groups(access_token, oid)

    logging.info("ID token contained no groups claim and no overage indicator.")
    return []


def _find_session_account(msal_app):
    """Look up the current session's MSAL account strictly by home_account_id, oid, or non-empty email.

    Never falls back to accounts[0] when no session identity is present.
    """
    home_account_id = st.session_state.get("home_account_id") or ""
    user_oid = st.session_state.get("user_oid") or ""
    email = st.session_state.get("user_email") or ""

    if not any((home_account_id, user_oid, email)):
        return None

    if home_account_id or user_oid:
        accounts = msal_app.get_accounts()
        for acc in accounts or []:
            if not isinstance(acc, dict):
                continue
            if home_account_id and acc.get("home_account_id") == home_account_id:
                return acc
            if user_oid and (
                acc.get("local_account_id") == user_oid
                or str(acc.get("home_account_id", "")).startswith(f"{user_oid}.")
            ):
                return acc
        return None

    accounts = msal_app.get_accounts(username=email)
    for acc in accounts or []:
        if isinstance(acc, dict):
            if (acc.get("username") or "").lower() == email.lower():
                return acc
        else:
            return acc
    return None


def _try_silent_refresh() -> bool:
    """Attempt a silent token refresh using MSAL's cached account.

    WHY IT EXISTS:
    Access tokens obtained via OIDC expire after a short period (typically 1 hour).
    To avoid interrupting the user's session with frequent, explicit sign-in prompts,
    we use the MSAL library's `acquire_token_silent` method. This method leverages
    the cached refresh token to seamlessly acquire a new access token in the background.
    If the silent refresh fails (e.g., the refresh token is also expired or revoked),
    we fall back to a full re-authentication flow.

    Returns:
        bool: True if a fresh token was successfully retrieved and stored, False otherwise.
    """
    try:
        msal_app = get_msal_app()
        account = _find_session_account(msal_app)
        if account is None:
            return False
        result = msal_app.acquire_token_silent(SCOPE, account=account)
        if result and "access_token" in result:
            _persist_session_token_cache(msal_app)
            st.session_state.auth_token = result
            st.session_state.token_expires_at = time.time() + result.get("expires_in", 3600)
            claims = result.get("id_token_claims") or {}
            oid = (claims.get("oid") if isinstance(claims, dict) else "") or st.session_state.get("user_oid", "")
            if oid:
                from src.auth_graph import clear_groups_cache  # noqa: PLC0415
                clear_groups_cache(oid)
            if isinstance(claims, dict) and claims:
                st.session_state.user_groups = _resolve_user_groups(claims, result["access_token"])
            elif oid and st.session_state.get("_groups_overage"):
                from src.auth_graph import fetch_member_groups  # noqa: PLC0415
                st.session_state.user_groups = fetch_member_groups(result["access_token"], oid)
            logging.info("Silent token refresh succeeded for %s", oid or st.session_state.get("user_email", ""))
            return True
    except Exception as exc:
        logging.warning("Silent token refresh failed: %s", exc)
    return False


def _get_catalog_stats() -> tuple[str, str]:
    """Return (n_tables, n_schemas) as strings for the sign-in hero stats row.

    Works in demo mode and with a live DuckDB/Databricks cache. Falls back to
    '—' on any error so the sign-in page always renders.
    """
    try:
        from src.config import is_demo_mode, CATALOG_CACHE, SCHEMA_CACHE  # noqa: PLC0415
        if is_demo_mode():
            from src.demo.data import _DEMO_TABLES  # noqa: PLC0415
            return str(len(_DEMO_TABLES)), str(_DEMO_TABLES["schema_name"].nunique())
        from src.db.queries import run_query  # noqa: PLC0415
        _t = run_query(
            f"SELECT COUNT(*) AS n FROM {CATALOG_CACHE}.{SCHEMA_CACHE}.tables_metadata", {}
        )
        _s = run_query(
            f"SELECT COUNT(DISTINCT schema_name) AS n FROM {CATALOG_CACHE}.{SCHEMA_CACHE}.tables_metadata", {}
        )
        n_t = str(int(_t.iloc[0]["n"])) if _t is not None and not _t.empty else "—"
        n_s = str(int(_s.iloc[0]["n"])) if _s is not None and not _s.empty else "—"
        return n_t, n_s
    except Exception:
        return "—", "—"


def render_signin_page(auth_url: Optional[str] = None, mock: bool = False):
    """Render the editorial two-column sign-in layout."""
    col_hero, col_card = st.columns([1.1, 0.9], gap="large")

    with col_hero:
        st.markdown(f"""
        <div class="dd-signin-hero">
          <div class="dd-eyebrow">§ {t('auth.hero_eyebrow')}</div>
          <h1>{t('auth.title')}</h1>
          <p class="lead">{t('auth.subtitle')}</p>
        </div>
        """, unsafe_allow_html=True)
        _n_tables, _n_schemas = _get_catalog_stats()
        st.markdown('<hr class="dd-rule"/>', unsafe_allow_html=True)
        st.markdown(f"""
        <div class="dd-stats-row">
          <div>
            <div class="dd-stat-n">{_n_tables}</div>
            <div class="dd-stat-l">{t('auth.stats_tables')}</div>
          </div>
          <div>
            <div class="dd-stat-n">{_n_schemas}</div>
            <div class="dd-stat-l">{t('auth.stats_schemas')}</div>
          </div>
          <div>
            <div class="dd-stat-n">{t('auth.stats_cadence_val')}</div>
            <div class="dd-stat-l">{t('auth.stats_cadence')}</div>
          </div>
        </div>
        """, unsafe_allow_html=True)

    with col_card:
        st.markdown(f"""
        <div class="dd-signin-card">
          <div class="dd-eyebrow">{t('auth.card_eyebrow')}</div>
          <h3>{t('auth.card_title')}</h3>
          <p class="body">{t('auth.card_body')}</p>
        </div>
        """, unsafe_allow_html=True)

        if mock:
            # Fallback handling in case MOCK_DEPT uses Title Case from old env config
            _default_dept = MOCK_DEPT.lower() if MOCK_DEPT.lower() in DEMO_PERSONAS else "finance"
            _dept_opts = list(DEMO_PERSONAS)
            _dept_sel = st.selectbox(
                t("auth.mock_department"),
                _dept_opts,
                index=_dept_opts.index(_default_dept) if _default_dept in _dept_opts else 0,
                format_func=lambda x: t(f"auth.dept_{x}"),
                label_visibility="collapsed",
            )
            if st.button(t("auth.sign_in"), use_container_width=True, type="primary"):
                persona = DEMO_PERSONAS[_dept_sel]
                st.session_state.authenticated = True
                st.session_state.user_groups   = list(persona["groups"])
                st.session_state.user_name     = t("auth.mock_user_name", dept=t(f"auth.dept_{_dept_sel}"))
                st.session_state.user_email    = persona["email"]
                st.rerun()
            st.markdown(
                f'<p class="dd-meta">{t("auth.mock_prompt")}</p>',
                unsafe_allow_html=True,
            )
        else:
            st.markdown(f"""
            <a href="{html.escape(auth_url or '', quote=True)}" style="
              display:flex;align-items:center;justify-content:center;gap:10px;
              width:100%;padding:14px 18px;font-size:15px;
              background:var(--ink);color:var(--paper);
              border:1px solid var(--ink);border-radius:2px;
              font-family:var(--font-sans);font-weight:500;
              text-decoration:none;box-sizing:border-box;
              transition:background 120ms var(--ease);
            ">{MS_LOGO_SVG} {t('auth.sign_in_button')}</a>
            <p class="dd-meta" style="margin-top:12px">{t("auth.policy_agreement")}</p>
            """, unsafe_allow_html=True)


def _validate_id_token_claims(claims: dict, expected_nonce: Optional[str]) -> bool:
    """Validate nonce, audience, and issuer claims on an OIDC ID token."""
    if expected_nonce and not hmac.compare_digest(
        str(claims.get("nonce") or ""), str(expected_nonce)
    ):
        logging.error("OAuth nonce mismatch.")
        return False

    if CLIENT_ID:
        aud = claims.get("aud")
        valid_aud = (CLIENT_ID in aud) if isinstance(aud, (list, tuple)) else (aud == CLIENT_ID)
        if not valid_aud:
            logging.error("OAuth audience missing or mismatch.")
            return False

    if TENANT_ID:
        iss = str(claims.get("iss") or "")
        allowed_issuers = (
            f"https://login.microsoftonline.com/{TENANT_ID}/v2.0",
            f"https://sts.windows.net/{TENANT_ID}/",
        )
        if iss not in allowed_issuers:
            logging.error("OAuth issuer missing or mismatch.")
            return False

    return True


def _capture_deep_link_params(query_params) -> None:
    """Preserve and sanitize deep-link query params (e.g. tab, table) across OIDC login redirect."""
    saved: dict[str, str] = {}
    for key in ("tab", "table", "q"):
        try:
            val = query_params.get(key)
        except Exception:
            val = None
        if isinstance(val, str) and val and sanitize_return_to(f"/?{key}={val}") != "/":
            saved[key] = val
    if not saved:
        return
    candidate = f"/?{urlencode(saved)}"
    safe_return_to = sanitize_return_to(candidate)
    if safe_return_to == "/" and candidate != "/":
        return
    st.session_state["_post_login_return_to"] = safe_return_to
    parsed = urlsplit(safe_return_to)
    restored = {
        k: vals[0]
        for k, vals in parse_qs(parsed.query, keep_blank_values=False).items()
        if k in ("tab", "table", "q") and vals
    }
    if restored:
        st.session_state["_post_login_query_params"] = restored


def _restore_deep_link_params() -> None:
    """Restore sanitized preserved deep-link query params after OIDC callback."""
    raw_return_to = st.session_state.pop("_post_login_return_to", None)
    saved = st.session_state.pop("_post_login_query_params", None)
    if isinstance(raw_return_to, str) and raw_return_to:
        safe_return_to = sanitize_return_to(raw_return_to)
        parsed = urlsplit(safe_return_to)
        for key, vals in parse_qs(parsed.query, keep_blank_values=False).items():
            if key in ("tab", "table", "q") and vals:
                st.query_params[key] = vals[0]
        return
    if isinstance(saved, dict):
        clean = {k: v for k, v in saved.items() if isinstance(v, str) and v}
        if not clean:
            return
        safe_return_to = sanitize_return_to(f"/?{urlencode(clean)}")
        parsed = urlsplit(safe_return_to)
        for key, vals in parse_qs(parsed.query, keep_blank_values=False).items():
            if key in ("tab", "table", "q") and vals:
                st.query_params[key] = vals[0]


def _same_browser_session(session_id: str, session: dict) -> bool:
    return (
        st.session_state.get("_platform_browser_session") == session_id
        and st.session_state.get("user_oid") == session["oid"]
    )


def _has_fresh_auth_token() -> bool:
    expires_at = st.session_state.get("token_expires_at", 0)
    return bool(
        st.session_state.get("auth_token") is not None
        and expires_at
        and time.time() < expires_at - TOKEN_REFRESH_BUFFER_S
    )


def _shared_browser_groups(auth, session: dict) -> list[str]:
    if not session["groups_overage"]:
        return session["groups"]
    try:
        return run_async(auth.groups(session))
    except Exception as exc:
        logging.warning("Could not verify browser group membership (%s).", type(exc).__name__)
        return []


def can_continue_authenticated_run() -> bool:
    """Check whether a partial rerun can proceed without the full sign-in flow."""
    auth = browser_auth()
    if auth is None:
        return _has_fresh_auth_token()
    session_id = st.context.cookies.get(auth.session_cookie, "")
    if not session_id or st.session_state.get("_platform_browser_session") != session_id:
        return False
    session = auth.manager.get_session(session_id)
    return bool(
        session and _same_browser_session(session_id, session)
        and set(_shared_browser_groups(auth, session)) == set(st.session_state.get("user_groups") or ())
    )


def _check_shared_browser_auth(auth) -> None:
    session_id = st.context.cookies.get(auth.session_cookie, "")
    session = auth.manager.get_session(session_id)
    if not session:
        _clear_auth_session()
        raw_qp = st.query_params.to_dict() if st.query_params else {}
        return_to = sanitize_return_to("/" + (f"?{urlencode(raw_qp)}" if raw_qp else ""))
        render_signin_page(auth_url=f"/api/v1/auth/login?{urlencode({'return_to': return_to})}")
        st.stop()
        return

    new_session = not _same_browser_session(session_id, session)
    if new_session:
        _clear_auth_session()
        st.session_state["_platform_browser_session"] = session_id
        st.session_state.authenticated = True
        st.session_state.user_oid = session["oid"]
        st.session_state.user_name = session["name"]
        st.session_state.user_email = session["email"]
    st.session_state.user_groups = _shared_browser_groups(auth, session)
    if new_session:
        from src.personalization import _sync_prefs_to_session

        _sync_prefs_to_session()
        st.session_state["_prefs_loaded"] = True


def check_auth():
    """Main authentication gate. Handles OIDC flow and session initialisation.

    Returns:
        None

    Flow:
        1. If a valid, non-expired token is in session → return immediately.
        2. If the token is close to expiry → try silent refresh; clear + re-auth
           if that fails.
        3. If ?code= is in the URL → process the OIDC callback. Query params are
           cleared regardless of outcome so a stale code never causes a loop.
        4. Otherwise → generate state/nonce, build auth URL, render sign-in page.
    """
    auth = browser_auth()
    if auth is not None:
        _check_shared_browser_auth(auth)
        return
    # ── Step 1 & 2: existing session ─────────────────────────────────────────
    if st.session_state.get("auth_token") is not None:
        if _has_fresh_auth_token():
            # Token is still fresh — nothing to do.
            return
        # Token is expired or expiry unknown — try silent refresh first.
        if _try_silent_refresh():
            return
        # Silent refresh failed — force a clean re-auth.
        logging.info("Token expired and silent refresh failed; clearing session for re-auth.")
        _clear_auth_session()
        st.query_params.clear()
        st.rerun()

    # ── Step 3: OIDC callback (?code= present) ────────────────────────────────
    msal_app = get_msal_app()
    query_params = st.query_params

    if "code" in query_params:
        # Capture all values before clearing — st.query_params.clear() makes
        # them inaccessible and must happen before any st.stop() call.
        code           = query_params.get("code", "")
        state          = query_params.get("state")
        expected_state = st.session_state.get("oauth_state")
        expected_nonce = st.session_state.get("oauth_nonce")

        # Always clear the code from the URL first — prevents retry loops.
        st.query_params.clear()

        if (
            not state
            or not expected_state
            or not hmac.compare_digest(str(state), str(expected_state))
        ):
            logging.error("OAuth state mismatch.")
            for key in ("oauth_state", "oauth_nonce"):
                st.session_state.pop(key, None)
            st.error(t("auth.signin_failed_security"))
            st.stop()

        result = msal_app.acquire_token_by_authorization_code(
            code, scopes=SCOPE,
            redirect_uri=REDIRECT_URI, nonce=expected_nonce,
        )

        for key in ("oauth_state", "oauth_nonce"):
            st.session_state.pop(key, None)

        if "access_token" in result:
            claims = result.get("id_token_claims", {})
            if not _validate_id_token_claims(claims, expected_nonce):
                _clear_auth_session()
                st.error(t("auth.signin_failed_security"))
                st.stop()

            _persist_session_token_cache(msal_app)

            from src.auth_graph import clear_groups_cache, has_groups_overage  # noqa: PLC0415
            new_oid = claims.get("oid", "")
            if new_oid:
                clear_groups_cache(new_oid)

            home_account_id = ""
            if isinstance(result.get("account"), dict):
                home_account_id = result["account"].get("home_account_id", "")
            if not home_account_id and new_oid and claims.get("tid"):
                home_account_id = f"{new_oid}.{claims['tid']}"
            if home_account_id:
                st.session_state.home_account_id = home_account_id

            st.session_state._groups_overage  = has_groups_overage(claims)
            st.session_state.auth_token       = result
            st.session_state.token_expires_at = time.time() + result.get("expires_in", 3600)
            st.session_state.authenticated    = True
            st.session_state.user_groups      = _resolve_user_groups(claims, result["access_token"])
            st.session_state.user_name        = claims.get("name")
            st.session_state.user_email       = (claims.get("email")
                                                  or claims.get("preferred_username", ""))
            st.session_state.user_oid         = new_oid

            from src.personalization import _sync_prefs_to_session
            _sync_prefs_to_session()
            st.session_state["_prefs_loaded"] = True
            _restore_deep_link_params()

            st.rerun()
        else:
            err = result.get("error_description") or result.get("error") or "unknown error"
            logging.error("Failed to acquire token: %s", err)
            st.error(t("auth.signin_failed"))
            st.stop()

    # ── Step 4: no session, no code → show sign-in page ──────────────────────
    _capture_deep_link_params(query_params)
    if "oauth_state" not in st.session_state:
        st.session_state.oauth_state = secrets.token_urlsafe(16)
    if "oauth_nonce" not in st.session_state:
        st.session_state.oauth_nonce = secrets.token_urlsafe(16)

    auth_url = msal_app.get_authorization_request_url(
        SCOPE,
        redirect_uri=REDIRECT_URI,
        state=st.session_state.oauth_state,
        nonce=st.session_state.oauth_nonce,
    )

    render_signin_page(auth_url=auth_url, mock=False)
    render_footer()
    st.stop()




@functools.lru_cache(maxsize=128)
def _parse_groups(env_val: str) -> frozenset[str]:
    """Parse comma-separated groups from an environment variable."""
    if not env_val:
        return frozenset()
    return frozenset(g.strip() for g in env_val.split(",") if g.strip())


def is_pipeline_user() -> bool:
    """True if the current user belongs to at least one PIPELINE_GROUPS group.

    Always False when the pipelines feature is disabled (``ENABLE_PIPELINES``).
    """
    from src.config import pipelines_enabled
    if not pipelines_enabled():
        return False
    pipeline_groups = _parse_groups(os.getenv("PIPELINE_GROUPS", ""))
    if not pipeline_groups:
        return False
    user_groups = st.session_state.get("user_groups") or []
    return not pipeline_groups.isdisjoint(user_groups)


def is_admin() -> bool:
    """Check membership in the configured admin groups.

    In the development mock-auth demo, use the Admin persona's group when
    ADMIN_GROUPS is unset. An explicit setting takes precedence.
    """
    group_setting = os.getenv("ADMIN_GROUPS")
    if (
        group_setting is None
        and os.getenv("ENVIRONMENT", "production").lower() == "development"
        and os.getenv("ENABLE_MOCK_AUTH", "false").lower() == "true"
        and is_demo_mode()
    ):
        group_setting = "mock_admin_group"

    admin_groups = _parse_groups(group_setting or "")
    if not admin_groups:
        return False
    return not admin_groups.isdisjoint(st.session_state.get("user_groups", []))
