"""Dictionary browser session shared by its FastAPI callback and Streamlit UI."""

import os

from src.config import CLIENT_ID, CLIENT_SECRET, REDIRECT_URI, TENANT_ID


def browser_auth():
    if os.getenv("PLATFORM_AUTH_ENABLED", "").lower() != "true":
        return None
    from platform_core.browser_auth import configure_browser_auth
    from platform_core.config import is_mock_auth_enabled

    if is_mock_auth_enabled():
        return None
    return configure_browser_auth(
        "data-dictionary",
        TENANT_ID or "",
        CLIENT_ID or "",
        CLIENT_SECRET or "",
        REDIRECT_URI or "",
        csrf_cookie="dd_csrf_token",
    )
