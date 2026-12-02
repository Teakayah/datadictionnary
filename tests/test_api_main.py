import pytest
from fastapi.testclient import TestClient
from unittest.mock import patch, AsyncMock
import os
import importlib
from types import SimpleNamespace

@pytest.fixture
def client():
    # Provide the test client with a valid lifespan hook context
    with patch("src.api.main._validate_auth_config"):
        from src.api.main import app
        with TestClient(app) as client:
            yield client

def test_app_routing_and_cors(client):
    # Test that CORS headers are applied
    response = client.options("/health/live", headers={"Origin": "https://example.com", "Access-Control-Request-Method": "GET"})
    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == "*"
    assert "GET" in response.headers["access-control-allow-methods"]

    # Test that the lifespan and basic routes are connected properly
    response = client.get("/health/live")
    assert response.status_code == 200

def test_dictionary_login_preserves_table_and_reuses_its_own_session(client, monkeypatch):
    from fastapi.responses import RedirectResponse
    from src.api.routers import browser_auth

    def start_login(return_to):
        assert return_to == "/?table=finance.reporting.sales"
        return RedirectResponse("https://login.microsoftonline.com/tenant/oauth2/v2.0/authorize")

    browser = SimpleNamespace(
        session_cookie="fixture-session", login=start_login,
        manager=SimpleNamespace(get_session=lambda session: {} if not session else {"oid": "alice"}),
    )
    monkeypatch.setattr(browser_auth, "browser_auth", lambda: browser)
    target = "/api/v1/auth/login?table=finance.reporting.sales"
    response = client.get(target, follow_redirects=False)
    assert response.headers["location"].startswith("https://login.microsoftonline.com/")
    client.cookies.set("fixture-session", "dictionary-fixture")
    response = client.get(target, follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/?table=finance.reporting.sales"

def test_security_headers_middleware(client):
    response = client.get("/health/live")
    assert response.status_code == 200

    # Check headers
    headers = response.headers
    assert headers["x-content-type-options"] == "nosniff"
    assert headers["x-frame-options"] == "DENY"
    assert headers["referrer-policy"] == "strict-origin-when-cross-origin"
    assert headers["x-xss-protection"] == "0"
    assert headers["cache-control"] == "no-store"

@pytest.mark.anyio
async def test_security_headers_middleware_not_http_direct():
    from src.api.main import _SecurityHeadersMiddleware

    mock_app = AsyncMock()
    middleware = _SecurityHeadersMiddleware(mock_app)

    scope = {"type": "websocket"}
    receive = AsyncMock()
    send = AsyncMock()

    await middleware(scope, receive, send)
    mock_app.assert_called_once_with(scope, receive, send)

def test_production_environment_header():
    original_env = os.environ.get("ENVIRONMENT")

    with patch.dict(os.environ, {"ENVIRONMENT": "production"}):
        import src.api.main

        # Test reloading the module strictly, but we must restore it to avoid breaking others
        # Use a try/finally block to ensure the state is always restored
        try:
            importlib.reload(src.api.main)
            assert any(h[0] == b"strict-transport-security" for h in src.api.main._SECURITY_HEADERS)
        finally:
            # Crucially, restore the module state to the non-production env for subsequent tests!
            restore_env = {"ENVIRONMENT": original_env} if original_env is not None else {}
            # If the variable wasn't set, patch.dict isn't great at un-setting, but it's okay,
            # setting it to "test" is fine as a fallback
            if original_env is None:
                restore_env = {"ENVIRONMENT": "test"}

            with patch.dict(os.environ, restore_env):
                importlib.reload(src.api.main)


def test_allowed_origins_empty_outside_development():
    original_env = os.environ.get("ENVIRONMENT")
    original_origins = os.environ.get("ALLOWED_ORIGINS")
    try:
        with patch.dict(os.environ, {"ENVIRONMENT": "production", "ALLOWED_ORIGINS": ""}):
            import src.api.main
            importlib.reload(src.api.main)
            assert src.api.main.ALLOWED_ORIGINS == []
    finally:
        restore = {"ENVIRONMENT": original_env or "development"}
        if original_origins is not None:
            restore["ALLOWED_ORIGINS"] = original_origins
        else:
            os.environ.pop("ALLOWED_ORIGINS", None)
        with patch.dict(os.environ, restore):
            import src.api.main
            importlib.reload(src.api.main)
