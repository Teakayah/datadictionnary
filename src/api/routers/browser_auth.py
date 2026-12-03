"""Dictionary's browser login and callback, routed on the Streamlit origin."""

import os
from urllib.parse import urlencode

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import JSONResponse, RedirectResponse

from src.platform_auth import browser_auth

router = APIRouter(prefix="/api/v1/auth")


@router.get("/login")
def login(request: Request, return_to: str = "/", table: str = Query("", max_length=255)):
    auth = browser_auth()
    if auth is None:
        raise HTTPException(404)
    from platform_core.auth import sanitize_return_to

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
    sid = request.cookies.get(auth.session_cookie, "")
    if sid:
        auth.manager.delete_session(sid)
    resp = JSONResponse({"status": "signed_out"})
    secure_cookie = getattr(auth, "secure_cookies", None)
    if not isinstance(secure_cookie, bool):
        secure_cookie = os.getenv("ENVIRONMENT", "production").lower() != "development"
    resp.delete_cookie(
        key=auth.session_cookie,
        path="/",
        httponly=True,
        samesite="lax",
        secure=secure_cookie,
    )
    return resp
