"""Tests for src/auth_graph.py — Entra ID groups overage handling.

Coverage:
  - has_groups_overage: True only when inline groups missing AND
    _claim_names.groups is set
  - fetch_member_groups: success path returns the value array
  - fetch_member_groups: pagination follows @odata.nextLink
  - fetch_member_groups: 5xx → returns [] and logs warning (fail closed)
  - fetch_member_groups: 403 (missing User.Read scope) → returns [] and logs warning
  - fetch_member_groups: network error → returns [] and logs warning
  - fetch_member_groups: cache hit on second call within TTL
  - fetch_member_groups: cache miss after TTL expiry
  - fetch_member_groups: empty user_oid path doesn't break
  - _resolve_user_groups: inline groups → uses them, never calls Graph
  - _resolve_user_groups: overage → calls fetch_member_groups
  - _resolve_user_groups: neither → returns []
"""

from __future__ import annotations

import json
import logging
from unittest.mock import patch

import httpx
import pytest


# ── has_groups_overage ───────────────────────────────────────────────────────

class TestHasGroupsOverage:
    def test_inline_groups_present_returns_false(self):
        from src.auth_graph import has_groups_overage
        assert has_groups_overage({"groups": ["g1", "g2"]}) is False

    def test_inline_groups_with_claim_names_still_false(self):
        """If both inline groups and _claim_names exist, prefer inline."""
        from src.auth_graph import has_groups_overage
        claims = {
            "groups": ["g1"],
            "_claim_names": {"groups": "src1"},
        }
        assert has_groups_overage(claims) is False

    def test_overage_indicator_returns_true(self):
        from src.auth_graph import has_groups_overage
        claims = {
            "_claim_names": {"groups": "src1"},
            "_claim_sources": {"src1": {"endpoint": "https://graph..."}},
        }
        assert has_groups_overage(claims) is True

    def test_no_groups_no_indicator_returns_false(self):
        """Tenant with no group config at all — not an overage."""
        from src.auth_graph import has_groups_overage
        assert has_groups_overage({}) is False

    def test_claim_names_without_groups_key_returns_false(self):
        from src.auth_graph import has_groups_overage
        claims = {"_claim_names": {"roles": "src1"}}
        assert has_groups_overage(claims) is False

    def test_handles_none_claim_names(self):
        from src.auth_graph import has_groups_overage
        assert has_groups_overage({"_claim_names": None}) is False


# ── fetch_member_groups ──────────────────────────────────────────────────────

@pytest.fixture(autouse=True)
def _clear_cache_between_tests():
    """Ensure each test starts with an empty cache."""
    import src.auth_graph as ag
    ag.clear_groups_cache()
    yield
    ag.clear_groups_cache()


def _mock_graph_client(handler):
    """Build an httpx.Client backed by MockTransport and return a patcher for create_sync_client."""
    def _factory(**kwargs):
        return httpx.Client(transport=httpx.MockTransport(handler), timeout=kwargs.get("timeout", 15))
    return patch("src.auth_graph.create_sync_client", side_effect=_factory)


class TestFetchMemberGroups:
    def test_success_returns_value_list(self):
        from src.auth_graph import fetch_member_groups
        recorded = []

        def _handler(request: httpx.Request) -> httpx.Response:
            recorded.append(request)
            return httpx.Response(200, json={"value": ["g1", "g2", "g3"]})

        with _mock_graph_client(_handler):
            result = fetch_member_groups("tok", "user-oid-1")
        assert result == ["g1", "g2", "g3"]
        assert len(recorded) == 1
        assert recorded[0].method == "POST"
        assert json.loads(recorded[0].content) == {"securityEnabledOnly": True}
        assert recorded[0].headers["Authorization"] == "Bearer tok"

    def test_pagination_follows_next_link(self):
        from src.auth_graph import fetch_member_groups
        recorded = []

        def _handler(request: httpx.Request) -> httpx.Response:
            recorded.append((request.method, str(request.url)))
            if request.method == "POST":
                return httpx.Response(200, json={
                    "value": ["g1", "g2"],
                    "@odata.nextLink": "https://graph.microsoft.com/v1.0/$page2",
                })
            if str(request.url).endswith("$page2"):
                return httpx.Response(200, json={
                    "value": ["g3", "g4"],
                    "@odata.nextLink": "https://graph.microsoft.com/v1.0/$page3",
                })
            return httpx.Response(200, json={"value": ["g5"]})

        with _mock_graph_client(_handler):
            result = fetch_member_groups("tok", "user-oid-2")
        assert result == ["g1", "g2", "g3", "g4", "g5"]
        assert len(recorded) == 3
        assert recorded[0][0] == "POST"
        assert recorded[1][0] == "GET"
        assert recorded[2][0] == "GET"

    def test_5xx_returns_empty_and_logs_warning(self, caplog):
        from src.auth_graph import fetch_member_groups

        def _handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(503, json={"error": "down"})

        with caplog.at_level(logging.WARNING, logger="src.auth_graph"):
            with _mock_graph_client(_handler):
                result = fetch_member_groups("tok", "user-oid-3")
        assert result == []  # fail-closed
        assert any("Failed to fetch groups" in rec.message for rec in caplog.records)

    def test_403_returns_empty_and_logs_warning(self, caplog):
        """Missing User.Read scope → 403 → empty (no silent grant)."""
        from src.auth_graph import fetch_member_groups

        def _handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(403, json={"error": {"code": "Forbidden"}})

        with caplog.at_level(logging.WARNING, logger="src.auth_graph"):
            with _mock_graph_client(_handler):
                result = fetch_member_groups("tok", "user-oid-4")
        assert result == []
        assert any("Failed to fetch groups" in rec.message for rec in caplog.records)

    def test_network_error_returns_empty(self, caplog):
        from src.auth_graph import fetch_member_groups

        def _handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("dns", request=request)

        with caplog.at_level(logging.WARNING, logger="src.auth_graph"):
            with _mock_graph_client(_handler):
                result = fetch_member_groups("tok", "user-oid-5")
        assert result == []
        assert any("dns" in rec.message for rec in caplog.records)

    def test_generic_exception_returns_empty_and_logs_warning(self, caplog):
        from src.auth_graph import fetch_member_groups
        with caplog.at_level(logging.WARNING, logger="src.auth_graph"):
            with patch("src.auth_graph._call_get_member_objects") as m:
                m.side_effect = Exception("generic error")
                result = fetch_member_groups("tok", "user-oid-6")
        assert result == []
        assert any("generic error" in rec.message for rec in caplog.records)

    def test_cache_hit_within_ttl(self):
        from src.auth_graph import fetch_member_groups
        calls = {"n": 0}

        def _handler(request: httpx.Request) -> httpx.Response:
            calls["n"] += 1
            return httpx.Response(200, json={"value": ["g1"]})

        with _mock_graph_client(_handler):
            first = fetch_member_groups("tok", "user-oid-cache")
            second = fetch_member_groups("tok", "user-oid-cache")
        assert first == ["g1"]
        assert second == ["g1"]
        assert calls["n"] == 1

    def test_cache_miss_after_ttl_expiry(self):
        from src.auth_graph import fetch_member_groups
        import src.auth_graph as ag

        with _mock_graph_client(lambda req: httpx.Response(200, json={"value": ["g1"]})):
            fetch_member_groups("tok", "user-oid-ttl")

        # Force the cache entry to be older than the TTL.
        with ag._CACHE_LOCK:
            ts, groups = ag._GROUPS_CACHE["user-oid-ttl"]
            ag._GROUPS_CACHE["user-oid-ttl"] = (ts - ag.GROUPS_TTL_S - 1, groups)

        calls = {"n": 0}

        def _handler2(request: httpx.Request) -> httpx.Response:
            calls["n"] += 1
            return httpx.Response(200, json={"value": ["g1", "g2"]})

        with _mock_graph_client(_handler2):
            result = fetch_member_groups("tok", "user-oid-ttl")
        assert result == ["g1", "g2"]
        assert calls["n"] == 1

    def test_empty_oid_skips_cache(self):
        """Without an OID we still query Graph but never cache the result."""
        from src.auth_graph import fetch_member_groups
        import src.auth_graph as ag

        calls = {"n": 0}

        def _handler(request: httpx.Request) -> httpx.Response:
            calls["n"] += 1
            return httpx.Response(200, json={"value": ["g1"]})

        with _mock_graph_client(_handler):
            fetch_member_groups("tok", "")
            fetch_member_groups("tok", "")
        assert calls["n"] == 2
        assert ag._GROUPS_CACHE == {}

    def test_returns_empty_list_when_value_missing(self):
        from src.auth_graph import fetch_member_groups
        with _mock_graph_client(lambda req: httpx.Response(200, json={})):
            result = fetch_member_groups("tok", "user-oid-empty")
        assert result == []


class TestClearGroupsCache:
    def test_clear_specific_oid(self):
        from src.auth_graph import clear_groups_cache, fetch_member_groups
        calls = {"n": 0}

        def _handler(request: httpx.Request) -> httpx.Response:
            calls["n"] += 1
            return httpx.Response(200, json={"value": ["g1"]})

        with _mock_graph_client(_handler):
            fetch_member_groups("tok", "u1")
            fetch_member_groups("tok", "u2")
            n = clear_groups_cache("u1")
            fetch_member_groups("tok", "u2")  # cache hit, no new POST
            fetch_member_groups("tok", "u1")  # cache miss → POST
        assert n == 1
        assert calls["n"] == 3

    def test_clear_all_with_no_oid_arg(self):
        from src.auth_graph import clear_groups_cache, fetch_member_groups
        with _mock_graph_client(lambda req: httpx.Response(200, json={"value": ["g1"]})):
            fetch_member_groups("tok", "u1")
            fetch_member_groups("tok", "u2")
            fetch_member_groups("tok", "u3")
            n = clear_groups_cache()
        assert n == 3

    def test_clear_unknown_oid_returns_zero(self):
        from src.auth_graph import clear_groups_cache
        assert clear_groups_cache("never-cached") == 0

    def test_clear_empty_cache_returns_zero(self):
        from src.auth_graph import clear_groups_cache
        assert clear_groups_cache() == 0


# ── _resolve_user_groups (auth.py integration) ──────────────────────────────

class TestResolveUserGroups:
    def test_inline_groups_take_precedence(self):
        from src.auth import _resolve_user_groups
        with patch("src.auth_graph.fetch_member_groups") as mocked:
            result = _resolve_user_groups(
                {"groups": ["a", "b"], "oid": "u1"},
                "tok",
            )
        assert result == ["a", "b"]
        mocked.assert_not_called()

    def test_overage_calls_fetch_member_groups(self):
        from src.auth import _resolve_user_groups
        # Patch where the function is *imported into* auth.py at call-time
        # — _resolve_user_groups uses a local import of src.auth_graph, so
        # patching the source module is enough.
        with patch("src.auth_graph.fetch_member_groups") as mocked:
            mocked.return_value = ["g1", "g2", "g3"]
            result = _resolve_user_groups(
                {
                    "_claim_names": {"groups": "src1"},
                    "_claim_sources": {"src1": {"endpoint": "https://graph..."}},
                    "oid": "user-oid-overage",
                },
                "access-tok",
            )
        assert result == ["g1", "g2", "g3"]
        mocked.assert_called_once_with("access-tok", "user-oid-overage")

    def test_no_groups_no_overage_returns_empty(self):
        from src.auth import _resolve_user_groups
        with patch("src.auth_graph.fetch_member_groups") as mocked:
            result = _resolve_user_groups({"oid": "u3"}, "tok")
        assert result == []
        mocked.assert_not_called()

    def test_inline_empty_list_is_used_not_overage(self):
        """An inline empty list means 'tenant has no groups', not 'overage'.
        Don't fall through to Graph in that case."""
        from src.auth import _resolve_user_groups
        with patch("src.auth_graph.fetch_member_groups") as mocked:
            result = _resolve_user_groups(
                {"groups": [], "oid": "u4"},
                "tok",
            )
        assert result == []
        mocked.assert_not_called()

    def test_pagination_caps_at_100_pages(self, caplog):
        from src.auth_graph import fetch_member_groups
        counts = {"post": 0, "get": 0}

        def _handler(request: httpx.Request) -> httpx.Response:
            if request.method == "POST":
                counts["post"] += 1
                return httpx.Response(200, json={
                    "value": ["g1"],
                    "@odata.nextLink": "https://graph.microsoft.com/v1.0/$page1",
                })
            counts["get"] += 1
            page = int(str(request.url).split("$page")[-1])
            return httpx.Response(200, json={
                "value": ["g_next"],
                "@odata.nextLink": f"https://graph.microsoft.com/v1.0/$page{page + 1}",
            })

        with caplog.at_level(logging.ERROR, logger="src.auth_graph"):
            with _mock_graph_client(_handler):
                result = fetch_member_groups("tok", "user-oid-loop")

        assert len(result) == 101
        assert counts["post"] == 1
        assert counts["get"] == 100
        assert any("returned >100 pages" in rec.message for rec in caplog.records)

    def test_pagination_breaks_on_duplicate_url(self, caplog):
        from src.auth_graph import fetch_member_groups
        counts = {"post": 0, "get": 0}

        def _handler(request: httpx.Request) -> httpx.Response:
            if request.method == "POST":
                counts["post"] += 1
                return httpx.Response(200, json={
                    "value": ["g1"],
                    "@odata.nextLink": "https://graph.microsoft.com/v1.0/$page1",
                })
            counts["get"] += 1
            return httpx.Response(200, json={
                "value": ["g_next"],
                "@odata.nextLink": "https://graph.microsoft.com/v1.0/$page1",
            })

        with caplog.at_level(logging.WARNING, logger="src.auth_graph"):
            with _mock_graph_client(_handler):
                result = fetch_member_groups("tok", "user-oid-buggy-loop")

        assert len(result) == 2
        assert counts["post"] == 1
        assert counts["get"] == 1
        assert any("duplicate @odata.nextLink" in rec.message for rec in caplog.records)

    def test_pagination_aborts_on_untrusted_next_link(self, caplog):
        from src.auth_graph import fetch_member_groups
        get_urls = []

        def _handler(request: httpx.Request) -> httpx.Response:
            if request.method == "GET":
                get_urls.append(str(request.url))
            return httpx.Response(200, json={
                "value": ["g1"],
                "@odata.nextLink": "https://attacker.example.com/steal",
            })

        with caplog.at_level(logging.WARNING, logger="src.auth_graph"):
            with _mock_graph_client(_handler):
                result = fetch_member_groups("secret-token", "user-oid-ssrf")

        assert result == ["g1"]
        assert get_urls == []
        assert any("Refusing untrusted @odata.nextLink" in rec.message for rec in caplog.records)
