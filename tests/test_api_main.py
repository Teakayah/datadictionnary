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
    # Strict dev CORS via platform_core.middleware.build_cors_origins()
    response = client.options(
        "/health/live",
        headers={"Origin": "http://localhost:8501", "Access-Control-Request-Method": "GET"},
    )
    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == "http://localhost:8501"
    assert "GET" in response.headers["access-control-allow-methods"]

    # Untrusted external origin is not allowed
    bad_cors = client.options(
        "/health/live",
        headers={"Origin": "https://evil.example.com", "Access-Control-Request-Method": "GET"},
    )
    assert "access-control-allow-origin" not in bad_cors.headers

    # Test that the lifespan and basic routes are connected properly
    response = client.get("/health/live", headers={"X-Correlation-ID": "trace-health-1"})
    assert response.status_code == 200
    assert response.headers["x-correlation-id"] == "trace-health-1"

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

    headers = response.headers
    assert headers["x-content-type-options"] == "nosniff"
    assert headers["x-frame-options"] == "DENY"
    assert headers["cache-control"] == "no-store"
    assert "frame-ancestors 'none'" in headers["content-security-policy"]
    assert "x-correlation-id" in headers

@pytest.mark.anyio
async def test_security_headers_middleware_not_http_direct():
    from platform_core.middleware import SecurityHeadersMiddleware

    mock_app = AsyncMock()
    middleware = SecurityHeadersMiddleware(mock_app)

    scope = {"type": "websocket"}
    receive = AsyncMock()
    send = AsyncMock()

    await middleware(scope, receive, send)
    mock_app.assert_called_once_with(scope, receive, send)

def test_production_environment_header():
    with patch.dict(os.environ, {"ENVIRONMENT": "production"}):
        with patch("src.api.main._validate_auth_config"):
            from src.api.main import app
            with TestClient(app) as prod_client:
                resp = prod_client.get("/health/live")
                assert resp.headers.get("strict-transport-security") == "max-age=31536000; includeSubDomains"


def test_allowed_origins_empty_outside_development():
    from platform_core.middleware import build_cors_origins

    with patch.dict(os.environ, {"ENVIRONMENT": "production"}):
        assert build_cors_origins() == []
