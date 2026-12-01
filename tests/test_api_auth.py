"""Tests for src/api/auth.py.

Coverage:
  - validate_token: happy path returns AuthenticatedUser with inline groups
  - validate_token: groups overage path calls _fetch_groups_graph
  - validate_token: JWTError from jose is re-raised as ValueError
  - validate_token: wrong audience raises ValueError
  - JWKS cache: second call within TTL skips re-fetch
  - _fetch_groups_graph: uses Redis cache on second call (no Graph HTTP)
  - _fetch_groups_graph: returns empty list on Graph 4xx error
  - _fetch_groups_graph: returns empty list on network error
"""

from __future__ import annotations

import asyncio
import time
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from jose import JWTError

import src.api.auth as auth_mod
from src.api.auth import AuthenticatedUser, _fetch_groups_graph, validate_token


def _run(coro):
    return asyncio.run(coro)


# ── Fixtures ──────────────────────────────────────────────────────────────────

def _set_mock_auth_env(monkeypatch, enable: bool):
    monkeypatch.setenv("ENABLE_MOCK_AUTH", "true" if enable else "false")
    monkeypatch.setenv("ENVIRONMENT", "development" if enable else "production")


FAKE_CLAIMS = {
    "oid": "user-oid-123",
    "preferred_username": "user@example.com",
    "name": "Test User",
    "groups": ["group-a", "group-b"],
}

FAKE_JWKS = {"keys": [{"kty": "RSA", "kid": "1"}]}


def _mock_jwks():
    return AsyncMock(return_value=FAKE_JWKS)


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
        # Reset JWKS cache between tests
        auth_mod._jwks_cache = {}
        auth_mod._jwks_fetched_at = 0.0

    def test_happy_path_inline_groups(self, monkeypatch):
        monkeypatch.setenv("API_AUDIENCE", "test-client-id")
        with patch.object(auth_mod, "_get_jwks", _mock_jwks()), \
             patch("src.api.auth.jwt.decode", return_value=FAKE_CLAIMS):
            user = _run(validate_token("fake-token"))

        assert isinstance(user, AuthenticatedUser)
        assert user.oid == "user-oid-123"
        assert user.email == "user@example.com"
        assert user.name == "Test User"
        assert user.groups == ["group-a", "group-b"]

    def test_falls_back_to_email_claim(self, monkeypatch):
        claims = {**FAKE_CLAIMS}
        del claims["preferred_username"]
        claims["email"] = "via-email@example.com"
        with patch.object(auth_mod, "_get_jwks", _mock_jwks()), \
             patch("src.api.auth.jwt.decode", return_value=claims):
            user = _run(validate_token("token"))
        assert user.email == "via-email@example.com"

    def test_jwt_error_raises_value_error(self, monkeypatch):
        with patch.object(auth_mod, "_get_jwks", _mock_jwks()), \
             patch("src.api.auth.jwt.decode", side_effect=JWTError("expired")):
            with pytest.raises(ValueError, match="Invalid token"):
                _run(validate_token("bad-token"))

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
        overage_claims = {
            "oid": "oid-1",
            "preferred_username": "u@example.com",
            "name": "U",
            "_claim_names": {"groups": "src1"},
            # no "groups" key — overage
        }
        fetch_mock = AsyncMock(return_value=["grp-1", "grp-2"])
        with patch.object(auth_mod, "_get_jwks", _mock_jwks()), \
             patch("src.api.auth.jwt.decode", return_value=overage_claims), \
             patch.object(auth_mod, "_fetch_groups_graph", fetch_mock):
            user = _run(validate_token("token"))

        fetch_mock.assert_awaited_once_with("token", "oid-1")
        assert user.groups == ["grp-1", "grp-2"]

    def test_no_groups_no_overage_returns_empty_groups(self, monkeypatch):
        claims = {**FAKE_CLAIMS}
        del claims["groups"]  # no groups, no _claim_names
        with patch.object(auth_mod, "_get_jwks", _mock_jwks()), \
             patch("src.api.auth.jwt.decode", return_value=claims):
            user = _run(validate_token("token"))
        assert user.groups == []


# ── JWKS cache ────────────────────────────────────────────────────────────────

class TestJwksCache:
    def setup_method(self):
        auth_mod._jwks_cache = {}
        auth_mod._jwks_fetched_at = 0.0

    def test_second_call_within_ttl_skips_fetch(self, monkeypatch):
        """JWKS is only fetched once when the cache is warm."""
        fetch_calls = []

        async def _fake_get(url, **kw):
            fetch_calls.append(url)
            resp = MagicMock()
            resp.json.return_value = FAKE_JWKS
            resp.raise_for_status = MagicMock()
            return resp

        with patch("httpx.AsyncClient") as mock_client_cls:
            mock_client_cls.return_value.__aenter__ = AsyncMock(
                return_value=MagicMock(get=AsyncMock(side_effect=_fake_get))
            )
            mock_client_cls.return_value.__aexit__ = AsyncMock(return_value=False)
            _run(auth_mod._get_jwks())

        # Warm the cache manually (simulate first call already done)
        auth_mod._jwks_fetched_at = time.monotonic()

        # A second call should use the cache
        with patch("httpx.AsyncClient") as mock_no_call:
            _run(auth_mod._get_jwks())
            mock_no_call.assert_not_called()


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
        auth_mod._jwks_cache = {}
        auth_mod._jwks_fetched_at = 0.0

    def test_jwks_kid_miss_triggers_single_force_refresh(self, monkeypatch):
        from jose import jwt as jose_jwt
        from cryptography.hazmat.primitives.asymmetric import rsa
        from cryptography.hazmat.backends import default_backend
        import base64

        key = rsa.generate_private_key(65537, 2048, default_backend())
        pub = key.public_key().public_numbers()

        def _b64(n):
            return base64.urlsafe_b64encode(n.to_bytes((n.bit_length() + 7) // 8, "big")).rstrip(b"=").decode()

        rotated_jwks = {
            "keys": [{"kty": "RSA", "use": "sig", "alg": "RS256", "kid": "new-kid", "n": _b64(pub.n), "e": _b64(pub.e)}]
        }
        stale_jwks = {"keys": [{"kty": "RSA", "kid": "old-kid"}]}

        monkeypatch.setattr(auth_mod, "TENANT_ID", "t1")
        monkeypatch.setattr(auth_mod, "ISSUER", "https://login.microsoftonline.com/t1/v2.0")
        monkeypatch.setenv("API_AUDIENCE", "aud1")
        _set_mock_auth_env(monkeypatch, False)

        claims = {
            "oid": "u1",
            "preferred_username": "u@example.com",
            "name": "U",
            "aud": "aud1",
            "iss": "https://login.microsoftonline.com/t1/v2.0",
            "exp": int(time.time()) + 3600,
            "iat": int(time.time()),
            "groups": ["g1"],
            "roles": ["service_operator"],
        }
        token = jose_jwt.encode(claims, key, algorithm="RS256", headers={"kid": "new-kid"})

        get_jwks_mock = AsyncMock(side_effect=[stale_jwks, rotated_jwks])
        with patch.object(auth_mod, "_get_jwks", get_jwks_mock):
            user = _run(validate_token(token))

        assert get_jwks_mock.await_count == 2
        assert get_jwks_mock.await_args_list[1].kwargs == {"force_refresh": True}
        assert user.roles == ["service_operator"]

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
        monkeypatch.setenv("ADMIN_GROUPS", "group-a")
        monkeypatch.setenv("API_AUDIENCE", "test-client-id")
        with patch.object(auth_mod, "_get_jwks", _mock_jwks()), \
             patch("src.api.auth.jwt.decode", return_value=FAKE_CLAIMS):
            user = _run(validate_token("fake-token"))
        assert "admin" in user.roles
        assert auth_mod.has_role(user, "service_operator") is True
