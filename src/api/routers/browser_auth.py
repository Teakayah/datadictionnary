"""Dictionary's browser login and callback, routed on the Streamlit origin."""

import os
from urllib.parse import urlencode

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import JSONResponse, RedirectResponse
from platform_core.auth import sanitize_return_to

from src.demo.handoff import (
    SESSION_COOKIE,
    pop_demo_session_theme,
    redeem_demo_handoff,
    resolve_demo_session,
)
from src.platform_auth import browser_auth

router = APIRouter(prefix="/api/v1/auth")
_NO_STORE_HEADERS = {
    "Cache-Control": "no-store",
    "Pragma": "no-cache",
    "Referrer-Policy": "no-referrer",
}


@router.get("/demo-handoff")
def exchange_demo_handoff(
    request: Request,
    demo_handoff: str = Query("", max_length=128),
    table: str = Query("", max_length=255),
    theme: str = Query("", max_length=16),
):
    """Exchange a one-time demo handoff code for same-origin session & theme cookies."""
    portal_url = os.getenv("DD_DEMO_HANDOFF_PORTAL_URL", "").strip()
    if (
        os.getenv("ENVIRONMENT", "").lower() != "development"
        or os.getenv("ENABLE_MOCK_AUTH", "").lower() != "true"
        or not portal_url
    ):
        raise HTTPException(404)

    is_https = request.url.scheme == "https"
    redeemed = redeem_demo_handoff(demo_handoff, portal_url) if demo_handoff else None
    if redeemed is not None:
        _persona, redeemed_table, shared_session = redeemed
        target_table = redeemed_table or table
        target = sanitize_return_to(f"/?{urlencode({'table': target_table})}" if target_table else "/")
        resp = RedirectResponse(target, status_code=303, headers=_NO_STORE_HEADERS)
        if shared_session:
            resp.set_cookie(
                SESSION_COOKIE,
                shared_session,
                httponly=True,
                samesite="lax",
                path="/",
                max_age=3600,
                secure=is_https,
            )
        resolved_theme = (pop_demo_session_theme(shared_session) or theme or "").strip().lower()
        if resolved_theme in ("light", "dark"):
            resp.set_cookie(
                "platform_theme_mode",
                resolved_theme,
                httponly=False,
                samesite="lax",
                path="/",
                max_age=31536000,
                secure=is_https,
            )
        return resp

    cookie_session = request.cookies.get(SESSION_COOKIE, "")
    if cookie_session and resolve_demo_session(cookie_session, portal_url):
        target = sanitize_return_to(f"/?{urlencode({'table': table})}" if table else "/")
        return RedirectResponse(target, status_code=303, headers=_NO_STORE_HEADERS)

    return RedirectResponse("/", status_code=303, headers=_NO_STORE_HEADERS)


@router.get("/login")
def login(request: Request, return_to: str = "/", table: str = Query("", max_length=255)):
    auth = browser_auth()
    if auth is None:
        raise HTTPException(404)
    if table:
        return_to = f"/?{urlencode({'table': table})}"
    if auth.manager.get_session(request.cookies.get(auth.session_cookie, "")):
        return RedirectResponse(sanitize_return_to(return_to), status_code=303)
    return auth.login(return_to)


@router.get("/callback")
def callback(request: Request, code: str | None = None, state: str | None = None):
    auth = browser_auth()
    if auth is None:
        raise HTTPException(404)
    return auth.callback(request, code, state)


@router.post("/logout")
def logout(request: Request):
    auth = browser_auth()
    if auth is None:
        raise HTTPException(404)
    resp = JSONResponse({"status": "signed_out"})
    auth.sign_out(request, resp)
    return resp
