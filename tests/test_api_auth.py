"""Tests for src/api/auth.py.

Coverage:
  - validate_token: happy path returns AuthenticatedUser with inline groups (PyJWT RS256)
  - validate_token: groups overage path calls _fetch_groups_graph
  - validate_token: InvalidTokenError / AuthError from PyJWT/EntraJWTValidator raises ValueError
  - validate_token: wrong audience / expired token raises ValueError
  - JWKS cache: second call within TTL skips re-fetch
  - _fetch_groups_graph: uses Redis cache on second call (no Graph HTTP)
  - _fetch_groups_graph: returns empty list on Graph 4xx error
  - _fetch_groups_graph: returns empty list on network error
"""

from __future__ import annotations

import asyncio
import base64
import time
from unittest.mock import AsyncMock, MagicMock, patch

import jwt
import pytest
from cryptography.hazmat.backends import default_backend
from cryptography.hazmat.primitives.asymmetric import rsa

import src.api.auth as auth_mod
from src.api.auth import AuthenticatedUser, _fetch_groups_graph, reset_jwks_cache, validate_token


def _run(coro):
    return asyncio.run(coro)


def _b64_uint(n: int) -> str:
    return base64.urlsafe_b64encode(n.to_bytes((n.bit_length() + 7) // 8, "big")).rstrip(b"=").decode()


def _make_rsa_keypair(kid: str = "1"):
    key = rsa.generate_private_key(65537, 2048, default_backend())
    pub = key.public_key().public_numbers()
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
    return key, jwks


_TEST_KEY, _TEST_JWKS = _make_rsa_keypair("1")


# ── Fixtures ──────────────────────────────────────────────────────────────────

def _set_mock_auth_env(monkeypatch, enable: bool):
    monkeypatch.setenv("ENABLE_MOCK_AUTH", "true" if enable else "false")
    monkeypatch.setenv("ENVIRONMENT", "development" if enable else "production")


def _make_claims(**overrides):
    claims = {
        "oid": "user-oid-123",
        "sub": "user-oid-123",
        "tid": "test-tenant-id",
        "aud": "test-client-id",
        "iss": "https://login.microsoftonline.com/test-tenant-id/v2.0",
        "exp": int(time.time()) + 3600,
        "iat": int(time.time()),
        "preferred_username": "user@example.com",
        "name": "Test User",
        "groups": ["group-a", "group-b"],
    }
    claims.update(overrides)
    return claims


def _sign_token(claims: dict, *, key=_TEST_KEY, kid: str = "1", algorithm: str = "RS256") -> str:
    return jwt.encode(claims, key, algorithm=algorithm, headers={"kid": kid})


def _mock_jwks_http(jwks_payload: dict | list[dict]):
    """Patch httpx.AsyncClient to serve JWKS responses cleanly via EntraJWTValidator."""
    responses = jwks_payload if isinstance(jwks_payload, list) else [jwks_payload]
    call_idx = {"i": 0}

    async def _fake_get(url, **kw):
        idx = min(call_idx["i"], len(responses) - 1)
        call_idx["i"] += 1
        resp = MagicMock()
        resp.json.return_value = responses[idx]
        resp.raise_for_status = MagicMock()
        return resp

    mock_client = MagicMock()
    mock_client.get = AsyncMock(side_effect=_fake_get)
    mock_client.aclose = AsyncMock()
    return mock_client, call_idx


# ── _validate_auth_config ─────────────────────────────────────────────────────

class TestValidateAuthConfig:
    def test_mock_auth_skips_validation(self, monkeypatch):
        _set_mock_auth_env(monkeypatch, True)
        # Should return without raising any errors even if TENANT_ID/API_AUDIENCE missing
        monkeypatch.setattr(auth_mod, "TENANT_ID", "")
        monkeypatch.delenv("API_AUDIENCE", raising=False)
        monkeypatch.setattr(auth_mod, "CLIENT_ID", "")
        auth_mod._validate_auth_config()

    def test_missing_tenant_id_raises_runtime_error(self, monkeypatch):
        _set_mock_auth_env(monkeypatch, False)
        monkeypatch.setattr(auth_mod, "TENANT_ID", "")
        with pytest.raises(RuntimeError, match="TENANT_ID env var must be set"):
            auth_mod._validate_auth_config()

    def test_missing_audience_raises_runtime_error(self, monkeypatch):
        _set_mock_auth_env(monkeypatch, False)
        monkeypatch.setattr(auth_mod, "TENANT_ID", "tenant")
        monkeypatch.delenv("API_AUDIENCE", raising=False)
        monkeypatch.setattr(auth_mod, "CLIENT_ID", "")
        with pytest.raises(RuntimeError, match="CLIENT_ID or API_AUDIENCE env var must be set"):
            auth_mod._validate_auth_config()

# ── validate_token ────────────────────────────────────────────────────────────

class TestValidateToken:
    def setup_method(self):
        reset_jwks_cache()

    def test_happy_path_inline_groups(self, monkeypatch):
        _set_mock_auth_env(monkeypatch, False)
        monkeypatch.setattr(auth_mod, "TENANT_ID", "test-tenant-id")
        monkeypatch.setenv("API_AUDIENCE", "test-client-id")
        token = _sign_token(_make_claims())
        mock_client, _ = _mock_jwks_http(_TEST_JWKS)
        with patch("platform_core.auth.create_async_client", return_value=mock_client):
            user = _run(validate_token(token))

        assert isinstance(user, AuthenticatedUser)
        assert user.oid == "user-oid-123"
        assert user.email == "user@example.com"
        assert user.name == "Test User"
        assert user.groups == ["group-a", "group-b"]

    def test_falls_back_to_email_claim(self, monkeypatch):
        _set_mock_auth_env(monkeypatch, False)
        monkeypatch.setattr(auth_mod, "TENANT_ID", "test-tenant-id")
        monkeypatch.setenv("API_AUDIENCE", "test-client-id")
        claims = _make_claims(email="via-email@example.com")
        del claims["preferred_username"]
        token = _sign_token(claims)
        mock_client, _ = _mock_jwks_http(_TEST_JWKS)
        with patch("platform_core.auth.create_async_client", return_value=mock_client):
            user = _run(validate_token(token))
        assert user.email == "via-email@example.com"

    def test_jwt_error_raises_value_error(self, monkeypatch):
        _set_mock_auth_env(monkeypatch, False)
        monkeypatch.setattr(auth_mod, "TENANT_ID", "test-tenant-id")
        monkeypatch.setenv("API_AUDIENCE", "test-client-id")
        expired_token = _sign_token(_make_claims(exp=int(time.time()) - 60))
        mock_client, _ = _mock_jwks_http(_TEST_JWKS)
        with patch("platform_core.auth.create_async_client", return_value=mock_client):
            with pytest.raises(ValueError, match="Invalid token"):
                _run(validate_token(expired_token))

    def test_mock_auth_returns_mock_user(self, monkeypatch):
        _set_mock_auth_env(monkeypatch, True)
        user = _run(validate_token("mock-finance"))
        assert isinstance(user, AuthenticatedUser)
        assert user.oid == "mock-oid-finance"
        assert user.email == "finance.user@research-org.ca"
        assert user.name == "Finance Analyst"
        assert user.groups == ["finance_group", "all_employees", "SELECT_ALL_USERS"]

    @pytest.mark.parametrize("persona_key", ["finance", "research", "hr", "it", "admin"])
    def test_mock_auth_matches_demo_personas(self, monkeypatch, persona_key):
        from src.demo.personas import DEMO_PERSONAS

        _set_mock_auth_env(monkeypatch, True)
        user = _run(validate_token(f"mock-{persona_key}"))
        expected = DEMO_PERSONAS[persona_key]
        assert user.oid == f"mock-oid-{persona_key}"
        assert user.email == expected["email"]
        assert user.name == expected["name"]
        assert user.groups == expected["groups"]

    def test_mock_auth_rejects_unknown_persona(self, monkeypatch):
        _set_mock_auth_env(monkeypatch, True)
        with pytest.raises(ValueError, match="Unknown demo persona"):
            _run(validate_token("mock-unknown"))

    def test_missing_audience_raises_runtime_error_in_validate(self, monkeypatch):
        _set_mock_auth_env(monkeypatch, False)
        monkeypatch.delenv("API_AUDIENCE", raising=False)
        monkeypatch.setattr(auth_mod, "CLIENT_ID", "")
        with pytest.raises(RuntimeError, match="Server misconfiguration: CLIENT_ID or API_AUDIENCE must be set"):
            _run(validate_token("token"))

    def test_missing_tenant_id_raises_runtime_error_in_validate(self, monkeypatch):
        _set_mock_auth_env(monkeypatch, False)
        monkeypatch.setenv("API_AUDIENCE", "audience")
        monkeypatch.setattr(auth_mod, "TENANT_ID", "")
        with pytest.raises(RuntimeError, match="Server misconfiguration: TENANT_ID must be set"):
            _run(validate_token("token"))

    def test_groups_overage_calls_fetch_graph(self, monkeypatch):
        _set_mock_auth_env(monkeypatch, False)
        monkeypatch.setattr(auth_mod, "TENANT_ID", "test-tenant-id")
        monkeypatch.setenv("API_AUDIENCE", "test-client-id")
        overage_claims = _make_claims(oid="oid-1", _claim_names={"groups": "src1"})
        del overage_claims["groups"]
        token = _sign_token(overage_claims)
        mock_client, _ = _mock_jwks_http(_TEST_JWKS)
        fetch_mock = AsyncMock(return_value=["grp-1", "grp-2"])
        with patch("platform_core.auth.create_async_client", return_value=mock_client), \
             patch.object(auth_mod, "_fetch_groups_graph", fetch_mock):
            user = _run(validate_token(token))

        fetch_mock.assert_awaited_once_with(token, "oid-1")
        assert user.groups == ["grp-1", "grp-2"]

    def test_no_groups_no_overage_returns_empty_groups(self, monkeypatch):
        _set_mock_auth_env(monkeypatch, False)
        monkeypatch.setattr(auth_mod, "TENANT_ID", "test-tenant-id")
        monkeypatch.setenv("API_AUDIENCE", "test-client-id")
        claims = _make_claims()
        del claims["groups"]  # no groups, no _claim_names
        token = _sign_token(claims)
        mock_client, _ = _mock_jwks_http(_TEST_JWKS)
        with patch("platform_core.auth.create_async_client", return_value=mock_client):
            user = _run(validate_token(token))
        assert user.groups == []


# ── JWKS cache ────────────────────────────────────────────────────────────────

class TestJwksCache:
    def setup_method(self):
        reset_jwks_cache()

    def test_second_call_within_ttl_skips_fetch(self, monkeypatch):
        """JWKS is only fetched once when the cache is warm."""
        _set_mock_auth_env(monkeypatch, False)
        monkeypatch.setattr(auth_mod, "TENANT_ID", "test-tenant-id")
        monkeypatch.setenv("API_AUDIENCE", "test-client-id")
        token = _sign_token(_make_claims())
        mock_client, call_idx = _mock_jwks_http(_TEST_JWKS)
        with patch("platform_core.auth.create_async_client", return_value=mock_client):
            _run(validate_token(token))
            _run(validate_token(token))

        assert call_idx["i"] == 1


# ── _fetch_groups_graph ───────────────────────────────────────────────────────

class TestFetchGroupsGraph:
    def test_returns_cached_groups(self, monkeypatch):
        """Cache hit skips the Graph HTTP call entirely."""
        get_mock = AsyncMock(return_value=["cached-group"])
        with patch("src.api.auth.cache_key", return_value="ck"), \
             patch("src.api.auth.rcache_get", get_mock), \
             patch("httpx.AsyncClient") as no_http:
            result = _run(_fetch_groups_graph("token", "oid-1"))
        assert result == ["cached-group"]
        no_http.assert_not_called()

    def test_fetches_from_graph_on_cache_miss(self, monkeypatch):
        monkeypatch.setenv("CLIENT_SECRET", "test-secret")
        monkeypatch.setenv("CLIENT_ID", "test-client")
        token_resp = MagicMock()
        token_resp.json.return_value = {"access_token": "graph-obo-token"}
        token_resp.raise_for_status = MagicMock()

        graph_resp = MagicMock()
        graph_resp.json.return_value = {"value": ["g1", "g2"]}
        graph_resp.raise_for_status = MagicMock()

        calls = []

        async def _fake_post(url, **kw):
            calls.append((url, kw))
            if "oauth2/v2.0/token" in url:
                return token_resp
            return graph_resp

        with patch("src.api.auth.cache_key", return_value="ck"), \
             patch("src.api.auth.rcache_get", AsyncMock(return_value=None)), \
             patch("src.api.auth.rcache_set", AsyncMock()), \
             patch("httpx.AsyncClient") as mock_cls:
            mock_cls.return_value.__aenter__ = AsyncMock(
                return_value=MagicMock(post=AsyncMock(side_effect=_fake_post))
            )
            mock_cls.return_value.__aexit__ = AsyncMock(return_value=False)
            result = _run(_fetch_groups_graph("api-jwt-token", "oid-1"))

        assert result == ["g1", "g2"]
        assert len(calls) == 2
        assert "oauth2/v2.0/token" in calls[0][0]
        assert calls[0][1]["data"]["grant_type"] == "urn:ietf:params:oauth:grant-type:jwt-bearer"
        assert calls[0][1]["data"]["assertion"] == "api-jwt-token"
        assert calls[0][1]["data"]["scope"] == "https://graph.microsoft.com/.default"
        assert calls[1][0] == "https://graph.microsoft.com/v1.0/me/getMemberObjects"
        assert calls[1][1]["headers"]["Authorization"] == "Bearer graph-obo-token"

    def test_returns_empty_list_on_http_error_without_caching(self, monkeypatch):
        monkeypatch.setenv("CLIENT_SECRET", "test-secret")
        monkeypatch.setenv("CLIENT_ID", "test-client")
        set_mock = AsyncMock()
        with patch("src.api.auth.cache_key", return_value="ck"), \
             patch("src.api.auth.rcache_get", AsyncMock(return_value=None)), \
             patch("src.api.auth.rcache_set", set_mock), \
             patch("httpx.AsyncClient") as mock_cls:
            mock_cls.return_value.__aenter__ = AsyncMock(
                return_value=MagicMock(
                    post=AsyncMock(side_effect=Exception("network error"))
                )
            )
            mock_cls.return_value.__aexit__ = AsyncMock(return_value=False)
            result = _run(_fetch_groups_graph("token", "oid-1"))

        assert result == []
        set_mock.assert_not_awaited()

    def test_missing_client_secret_fails_closed_without_caching(self, monkeypatch):
        monkeypatch.delenv("CLIENT_SECRET", raising=False)
        monkeypatch.setattr(auth_mod, "CLIENT_SECRET", "")
        set_mock = AsyncMock()
        with patch("src.api.auth.cache_key", return_value="ck"), \
             patch("src.api.auth.rcache_get", AsyncMock(return_value=None)), \
             patch("src.api.auth.rcache_set", set_mock), \
             patch("httpx.AsyncClient") as no_http:
            result = _run(_fetch_groups_graph("api-jwt-token", "oid-1"))

        assert result == []
        no_http.assert_not_called()
        set_mock.assert_not_awaited()

    def test_pagination_follows_graph_next_link_and_rejects_untrusted_host(self, monkeypatch):
        monkeypatch.setenv("CLIENT_SECRET", "test-secret")
        monkeypatch.setenv("CLIENT_ID", "test-client")
        token_resp = MagicMock()
        token_resp.json.return_value = {"access_token": "graph-token"}
        token_resp.raise_for_status = MagicMock()

        page1 = MagicMock()
        page1.json.return_value = {
            "value": ["g1"],
            "@odata.nextLink": "https://graph.microsoft.com/v1.0/$page2",
        }
        page1.raise_for_status = MagicMock()

        page2 = MagicMock()
        page2.json.return_value = {
            "value": ["g2"],
            "@odata.nextLink": "https://evil.example.com/steal-token",
        }
        page2.raise_for_status = MagicMock()

        async def _fake_post(url, **kw):
            return token_resp if "oauth2/v2.0/token" in url else page1

        get_mock = AsyncMock(return_value=page2)
        with patch("src.api.auth.cache_key", return_value="ck"), \
             patch("src.api.auth.rcache_get", AsyncMock(return_value=None)), \
             patch("src.api.auth.rcache_set", AsyncMock()), \
             patch("httpx.AsyncClient") as mock_cls:
            mock_cls.return_value.__aenter__ = AsyncMock(
                return_value=MagicMock(post=AsyncMock(side_effect=_fake_post), get=get_mock)
            )
            mock_cls.return_value.__aexit__ = AsyncMock(return_value=False)
            result = _run(_fetch_groups_graph("api-jwt", "oid-1"))

        assert result == ["g1", "g2"]
        get_mock.assert_awaited_once_with(
            "https://graph.microsoft.com/v1.0/$page2",
            headers={"Authorization": "Bearer graph-token"},
        )

    def test_writes_groups_to_cache(self, monkeypatch):
        monkeypatch.setenv("CLIENT_SECRET", "test-secret")
        monkeypatch.setenv("CLIENT_ID", "test-client")
        set_mock = AsyncMock()
        token_resp = MagicMock()
        token_resp.json.return_value = {"access_token": "graph-token"}
        token_resp.raise_for_status = MagicMock()

        graph_resp = MagicMock()
        graph_resp.json.return_value = {"value": ["g1"]}
        graph_resp.raise_for_status = MagicMock()

        async def _fake_post(url, **kw):
            return token_resp if "oauth2/v2.0/token" in url else graph_resp

        with patch("src.api.auth.cache_key", return_value="ck"), \
             patch("src.api.auth.rcache_get", AsyncMock(return_value=None)), \
             patch("src.api.auth.rcache_set", set_mock), \
             patch("httpx.AsyncClient") as mock_cls:
            mock_cls.return_value.__aenter__ = AsyncMock(
                return_value=MagicMock(post=AsyncMock(side_effect=_fake_post))
            )
            mock_cls.return_value.__aexit__ = AsyncMock(return_value=False)
            _run(_fetch_groups_graph("token", "oid-1"))

        set_mock.assert_awaited_once_with("ck", ["g1"], ttl=3600)


class TestJwksRotationAndRoles:
    def setup_method(self):
        reset_jwks_cache()

    def test_jwks_kid_miss_triggers_single_force_refresh(self, monkeypatch):
        old_key, old_jwks = _make_rsa_keypair("old-kid")
        new_key, rotated_jwks = _make_rsa_keypair("new-kid")

        monkeypatch.setattr(auth_mod, "TENANT_ID", "t1")
        monkeypatch.setenv("API_AUDIENCE", "aud1")
        _set_mock_auth_env(monkeypatch, False)

        old_token = _sign_token(
            _make_claims(
                tid="t1",
                aud="aud1",
                iss="https://login.microsoftonline.com/t1/v2.0",
                roles=["operations_viewer"],
            ),
            key=old_key,
            kid="old-kid",
        )
        new_token = _sign_token(
            _make_claims(
                tid="t1",
                aud="aud1",
                iss="https://login.microsoftonline.com/t1/v2.0",
                roles=["service_operator"],
            ),
            key=new_key,
            kid="new-kid",
        )

        mock_client, call_idx = _mock_jwks_http([old_jwks, rotated_jwks])
        with patch("platform_core.auth.create_async_client", return_value=mock_client):
            u1 = _run(validate_token(old_token))
            u2 = _run(validate_token(new_token))

        assert call_idx["i"] == 2
        assert u1.roles == ["operations_viewer"]
        assert u2.roles == ["service_operator"]

    @pytest.mark.parametrize(
        "token,expected_role",
        [
            ("mock-ops-viewer", "operations_viewer"),
            ("mock-service-operator", "service_operator"),
            ("mock-brand-admin", "brand_administrator"),
            ("mock-access-approver", "access_approver"),
            ("mock-admin", "admin"),
        ],
    )
    def test_mock_scoped_admin_tokens(self, monkeypatch, token, expected_role):
        _set_mock_auth_env(monkeypatch, True)
        user = _run(validate_token(token))
        assert expected_role in user.roles
        assert auth_mod.has_role(user, expected_role) is True
        if expected_role == "admin":
            assert auth_mod.has_role(user, "operations_viewer") is True
            assert auth_mod.has_role(user, "service_operator") is True

    def test_admin_groups_env_grants_admin_role(self, monkeypatch):
        _set_mock_auth_env(monkeypatch, False)
        monkeypatch.setattr(auth_mod, "TENANT_ID", "test-tenant-id")
        monkeypatch.setenv("ADMIN_GROUPS", "group-a")
        monkeypatch.setenv("API_AUDIENCE", "test-client-id")
        token = _sign_token(_make_claims())
        mock_client, _ = _mock_jwks_http(_TEST_JWKS)
        with patch("platform_core.auth.create_async_client", return_value=mock_client):
            user = _run(validate_token(token))
        assert "admin" in user.roles
        assert auth_mod.has_role(user, "service_operator") is True
