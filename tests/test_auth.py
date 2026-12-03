"""
Tests for src/auth.py RBAC functions.

This module provides focused unit tests for is_pipeline_user(), is_admin(),
and is_power_user().
"""

from __future__ import annotations

import pytest

from src.auth import is_pipeline_user, is_admin
from src.personalization import is_power_user

@pytest.fixture(autouse=True)
def mock_session_state(monkeypatch):
    """Ensure st.session_state is clean for each test and mocked safely."""
    monkeypatch.setattr("src.auth.st.session_state", {})
    monkeypatch.setattr("src.personalization.st.session_state", {})

class TestIsPipelineUser:
    def test_false_when_env_unset(self, monkeypatch):
        """is_pipeline_user returns False when PIPELINE_GROUPS is not set."""
        monkeypatch.delenv("PIPELINE_GROUPS", raising=False)
        monkeypatch.setattr("src.auth.st.session_state", {"user_groups": ["any_group"]})
        assert is_pipeline_user() is False

    def test_false_when_env_empty(self, monkeypatch):
        """is_pipeline_user returns False when PIPELINE_GROUPS is empty string."""
        monkeypatch.setenv("PIPELINE_GROUPS", "")
        monkeypatch.setattr("src.auth.st.session_state", {"user_groups": ["any_group"]})
        assert is_pipeline_user() is False

    def test_false_when_no_session_groups(self, monkeypatch):
        """is_pipeline_user returns False when user_groups is missing from session."""
        monkeypatch.setenv("PIPELINE_GROUPS", "pipe_group")
        monkeypatch.setattr("src.auth.st.session_state", {})
        assert is_pipeline_user() is False

    def test_false_when_groups_empty(self, monkeypatch):
        """is_pipeline_user returns False when user_groups is an empty list."""
        monkeypatch.setenv("PIPELINE_GROUPS", "pipe_group")
        monkeypatch.setattr("src.auth.st.session_state", {"user_groups": []})
        assert is_pipeline_user() is False

    def test_false_when_no_matching_groups(self, monkeypatch):
        """is_pipeline_user returns False when user's groups don't overlap with PIPELINE_GROUPS."""
        monkeypatch.setenv("PIPELINE_GROUPS", "pipe_group")
        monkeypatch.setattr("src.auth.st.session_state", {"user_groups": ["standard_user_group"]})
        assert is_pipeline_user() is False

    def test_false_when_user_groups_is_none(self, monkeypatch):
        """is_pipeline_user returns False when user_groups in session state is explicitly None."""
        monkeypatch.setenv("PIPELINE_GROUPS", "pipe_group")
        monkeypatch.setattr("src.auth.st.session_state", {"user_groups": None})
        assert is_pipeline_user() is False

    def test_true_when_group_matches(self, monkeypatch):
        """is_pipeline_user returns True when user belongs to PIPELINE_GROUPS."""
        monkeypatch.setenv("ENABLE_PIPELINES", "true")
        monkeypatch.setenv("PIPELINE_GROUPS", "pipe_group")
        monkeypatch.setattr("src.auth.st.session_state", {"user_groups": ["pipe_group", "other_group"]})
        assert is_pipeline_user() is True

    def test_true_with_multiple_env_groups(self, monkeypatch):
        """is_pipeline_user works with comma-separated PIPELINE_GROUPS."""
        monkeypatch.setenv("ENABLE_PIPELINES", "true")
        monkeypatch.setenv("PIPELINE_GROUPS", "other_group, pipe_group ")
        monkeypatch.setattr("src.auth.st.session_state", {"user_groups": ["pipe_group"]})
        assert is_pipeline_user() is True


class TestIsAdmin:
    def test_false_when_env_unset(self, monkeypatch):
        monkeypatch.delenv("ADMIN_GROUPS", raising=False)
        monkeypatch.setattr("src.auth.st.session_state", {"user_groups": ["admin_group"]})
        assert is_admin() is False

    @pytest.mark.parametrize(
        "environment,mock_auth,demo_data,setting,group,expected",
        [
            ("development", "true", "true", None, "mock_admin_group", True),
            ("development", "true", "true", None, "finance_group", False),
            ("development", "true", "true", "", "mock_admin_group", False),
            ("development", "true", "true", "custom_admin", "mock_admin_group", False),
            ("development", "false", "true", None, "mock_admin_group", False),
            ("development", "true", "false", None, "mock_admin_group", False),
            ("production", "true", "true", None, "mock_admin_group", False),
        ],
    )
    def test_mock_admin_default(
        self, monkeypatch, environment, mock_auth, demo_data, setting, group, expected
    ):
        monkeypatch.setenv("ENVIRONMENT", environment)
        monkeypatch.setenv("ENABLE_MOCK_AUTH", mock_auth)
        monkeypatch.setenv("DEMO_DATA", demo_data)
        if setting is None:
            monkeypatch.delenv("ADMIN_GROUPS", raising=False)
        else:
            monkeypatch.setenv("ADMIN_GROUPS", setting)
        monkeypatch.setattr("src.auth.st.session_state", {"user_groups": [group]})

        assert is_admin() is expected

    def test_false_when_env_empty(self, monkeypatch):
        """is_admin returns False when ADMIN_GROUPS is empty string."""
        monkeypatch.setenv("ADMIN_GROUPS", "")
        monkeypatch.setattr("src.auth.st.session_state", {"user_groups": ["any_group"]})
        assert is_admin() is False

    def test_false_when_no_session_groups(self, monkeypatch):
        """is_admin returns False when user_groups is missing from session."""
        monkeypatch.setenv("ADMIN_GROUPS", "admin_group")
        monkeypatch.setattr("src.auth.st.session_state", {})
        assert is_admin() is False

    def test_false_when_groups_empty(self, monkeypatch):
        """is_admin returns False when user_groups is an empty list."""
        monkeypatch.setenv("ADMIN_GROUPS", "admin_group")
        monkeypatch.setattr("src.auth.st.session_state", {"user_groups": []})
        assert is_admin() is False

    def test_false_when_no_match(self, monkeypatch):
        monkeypatch.setenv("ADMIN_GROUPS", "admin_group")
        monkeypatch.setattr("src.auth.st.session_state", {"user_groups": ["other_group"]})
        assert is_admin() is False

    def test_true_when_group_matches(self, monkeypatch):
        monkeypatch.setenv("ADMIN_GROUPS", "admin_group")
        monkeypatch.setattr("src.auth.st.session_state", {"user_groups": ["admin_group"]})
        assert is_admin() is True

    def test_true_with_multiple_admin_groups(self, monkeypatch):
        """is_admin works with comma-separated ADMIN_GROUPS."""
        monkeypatch.setenv("ADMIN_GROUPS", "  admin-group1  ,  admin-group2  ")
        monkeypatch.setattr("src.auth.st.session_state", {"user_groups": ["admin-group1"]})
        assert is_admin() is True

    def test_false_when_env_only_commas(self, monkeypatch):
        """is_admin returns False when ADMIN_GROUPS contains only commas and spaces."""
        monkeypatch.setenv("ADMIN_GROUPS", " , ,, ")
        monkeypatch.setattr("src.auth.st.session_state", {"user_groups": ["any_group"]})
        assert is_admin() is False

    def test_case_sensitivity(self, monkeypatch):
        """is_admin is case-sensitive when matching groups."""
        monkeypatch.setenv("ADMIN_GROUPS", "Admin_Group")
        monkeypatch.setattr("src.auth.st.session_state", {"user_groups": ["admin_group"]})
        assert is_admin() is False


class TestIsPowerUserAuth:
    """Tests src.personalization.is_power_user.
    """
    def test_false_when_env_unset(self, monkeypatch):
        monkeypatch.delenv("EDITOR_GROUPS", raising=False)
        monkeypatch.setattr("src.personalization.st.session_state", {"user_groups": ["editor_group"]})
        monkeypatch.setattr("src.personalization.is_editing_enabled", lambda: True)
        assert is_power_user() is False

    def test_false_when_env_empty(self, monkeypatch):
        monkeypatch.setenv("EDITOR_GROUPS", "")
        monkeypatch.setattr("src.personalization.st.session_state", {"user_groups": ["editor_group"]})
        monkeypatch.setattr("src.personalization.is_editing_enabled", lambda: True)
        assert is_power_user() is False

    def test_false_when_no_session_groups(self, monkeypatch):
        monkeypatch.setenv("EDITOR_GROUPS", "editor_group")
        monkeypatch.setattr("src.personalization.st.session_state", {})
        monkeypatch.setattr("src.personalization.is_editing_enabled", lambda: True)
        assert is_power_user() is False

    def test_false_when_groups_empty(self, monkeypatch):
        monkeypatch.setenv("EDITOR_GROUPS", "editor_group")
        monkeypatch.setattr("src.personalization.st.session_state", {"user_groups": []})
        monkeypatch.setattr("src.personalization.is_editing_enabled", lambda: True)
        assert is_power_user() is False

    def test_false_when_no_match(self, monkeypatch):
        monkeypatch.setenv("EDITOR_GROUPS", "editor_group")
        monkeypatch.setattr("src.personalization.st.session_state", {"user_groups": ["other_group"]})
        monkeypatch.setattr("src.personalization.is_editing_enabled", lambda: True)
        assert is_power_user() is False

    def test_false_when_editing_disabled(self, monkeypatch):
        monkeypatch.setenv("EDITOR_GROUPS", "editor_group")
        monkeypatch.setattr("src.personalization.st.session_state", {"user_groups": ["editor_group"]})
        monkeypatch.setattr("src.personalization.is_editing_enabled", lambda: False)
        assert is_power_user() is False

    def test_true_when_group_matches_and_editing_enabled(self, monkeypatch):
        monkeypatch.setenv("EDITOR_GROUPS", "editor_group")
        monkeypatch.setattr("src.personalization.st.session_state", {"user_groups": ["editor_group"]})
        monkeypatch.setattr("src.personalization.is_editing_enabled", lambda: True)
        assert is_power_user() is True

    def test_true_with_multiple_env_groups(self, monkeypatch):
        monkeypatch.setenv("EDITOR_GROUPS", "  editor-group1  ,  editor-group2  ")
        monkeypatch.setattr("src.personalization.st.session_state", {"user_groups": ["editor-group1"]})
        monkeypatch.setattr("src.personalization.is_editing_enabled", lambda: True)
        assert is_power_user() is True


class MockSessionState(dict):
    def __getattr__(self, key):
        try:
            return self[key]
        except KeyError:
            raise AttributeError(key)
    def __setattr__(self, key, value):
        self[key] = value
    def __delattr__(self, key):
        try:
            del self[key]
        except KeyError:
            raise AttributeError(key)

from unittest.mock import MagicMock, patch

class TestResolveUserGroups:
    def test_inline_groups_returns_list(self):
        from src.auth import _resolve_user_groups
        claims = {"groups": ["g1", "g2"]}
        assert _resolve_user_groups(claims, "token") == ["g1", "g2"]

    @patch("src.auth_graph.has_groups_overage")
    @patch("src.auth_graph.fetch_member_groups")
    def test_overage_fetches_from_graph(self, mock_fetch, mock_has_overage):
        from src.auth import _resolve_user_groups
        mock_has_overage.return_value = True
        mock_fetch.return_value = ["g3", "g4"]
        claims = {"oid": "user123"}

        result = _resolve_user_groups(claims, "token")

        assert result == ["g3", "g4"]
        mock_has_overage.assert_called_once_with(claims)
        mock_fetch.assert_called_once_with("token", "user123")

    @patch("src.auth_graph.has_groups_overage")
    def test_no_groups_claim_and_no_overage_returns_empty(self, mock_has_overage):
        from src.auth import _resolve_user_groups
        mock_has_overage.return_value = False
        claims = {}

        result = _resolve_user_groups(claims, "token")

        assert result == []
        mock_has_overage.assert_called_once_with(claims)


class TestGetCatalogStats:
    @patch("src.config.is_demo_mode")
    def test_demo_mode(self, mock_demo_mode):
        from src.auth import _get_catalog_stats
        mock_demo_mode.return_value = True
        with patch("src.demo.data._DEMO_TABLES") as mock_demo_tables:
            mock_demo_tables.__len__.return_value = 10
            mock_demo_tables.__getitem__.return_value.nunique.return_value = 5

            result = _get_catalog_stats()
            assert result == ("10", "5")

    @patch("src.config.is_demo_mode")
    @patch("src.db.queries.run_query")
    def test_live_mode_success(self, mock_run_query, mock_demo_mode):
        from src.auth import _get_catalog_stats
        mock_demo_mode.return_value = False
        import pandas as pd
        mock_run_query.side_effect = [
            pd.DataFrame({"n": [100]}),
            pd.DataFrame({"n": [20]})
        ]

        result = _get_catalog_stats()
        assert result == ("100", "20")

    @patch("src.config.is_demo_mode")
    @patch("src.db.queries.run_query")
    def test_live_mode_empty_results(self, mock_run_query, mock_demo_mode):
        from src.auth import _get_catalog_stats
        mock_demo_mode.return_value = False
        import pandas as pd
        mock_run_query.side_effect = [
            pd.DataFrame(),
            pd.DataFrame()
        ]

        result = _get_catalog_stats()
        assert result == ("—", "—")

    @patch("src.config.is_demo_mode")
    def test_exception_returns_fallback(self, mock_demo_mode):
        from src.auth import _get_catalog_stats
        mock_demo_mode.side_effect = Exception("DB error")

        result = _get_catalog_stats()
        assert result == ("—", "—")


class TestRenderSigninPage:
    @patch("src.auth.st.columns")
    @patch("src.auth.st.markdown")
    @patch("src.auth._get_catalog_stats")
    @patch("src.auth.t", lambda k, **kwargs: k)
    def test_render_signin_page_live(self, mock_get_stats, mock_markdown, mock_columns):
        from src.auth import render_signin_page
        col_hero = MagicMock()
        col_card = MagicMock()
        mock_columns.return_value = [col_hero, col_card]
        mock_get_stats.return_value = ("100", "10")

        # We need to simulate the "with" context manager
        col_hero.__enter__ = MagicMock(return_value=col_hero)
        col_hero.__exit__ = MagicMock(return_value=None)
        col_card.__enter__ = MagicMock(return_value=col_card)
        col_card.__exit__ = MagicMock(return_value=None)

        render_signin_page(auth_url="https://auth.example.com", mock=False)

        mock_columns.assert_called_once_with([1.1, 0.9], gap="large")
        mock_get_stats.assert_called_once()
        assert mock_markdown.call_count == 5

    @patch("src.auth.st.columns")
    @patch("src.auth.st.markdown")
    @patch("src.auth.st.selectbox")
    @patch("src.auth.st.button")
    @patch("src.auth.st.rerun")
    @patch("src.auth._get_catalog_stats")
    @patch("src.auth.st.session_state", new_callable=MockSessionState)
    @patch("src.auth.t", lambda k, **kwargs: k)
    def test_render_signin_page_mock_mode_submit(self, mock_session, mock_get_stats, mock_rerun, mock_button, mock_selectbox, mock_markdown, mock_columns):
        from src.auth import render_signin_page
        col_hero = MagicMock()
        col_card = MagicMock()
        mock_columns.return_value = [col_hero, col_card]
        mock_get_stats.return_value = ("100", "10")

        col_hero.__enter__ = MagicMock(return_value=col_hero)
        col_hero.__exit__ = MagicMock(return_value=None)
        col_card.__enter__ = MagicMock(return_value=col_card)
        col_card.__exit__ = MagicMock(return_value=None)

        mock_selectbox.return_value = "finance"
        mock_button.return_value = True

        render_signin_page(mock=True)

        mock_selectbox.assert_called_once()
        mock_button.assert_called_once()
        assert mock_session["authenticated"] is True
        assert mock_session["user_groups"] == ["finance_group", "all_employees", "SELECT_ALL_USERS"]
        assert mock_session["user_name"] == "auth.mock_user_name"
        assert mock_session["user_email"] == "finance.user@research-org.ca"
        mock_rerun.assert_called_once()


class TestClearAuthSession:
    def test_clears_session_keys(self, monkeypatch):
        from src.auth import _clear_auth_session
        import src.auth as auth_mod

        st_mock = MagicMock()
        monkeypatch.setattr(auth_mod, "st", st_mock)
        session = MockSessionState({
            "auth_token": "token",
            "token_expires_at": 1234,
            "authenticated": True,
            "user_groups": ["group"],
            "user_name": "Name",
            "user_email": "email@test.com",
            "user_oid": "oid123",
            "oauth_state": "state",
            "oauth_nonce": "nonce",
            "_prefs_loaded": True,
            "other_key": "keep_this"
        })
        monkeypatch.setattr("src.auth.st.session_state", session)

        mock_clear = MagicMock()
        monkeypatch.setattr("src.auth_graph.clear_groups_cache", mock_clear)

        _clear_auth_session()

        mock_clear.assert_called_once_with("oid123")
        for key in ("auth_token", "token_expires_at", "authenticated",
                    "user_groups", "user_name", "user_email", "user_oid",
                    "oauth_state", "oauth_nonce", "_prefs_loaded"):
            assert key not in session
        assert session["other_key"] == "keep_this"

    def test_no_oid_no_clear_cache(self, monkeypatch):
        from src.auth import _clear_auth_session

        session = MockSessionState({"auth_token": "token"})
        monkeypatch.setattr("src.auth.st.session_state", session)

        mock_clear = MagicMock()
        monkeypatch.setattr("src.auth_graph.clear_groups_cache", mock_clear)

        _clear_auth_session()

        mock_clear.assert_not_called()
        assert "auth_token" not in session

class TestTrySilentRefresh:
    @patch("src.auth.get_msal_app")
    def test_refresh_success(self, mock_get_msal, monkeypatch):
        from src.auth import _try_silent_refresh

        mock_msal_app = MagicMock()
        mock_get_msal.return_value = mock_msal_app
        mock_msal_app.get_accounts.return_value = ["account1"]
        mock_msal_app.acquire_token_silent.return_value = {"access_token": "new_token", "expires_in": 3600}

        session = MockSessionState({"user_email": "test@test.com"})
        monkeypatch.setattr("src.auth.st.session_state", session)
        monkeypatch.setattr("src.auth.SCOPE", ["User.Read"])

        result = _try_silent_refresh()

        assert result is True
        assert session["auth_token"] == {"access_token": "new_token", "expires_in": 3600}

        mock_msal_app.get_accounts.assert_called_once_with(username="test@test.com")
        mock_msal_app.acquire_token_silent.assert_called_once_with(["User.Read"], account="account1")

    @patch("src.auth.get_msal_app")
    def test_no_accounts(self, mock_get_msal, monkeypatch):
        from src.auth import _try_silent_refresh

        mock_msal_app = MagicMock()
        mock_get_msal.return_value = mock_msal_app
        mock_msal_app.get_accounts.return_value = []

        session = MockSessionState({"user_oid": "oid-1"})
        monkeypatch.setattr("src.auth.st.session_state", session)

        result = _try_silent_refresh()

        assert result is False
        mock_msal_app.get_accounts.assert_called_once_with()
        mock_msal_app.acquire_token_silent.assert_not_called()

    @patch("src.auth.get_msal_app")
    def test_empty_identity_never_falls_back_to_accounts_zero(self, mock_get_msal, monkeypatch):
        from src.auth import _try_silent_refresh

        mock_msal_app = MagicMock()
        mock_get_msal.return_value = mock_msal_app
        mock_msal_app.get_accounts.return_value = [{"home_account_id": "other.tid", "username": "other@test.com"}]

        session = MockSessionState({})
        monkeypatch.setattr("src.auth.st.session_state", session)

        assert _try_silent_refresh() is False
        mock_msal_app.get_accounts.assert_not_called()
        mock_msal_app.acquire_token_silent.assert_not_called()

    @patch("src.auth_graph.clear_groups_cache")
    @patch("src.auth._resolve_user_groups", return_value=["new_grp"])
    @patch("src.auth.get_msal_app")
    def test_refresh_matches_strictly_by_home_account_id_and_reresolves_groups(
        self, mock_get_msal, mock_resolve, mock_clear_cache, monkeypatch
    ):
        from src.auth import _try_silent_refresh

        wrong_acc = {"home_account_id": "wrong.tid", "local_account_id": "wrong", "username": "wrong@test.com"}
        right_acc = {"home_account_id": "oid-1.tid", "local_account_id": "oid-1", "username": "u@test.com"}
        mock_msal_app = MagicMock()
        mock_get_msal.return_value = mock_msal_app
        mock_msal_app.get_accounts.return_value = [wrong_acc, right_acc]
        mock_msal_app.acquire_token_silent.return_value = {
            "access_token": "fresh",
            "expires_in": 3600,
            "id_token_claims": {"oid": "oid-1", "groups": ["new_grp"]},
        }

        session = MockSessionState({
            "home_account_id": "oid-1.tid",
            "user_oid": "oid-1",
            "user_groups": ["old_grp"],
        })
        monkeypatch.setattr("src.auth.st.session_state", session)

        assert _try_silent_refresh() is True
        mock_msal_app.acquire_token_silent.assert_called_once()
        assert mock_msal_app.acquire_token_silent.call_args.kwargs["account"] == right_acc
        mock_clear_cache.assert_called_once_with("oid-1")
        mock_resolve.assert_called_once()
        assert session["user_groups"] == ["new_grp"]

    @patch("src.auth.get_msal_app")
    def test_refresh_unmatched_oid_returns_false(self, mock_get_msal, monkeypatch):
        from src.auth import _try_silent_refresh

        mock_msal_app = MagicMock()
        mock_get_msal.return_value = mock_msal_app
        mock_msal_app.get_accounts.return_value = [
            {"home_account_id": "other-oid.tid", "local_account_id": "other-oid"}
        ]
        session = MockSessionState({"user_oid": "my-oid"})
        monkeypatch.setattr("src.auth.st.session_state", session)

        assert _try_silent_refresh() is False
        mock_msal_app.acquire_token_silent.assert_not_called()

    @patch("src.auth.get_msal_app")
    def test_exception_caught(self, mock_get_msal, monkeypatch):
        from src.auth import _try_silent_refresh

        mock_msal_app = MagicMock()
        mock_get_msal.return_value = mock_msal_app
        mock_msal_app.get_accounts.side_effect = Exception("msal error")

        session = MockSessionState({})
        monkeypatch.setattr("src.auth.st.session_state", session)

        result = _try_silent_refresh()

        assert result is False

class TestCheckAuth:
    @patch("src.auth.time")
    @patch("src.auth.st.rerun")
    def test_existing_valid_session(self, mock_rerun, mock_time, monkeypatch):
        from src.auth import check_auth

        session = MockSessionState({"auth_token": "token", "token_expires_at": 2000})
        monkeypatch.setattr("src.auth.st.session_state", session)
        monkeypatch.setattr("src.auth.TOKEN_REFRESH_BUFFER_S", 300)

        mock_time.time.return_value = 1000

        result = check_auth()
        assert result is None
        mock_rerun.assert_not_called()

    @patch("src.auth.time")
    @patch("src.auth._try_silent_refresh")
    @patch("src.auth.st.rerun")
    def test_expired_session_silent_refresh_success(self, mock_rerun, mock_refresh, mock_time, monkeypatch):
        from src.auth import check_auth

        session = MockSessionState({"auth_token": "token", "token_expires_at": 1000})
        monkeypatch.setattr("src.auth.st.session_state", session)
        monkeypatch.setattr("src.auth.TOKEN_REFRESH_BUFFER_S", 300)

        mock_time.time.return_value = 2000
        mock_refresh.return_value = True

        result = check_auth()
        assert result is None
        mock_rerun.assert_not_called()

    @patch("src.auth.time")
    @patch("src.auth._try_silent_refresh")
    @patch("src.auth._clear_auth_session")
    @patch("src.auth.st.rerun")
    @patch("src.auth.st.query_params")
    def test_expired_session_silent_refresh_fail(self, mock_qp, mock_rerun, mock_clear, mock_refresh, mock_time, monkeypatch):
        from src.auth import check_auth

        session = MockSessionState({"auth_token": "token", "token_expires_at": 1000})
        monkeypatch.setattr("src.auth.st.session_state", session)
        monkeypatch.setattr("src.auth.TOKEN_REFRESH_BUFFER_S", 300)

        mock_time.time.return_value = 2000
        mock_refresh.return_value = False

        check_auth()

        mock_clear.assert_called_once()
        mock_qp.clear.assert_called_once()
        mock_rerun.assert_called_once()

    @patch("src.auth_graph.clear_groups_cache")
    @patch("src.auth.time")
    @patch("src.auth._resolve_user_groups")
    @patch("src.auth.get_msal_app")
    @patch("src.auth.st.rerun")
    @patch("src.auth.st.query_params")
    def test_oidc_callback_success(self, mock_qp, mock_rerun, mock_get_msal, mock_resolve_groups, mock_time, mock_clear_cache, monkeypatch):
        from src.auth import check_auth

        session = MockSessionState({
            "oauth_state": "expected_state",
            "oauth_nonce": "expected_nonce"
        })
        monkeypatch.setattr("src.auth.st.session_state", session)

        mock_qp.__contains__.return_value = True
        mock_qp.get.side_effect = lambda k, d=None: {"code": "auth_code", "state": "expected_state"}.get(k, d)

        monkeypatch.setattr("src.auth.CLIENT_ID", "test-client-id")
        monkeypatch.setattr("src.auth.TENANT_ID", "test-tenant-id")
        mock_msal_app = MagicMock()
        mock_get_msal.return_value = mock_msal_app
        claims = {
            "nonce": "expected_nonce",
            "aud": "test-client-id",
            "iss": "https://login.microsoftonline.com/test-tenant-id/v2.0",
            "oid": "user_oid",
            "name": "Test User",
            "email": "test@test.com",
        }
        mock_msal_app.acquire_token_by_authorization_code.return_value = {
            "access_token": "token123",
            "expires_in": 3600,
            "id_token_claims": claims,
        }

        mock_time.time.return_value = 1000
        mock_resolve_groups.return_value = ["group1"]

        with patch("src.personalization._sync_prefs_to_session") as sync_prefs_mock:
            check_auth()

            mock_qp.clear.assert_called_once()
            mock_msal_app.acquire_token_by_authorization_code.assert_called_once()
            mock_clear_cache.assert_called_once_with("user_oid")

            assert session["auth_token"] == {"access_token": "token123", "expires_in": 3600, "id_token_claims": claims}
            assert session["token_expires_at"] == 4600
            assert session["authenticated"] is True
            assert session["user_groups"] == ["group1"]
            assert session["user_name"] == "Test User"
            assert session["user_email"] == "test@test.com"
            assert session["user_oid"] == "user_oid"
            assert session["_prefs_loaded"] is True

            sync_prefs_mock.assert_called_once()
            mock_rerun.assert_called_once()


    @patch("src.auth.get_msal_app")
    @patch("src.auth.st.error")
    @patch("src.auth.st.query_params")
    def test_oidc_callback_state_mismatch(self, mock_qp, mock_error, mock_get_msal, monkeypatch):
        from src.auth import check_auth
        import pytest

        session = MockSessionState({
            "oauth_state": "expected_state",
            "oauth_nonce": "expected_nonce"
        })
        monkeypatch.setattr("src.auth.st.session_state", session)
        monkeypatch.setattr("src.auth.t", lambda k: k)

        def mock_stop(): raise Exception("StopIteration")
        monkeypatch.setattr("src.auth.st.stop", mock_stop)

        mock_qp.__contains__.return_value = True
        mock_qp.get.side_effect = lambda k, d=None: {"code": "auth_code", "state": "wrong_state"}.get(k, d)

        with pytest.raises(Exception, match="StopIteration"):
            check_auth()

        mock_error.assert_called_once()

    @patch("src.auth.get_msal_app")
    @patch("src.auth.st.error")
    @patch("src.auth.st.query_params")
    def test_oidc_callback_failed_token(self, mock_qp, mock_error, mock_get_msal, monkeypatch):
        from src.auth import check_auth
        import pytest

        session = MockSessionState({
            "oauth_state": "expected_state",
            "oauth_nonce": "expected_nonce"
        })
        monkeypatch.setattr("src.auth.st.session_state", session)
        monkeypatch.setattr("src.auth.t", lambda k: k)

        def mock_stop(): raise Exception("StopIteration")
        monkeypatch.setattr("src.auth.st.stop", mock_stop)

        mock_qp.__contains__.return_value = True
        mock_qp.get.side_effect = lambda k, d=None: {"code": "auth_code", "state": "expected_state"}.get(k, d)

        mock_msal_app = MagicMock()
        mock_get_msal.return_value = mock_msal_app
        mock_msal_app.acquire_token_by_authorization_code.return_value = {"error": "invalid_grant"}

        with pytest.raises(Exception, match="StopIteration"):
            check_auth()

        mock_error.assert_called_once()

    @patch("src.auth.get_msal_app")
    @patch("src.auth.st.error")
    @patch("src.auth.st.query_params")
    def test_oidc_callback_nonce_mismatch(self, mock_qp, mock_error, mock_get_msal, monkeypatch):
        from src.auth import check_auth
        import pytest

        session = MockSessionState({
            "oauth_state": "expected_state",
            "oauth_nonce": "expected_nonce"
        })
        monkeypatch.setattr("src.auth.st.session_state", session)
        monkeypatch.setattr("src.auth.t", lambda k: k)

        def mock_stop(): raise Exception("StopIteration")
        monkeypatch.setattr("src.auth.st.stop", mock_stop)

        mock_qp.__contains__.return_value = True
        mock_qp.get.side_effect = lambda k, d=None: {"code": "auth_code", "state": "expected_state"}.get(k, d)

        mock_msal_app = MagicMock()
        mock_get_msal.return_value = mock_msal_app
        mock_msal_app.acquire_token_by_authorization_code.return_value = {
            "access_token": "token",
            "id_token_claims": {
                "nonce": "wrong_nonce"
            }
        }

        with pytest.raises(Exception, match="StopIteration"):
            check_auth()

        mock_error.assert_called_once()

class TestParseGroups:
    def test_empty_string(self):
        """_parse_groups returns empty frozenset for empty string."""
        from src.auth import _parse_groups
        assert _parse_groups("") == frozenset()

    def test_none_value(self):
        """_parse_groups returns empty frozenset for None."""
        from src.auth import _parse_groups
        assert _parse_groups(None) == frozenset()

    def test_single_group(self):
        """_parse_groups parses a single group correctly."""
        from src.auth import _parse_groups
        assert _parse_groups("admin_group") == frozenset({"admin_group"})

    def test_multiple_groups(self):
        """_parse_groups parses multiple comma-separated groups."""
        from src.auth import _parse_groups
        assert _parse_groups("admin,user,editor") == frozenset({"admin", "user", "editor"})

    def test_whitespace_handling(self):
        """_parse_groups strips leading and trailing whitespace."""
        from src.auth import _parse_groups
        assert _parse_groups(" admin , user  ,  editor ") == frozenset({"admin", "user", "editor"})

    def test_empty_items(self):
        """_parse_groups ignores empty items between commas."""
        from src.auth import _parse_groups
        assert _parse_groups("admin,,user, ,editor,") == frozenset({"admin", "user", "editor"})


class TestDemoPersonasAlignment:
    def test_demo_personas_have_expected_keys_and_admin_group(self):
        from src.demo.personas import DEMO_PERSONAS

        assert set(DEMO_PERSONAS) == {"finance", "research", "hr", "it", "admin"}
        for key, persona in DEMO_PERSONAS.items():
            assert persona["name"]
            assert persona["email"].endswith("@research-org.ca")
            assert "SELECT_ALL_USERS" in persona["groups"]
            assert "all_employees" in persona["groups"]
            if key != "admin":
                assert f"{key}_group" in persona["groups"]
        assert "mock_admin_group" in DEMO_PERSONAS["admin"]["groups"]


class TestSessionMsalIsolationAndDeepLinks:
    def test_get_msal_app_uses_per_session_token_cache(self, monkeypatch):
        from src.auth import get_msal_app, get_session_manager, _persist_session_token_cache
        import platform_core.auth as pc_auth

        fake_caches = []

        class _FakeCache:
            def __init__(self):
                self.data = ""
                self.has_state_changed = True
                fake_caches.append(self)

            def deserialize(self, raw):
                self.data = raw

            def serialize(self):
                return self.data or '{"AccessToken": {"user": "1"}}'

        monkeypatch.setattr(pc_auth.msal, "SerializableTokenCache", _FakeCache)
        monkeypatch.setattr("src.auth.msal.SerializableTokenCache", _FakeCache)
        monkeypatch.setattr("src.auth.msal.ConfidentialClientApplication", lambda *a, **kw: MagicMock(token_cache=kw["token_cache"]))

        mgr = get_session_manager()
        c1 = _FakeCache()
        c1.data = '{"user": "A"}'
        sid1 = mgr.create_session(user_info={"oid": "oid-a"}, token_cache=c1)

        s1 = MockSessionState({"_dd_msal_session_id": sid1, "user_oid": "oid-a"})
        monkeypatch.setattr("src.auth.st.session_state", s1)
        app1 = get_msal_app()
        assert app1.token_cache.data == '{"user": "A"}'

        s2 = MockSessionState({"user_oid": "oid-b"})
        monkeypatch.setattr("src.auth.st.session_state", s2)
        app2 = get_msal_app()
        assert app2.token_cache.data == ""
        _persist_session_token_cache(app2)
        assert "_msal_token_cache" not in s2
        sid2 = s2["_dd_msal_session_id"]
        assert sid2 != sid1
        assert mgr._get_session_record(sid2)["msal_cache"] == '{"AccessToken": {"user": "1"}}'
        assert mgr._get_session_record(sid1)["msal_cache"] == '{"user": "A"}'
        app2_reloaded = get_msal_app()
        assert app2_reloaded.token_cache.data == '{"AccessToken": {"user": "1"}}'

    def test_capture_deep_link_params_sanitizes_malicious_inputs(self, monkeypatch):
        from platform_core.auth import sanitize_return_to
        from src.auth import _capture_deep_link_params

        session = MockSessionState({})
        monkeypatch.setattr("src.auth.st.session_state", session)
        _capture_deep_link_params({"tab": "catalog", "table": "cat.sch.tbl\r\nEvil: 1"})
        assert session["_post_login_query_params"] == {"tab": "catalog"}
        assert session["_post_login_return_to"] == "/?tab=catalog"
        assert sanitize_return_to("//evil.com") == "/"
        assert sanitize_return_to("https://evil.com") == "/"

    def test_sign_out_clears_msal_cache_and_identity(self, monkeypatch):
        from src.auth import sign_out

        session = MockSessionState({
            "_msal_token_cache": '{"AccessToken": {}}',
            "home_account_id": "oid.tid",
            "user_oid": "oid",
            "authenticated": True,
        })
        qp = MagicMock()
        monkeypatch.setattr("src.auth.st.session_state", session)
        monkeypatch.setattr("src.auth.st.query_params", qp)
        with patch("src.auth_graph.clear_groups_cache"):
            sign_out()

        assert "_msal_token_cache" not in session
        assert "home_account_id" not in session
        assert "authenticated" not in session
        qp.clear.assert_called_once()

    @patch("src.auth.render_footer")
    @patch("src.auth.render_signin_page")
    @patch("src.auth.get_msal_app")
    def test_deep_link_captured_before_redirect_and_restored_on_callback(
        self, mock_get_msal, mock_signin, mock_footer, monkeypatch
    ):
        from src.auth import check_auth

        session = MockSessionState({})
        monkeypatch.setattr("src.auth.st.session_state", session)

        # Step 4: unauthenticated visit with ?tab=catalog&table=cat.sch.tbl
        qp = {"tab": "catalog", "table": "cat.sch.tbl"}
        monkeypatch.setattr("src.auth.st.query_params", qp)
        mock_msal_app = MagicMock()
        mock_msal_app.get_authorization_request_url.return_value = "https://login.example.com"
        mock_get_msal.return_value = mock_msal_app

        def _stop():
            raise RuntimeError("stopped")

        monkeypatch.setattr("src.auth.st.stop", _stop)
        with pytest.raises(RuntimeError, match="stopped"):
            check_auth()

        assert session["_post_login_query_params"] == {"tab": "catalog", "table": "cat.sch.tbl"}

        # Step 3: OIDC callback returns with ?code=...&state=...
        qp_callback = {"code": "abc", "state": session["oauth_state"]}
        monkeypatch.setattr("src.auth.st.query_params", qp_callback)

        def _rerun():
            raise RuntimeError("rerun")

        monkeypatch.setattr("src.auth.st.rerun", _rerun)
        monkeypatch.setattr("src.auth.CLIENT_ID", "test-client-id")
        monkeypatch.setattr("src.auth.TENANT_ID", "test-tenant-id")
        mock_msal_app.acquire_token_by_authorization_code.return_value = {
            "access_token": "tok",
            "expires_in": 3600,
            "id_token_claims": {
                "nonce": session["oauth_nonce"],
                "aud": "test-client-id",
                "iss": "https://login.microsoftonline.com/test-tenant-id/v2.0",
                "oid": "u-oid",
                "tid": "u-tid",
                "groups": ["g1"],
            },
        }
        with patch("src.auth_graph.clear_groups_cache"), \
             patch("src.personalization._sync_prefs_to_session"):
            with pytest.raises(RuntimeError, match="rerun"):
                check_auth()

        assert qp_callback == {"tab": "catalog", "table": "cat.sch.tbl"}
        assert "_post_login_query_params" not in session
        assert session["home_account_id"] == "u-oid.u-tid"

    def test_validate_id_token_claims_rejects_bad_audience_and_issuer(self, monkeypatch):
        from src.auth import _validate_id_token_claims

        monkeypatch.setattr("src.auth.CLIENT_ID", "expected-client")
        monkeypatch.setattr("src.auth.TENANT_ID", "expected-tenant")

        assert _validate_id_token_claims(
            {"nonce": "n", "aud": "wrong-client", "iss": "https://login.microsoftonline.com/expected-tenant/v2.0"},
            "n",
        ) is False
        assert _validate_id_token_claims(
            {"nonce": "n", "aud": "expected-client", "iss": "https://login.microsoftonline.com/other-tenant/v2.0"},
            "n",
        ) is False
        assert _validate_id_token_claims(
            {"nonce": "n", "iss": "https://login.microsoftonline.com/expected-tenant/v2.0"},
            "n",
        ) is False
        assert _validate_id_token_claims(
            {"nonce": "n", "aud": "expected-client"},
            "n",
        ) is False
        assert _validate_id_token_claims(
            {"nonce": "n", "aud": "expected-client", "iss": "https://login.microsoftonline.com/expected-tenant/v2.0"},
            "n",
        ) is True

    def test_render_signin_page_escapes_auth_url_quotes(self, monkeypatch):
        from src.auth import render_signin_page

        rendered: list[str] = []
        monkeypatch.setattr("src.auth._get_catalog_stats", lambda: ("10", "2"))
        monkeypatch.setattr("src.auth.st.markdown", lambda body, **_kw: rendered.append(body))

        render_signin_page(auth_url='https://login.example.com/?x="><script>', mock=False)
        anchor = next(b for b in rendered if "sign-in" in b or "login.example.com" in b)
        assert '&quot;&gt;&lt;script&gt;' in anchor
        assert '"><script>' not in anchor
