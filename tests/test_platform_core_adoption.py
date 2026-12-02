"""Verification tests for Phase 5 platform_core adoption in datadictionnary-joint-demo."""
from __future__ import annotations

import ast
import asyncio
import base64
import time
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx
import jwt
import pytest
from cryptography.hazmat.backends import default_backend
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient

import src.api.auth as api_auth
from src.api.main import app
from src.api.routers import admin as admin_router
from src.auth import _capture_deep_link_params, _restore_deep_link_params, get_session_manager
from src.auth_graph import clear_groups_cache, fetch_member_groups

REPO_ROOT = Path(__file__).resolve().parent.parent


def _b64_uint(n: int) -> str:
    return base64.urlsafe_b64encode(n.to_bytes((n.bit_length() + 7) // 8, "big")).rstrip(b"=").decode()


def _generate_rsa_keypair(kid: str = "adopt-kid-1"):
    private_key = rsa.generate_private_key(65537, 2048, default_backend())
    pub = private_key.public_key().public_numbers()
    jwks = {
        "keys": [
            {
                "kty": "RSA",
                "use": "sig",
                "alg": "RS256",
                "kid": kid,
                "n": _b64_uint(pub.n),
                "e": _b64_uint(pub.e),
            }
        ]
    }
    return private_key, jwks


def _owned_python_files() -> list[Path]:
    patterns = [
        "src/auth.py",
        "src/auth_graph.py",
        "src/pipelines.py",
        "src/platform_auth.py",
        "src/api/**/*.py",
        "src/mcp_server/**/*.py",
        "tests/test_auth*.py",
        "tests/test_api*.py",
        "tests/test_pipelines*.py",
        "tests/test_mcp*.py",
        "tests/test_security.py",
        "tests/test_admin_api.py",
        "tests/test_platform_core_adoption.py",
    ]
    files: set[Path] = set()
    for pat in patterns:
        files.update(REPO_ROOT.glob(pat))
    return sorted(p for p in files if p.is_file())


class TestNoLegacyJoseOrRequestsImports:
    def test_ast_has_no_jose_or_requests_imports_in_owned_files(self):
        forbidden = {"jose", "requests"}
        violations: list[str] = []
        checked = _owned_python_files()
        assert len(checked) >= 15

        for path in checked:
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        top = alias.name.split(".")[0]
                        if top in forbidden:
                            violations.append(f"{path.relative_to(REPO_ROOT)}:{node.lineno} import {alias.name}")
                elif isinstance(node, ast.ImportFrom) and node.module:
                    top = node.module.split(".")[0]
                    if top in forbidden:
                        violations.append(f"{path.relative_to(REPO_ROOT)}:{node.lineno} from {node.module}")

        assert violations == [], f"Legacy imports found: {violations}"


class TestPyJWTRSAValidation:
    @pytest.fixture(autouse=True)
    def _setup(self, monkeypatch):
        api_auth.reset_jwks_cache()
        monkeypatch.setenv("ENABLE_MOCK_AUTH", "false")
        monkeypatch.setenv("ENVIRONMENT", "production")
        monkeypatch.setattr(api_auth, "TENANT_ID", "tenant-adopt")
        monkeypatch.setattr(api_auth, "CLIENT_ID", "api://data-dictionary")
        monkeypatch.setenv("API_AUDIENCE", "api://data-dictionary")
        yield
        api_auth.reset_jwks_cache()

    def _mock_jwks_transport(self, jwks: dict):
        def _handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json=jwks)

        return httpx.AsyncClient(transport=httpx.MockTransport(_handler))

    def test_rs256_valid_expired_and_bad_audience(self):
        key, jwks = _generate_rsa_keypair("kid-adopt")
        now = int(time.time())
        base_claims = {
            "oid": "oid-adopt-1",
            "sub": "oid-adopt-1",
            "tid": "tenant-adopt",
            "aud": "api://data-dictionary",
            "iss": "https://login.microsoftonline.com/tenant-adopt/v2.0",
            "preferred_username": "steward@example.com",
            "name": "Steward User",
            "groups": ["grp-1"],
            "roles": ["api_steward"],
            "exp": now + 600,
            "iat": now,
        }

        valid_token = jwt.encode(base_claims, key, algorithm="RS256", headers={"kid": "kid-adopt"})
        expired_token = jwt.encode(
            {**base_claims, "exp": now - 60},
            key,
            algorithm="RS256",
            headers={"kid": "kid-adopt"},
        )
        bad_aud_token = jwt.encode(
            {**base_claims, "aud": "api://wrong-audience"},
            key,
            algorithm="RS256",
            headers={"kid": "kid-adopt"},
        )

        with patch(
            "platform_core.auth.create_async_client",
            side_effect=lambda **kw: self._mock_jwks_transport(jwks),
        ):
            user = asyncio.run(api_auth.validate_token(valid_token))
            assert user.oid == "oid-adopt-1"
            assert user.email == "steward@example.com"
            assert user.groups == ["grp-1"]
            assert user.roles == ["api_steward"]

            with pytest.raises(ValueError, match="Invalid token"):
                asyncio.run(api_auth.validate_token(expired_token))

            with pytest.raises(ValueError, match="Invalid token"):
                asyncio.run(api_auth.validate_token(bad_aud_token))


class TestAdminContractAndTargetEnvironment:
    @pytest.fixture(autouse=True)
    def _env(self, monkeypatch):
        monkeypatch.setenv("ENVIRONMENT", "development")
        monkeypatch.setenv("ENABLE_MOCK_AUTH", "true")
        admin_router.reset_admin_state()
        yield
        admin_router.reset_admin_state()

    def test_target_environment_mismatch_returns_409(self):
        with patch("src.api.main._validate_auth_config"):
            with TestClient(app, raise_server_exceptions=False) as client:
                r_status = client.get(
                    "/api/v1/admin/status",
                    headers={
                        "Authorization": "Bearer mock-ops-viewer",
                        "X-Target-Environment": "production",
                    },
                )
                assert r_status.status_code == 409

                r_missing = client.post(
                    "/api/v1/admin/sync/trigger",
                    headers={"Authorization": "Bearer mock-service-operator"},
                )
                assert r_missing.status_code == 409

                r_wrong = client.post(
                    "/api/v1/admin/sync/trigger",
                    headers={
                        "Authorization": "Bearer mock-service-operator",
                        "X-Target-Environment": "staging",
                    },
                )
                assert r_wrong.status_code == 409

    def test_idempotency_payload_mismatch_returns_409(self):
        with patch("src.api.main._validate_auth_config"):
            with TestClient(app, raise_server_exceptions=False) as client:
                headers = {
                    "Authorization": "Bearer mock-service-operator",
                    "X-Target-Environment": "development",
                    "Idempotency-Key": "adopt-idem-1",
                }
                r1 = client.post("/api/v1/admin/sync/trigger", headers=headers, json={"scope": "full"})
                assert r1.status_code == 202

                r_conflict = client.post(
                    "/api/v1/admin/sync/trigger",
                    headers=headers,
                    json={"scope": "incremental"},
                )
                assert r_conflict.status_code == 409


class TestHttpxSSRFRejection:
    def test_sync_graph_rejects_non_graph_next_link_without_request(self):
        clear_groups_cache()
        requested_urls: list[str] = []

        def _handler(request: httpx.Request) -> httpx.Response:
            requested_urls.append(str(request.url))
            if request.method == "POST":
                return httpx.Response(
                    200,
                    json={
                        "value": ["g-safe"],
                        "@odata.nextLink": "https://evil.attacker.example/steal-token",
                    },
                )
            raise AssertionError(f"Untrusted URL should never be fetched: {request.url}")

        with patch(
            "src.auth_graph.create_sync_client",
            side_effect=lambda **kw: httpx.Client(transport=httpx.MockTransport(_handler)),
        ):
            groups = fetch_member_groups("secret-token", "oid-ssrf-sync")

        assert groups == ["g-safe"]
        assert requested_urls == ["https://graph.microsoft.com/v1.0/me/getMemberObjects"]
        clear_groups_cache()

    def test_async_graph_rejects_non_graph_next_link_without_request(self, monkeypatch):
        monkeypatch.setattr(api_auth, "TENANT_ID", "t-ssrf")
        monkeypatch.setenv("CLIENT_ID", "cid-ssrf")
        monkeypatch.setenv("CLIENT_SECRET", "sec-ssrf")
        requested_urls: list[str] = []

        def _handler(request: httpx.Request) -> httpx.Response:
            requested_urls.append(str(request.url))
            if "oauth2/v2.0/token" in str(request.url):
                return httpx.Response(200, json={"access_token": "graph-tok"})
            if str(request.url) == "https://graph.microsoft.com/v1.0/me/getMemberObjects":
                return httpx.Response(
                    200,
                    json={
                        "value": ["g-1"],
                        "@odata.nextLink": "http://169.254.169.254/latest/meta-data/",
                    },
                )
            raise AssertionError(f"SSRF target must never be requested: {request.url}")

        with patch("src.api.auth.rcache_get", AsyncMock(return_value=None)), \
             patch("src.api.auth.rcache_set", AsyncMock()), \
             patch(
                 "src.api.auth.create_async_client",
                 side_effect=lambda **kw: httpx.AsyncClient(transport=httpx.MockTransport(_handler)),
             ):
            groups = asyncio.run(api_auth._fetch_groups_graph("api-jwt", "oid-ssrf-async"))

        assert groups == ["g-1"]
        assert all(
            url.startswith("https://login.microsoftonline.com/")
            or url.startswith("https://graph.microsoft.com/")
            for url in requested_urls
        )


class TestStreamlitSessionManagerAndDeepLinks:
    def test_session_manager_and_deep_link_preservation(self, monkeypatch):
        from platform_core.auth import RedisMSALSessionManager

        mgr = get_session_manager()
        assert isinstance(mgr, RedisMSALSessionManager)

        session: dict = {}
        qp: dict = {}
        monkeypatch.setattr("src.auth.st.session_state", session)
        monkeypatch.setattr("src.auth.st.query_params", qp)

        _capture_deep_link_params({"tab": "catalog", "table": "main.sales.orders"})
        assert session["_post_login_return_to"] == "/?tab=catalog&table=main.sales.orders"
        _restore_deep_link_params()
        assert qp == {"tab": "catalog", "table": "main.sales.orders"}
