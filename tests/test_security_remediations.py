"""Regression tests for December 2026 security audit remediations."""
from __future__ import annotations

import asyncio
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pandas as pd
import pytest
import yaml
from fastapi import HTTPException
from fastapi.security import HTTPAuthorizationCredentials
from fastapi.testclient import TestClient

REPO_ROOT = Path(__file__).resolve().parents[1]


def test_app_unauth_header_escapes_html_and_theme():
    text = (REPO_ROOT / "app.py").read_text(encoding="utf-8")
    assert "import html as _html" in text
    assert "_html.escape(str(_unauth_theme), quote=True)" in text
    assert "_html.escape(str(_unauth_title))" in text


def test_sync_metadata_parameterized_dq_and_identifier_validation():
    import sys

    mocks = {
        "databricks": MagicMock(),
        "databricks.sdk": MagicMock(),
        "databricks.sql": MagicMock(),
    }
    with patch.dict("sys.modules", mocks):
        sys.modules.pop("scripts.sync_metadata", None)
        from scripts.sync_metadata import _quote_ident, enrich_dq_from_monitoring

    cursor = MagicMock()
    cursor.fetchall_as_pandas.return_value = pd.DataFrame(
        [{"table_name": "cat.sch.tbl", "dq_score": 90, "last_run_status": "PASS", "freshness": "2026-12-01"}]
    )
    out = enrich_dq_from_monitoring(cursor, ["cat.sch.tbl", "cat.sch.other'; DROP TABLE x;--"], [])
    assert len(out) == 1
    sql_arg, params = cursor.execute.call_args[0]
    assert "IN (?, ?)" in sql_arg
    assert "DROP TABLE" not in sql_arg
    assert params == ["cat.sch.tbl", "cat.sch.other'; DROP TABLE x;--"]

    assert _quote_ident("governance.dictionary.business_names", allow_dotted=True) == (
        "`governance`.`dictionary`.`business_names`"
    )
    with pytest.raises(ValueError):
        _quote_ident("bad_table; DROP TABLE x", allow_dotted=True)
    with pytest.raises(ValueError):
        _quote_ident("a.b", allow_dotted=False)


def test_validate_token_rejects_id_token_and_handles_hasgroups_and_503(monkeypatch):
    from platform_core.auth import IdentityProviderUnavailable
    from src.api import auth as api_auth
    from src.api.deps import get_current_user

    monkeypatch.setenv("ENABLE_MOCK_AUTH", "false")
    monkeypatch.setenv("ENVIRONMENT", "development")
    monkeypatch.setenv("PLATFORM_AUTH_ENABLED", "false")
    monkeypatch.setattr(api_auth, "TENANT_ID", "tenant-1")

    fake_validator = MagicMock()
    fake_validator.decode_access_token = AsyncMock(
        return_value={"oid": "u1", "tid": "tenant-1", "nonce": "oidc-nonce-1"}
    )
    monkeypatch.setattr(api_auth, "_get_validator", lambda *_a, **_kw: fake_validator)

    with pytest.raises(ValueError, match="OIDC ID tokens"):
        asyncio.run(api_auth.validate_token("tok.id.1"))

    # hasgroups overage claim triggers _fetch_groups_graph even without _claim_names
    fake_validator.decode_access_token = AsyncMock(
        return_value={"oid": "u1", "tid": "tenant-1", "hasgroups": True}
    )
    monkeypatch.setattr(api_auth, "_fetch_groups_graph", AsyncMock(return_value=["grp-a"]))
    user = asyncio.run(api_auth.validate_token("tok.access.1"))
    assert user.groups == ["grp-a"]

    # IdentityProviderUnavailable maps cleanly to HTTP 503
    fake_validator.decode_access_token = AsyncMock(
        side_effect=IdentityProviderUnavailable("jwks down")
    )
    with pytest.raises(HTTPException) as exc_info:
        asyncio.run(
            get_current_user(HTTPAuthorizationCredentials(scheme="Bearer", credentials="tok.access.1"))
        )
    assert exc_info.value.status_code == 503


def test_fetch_groups_graph_cache_key_includes_epoch(monkeypatch):
    from src.api import auth as api_auth

    seen_keys: list[str] = []

    async def fake_get(k: str):
        seen_keys.append(k)
        return None

    async def fake_epoch() -> str:
        return "7:1"

    monkeypatch.setattr(api_auth, "get_cache_epoch", fake_epoch)
    monkeypatch.setattr(api_auth, "rcache_get", fake_get)
    monkeypatch.setattr(api_auth, "TENANT_ID", "")
    monkeypatch.delenv("CLIENT_ID", raising=False)
    monkeypatch.delenv("CLIENT_SECRET", raising=False)

    assert asyncio.run(api_auth._fetch_groups_graph("tok", "oid-1")) == []
    assert seen_keys == [api_auth.cache_key("api_groups", "7:1", "oid-1")]


def test_flush_groups_cache_calls_sync_redis_and_deletes_epoch_key(monkeypatch):
    from src.api.main import app
    from src.api.routers import admin as admin_router
    from src.api.deps import get_current_user
    from src.api.auth import AuthenticatedUser

    sync_redis = MagicMock()
    sync_redis.incr = MagicMock(return_value=1)
    flushed_calls: list[tuple] = []

    app.dependency_overrides[get_current_user] = lambda: AuthenticatedUser(
        oid="admin-1", email="admin@example.com", name="Admin", roles=["service_operator"]
    )
    deleted_keys: list[str] = []

    async def fake_delete(k: str):
        deleted_keys.append(k)

    async def fake_epoch() -> str:
        return "3:0"

    monkeypatch.setattr(admin_router, "get_environment", lambda: "development")
    monkeypatch.setattr(admin_router, "get_tenant_id", lambda: "tenant-1")
    monkeypatch.setattr(admin_router, "get_redis_client", lambda *_a, **_kw: sync_redis)
    monkeypatch.setattr(
        admin_router,
        "flush_entra_groups_cache",
        lambda client, tid, oid=None: flushed_calls.append((client, tid, oid)),
    )
    monkeypatch.setattr(admin_router.redis_cache, "bump_cache_epoch", lambda: 2)
    monkeypatch.setattr(admin_router.redis_cache, "get_cache_epoch", fake_epoch)
    monkeypatch.setattr(admin_router.redis_cache, "delete", fake_delete)

    try:
        client = TestClient(app)
        resp = client.post(
            "/api/v1/admin/groups-cache/flush",
            params={"user_oid": "target-1"},
            headers={"X-Target-Environment": "development"},
        )
        assert resp.status_code == 200
        assert flushed_calls == [(sync_redis, "tenant-1", "target-1")]
        assert len(deleted_keys) == 2
    finally:
        app.dependency_overrides.clear()


def test_table_api_token_never_leaks_graph_auth_token_outside_mock(monkeypatch):
    from src.services import table_api_client as dd_client

    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.setenv("ENABLE_MOCK_AUTH", "false")
    monkeypatch.delenv("PLATFORM_AUTH_TABLE_API_SCOPE", raising=False)
    monkeypatch.delenv("PLATFORM_AUTH_TABLE_SCOPE", raising=False)
    monkeypatch.setattr("src.platform_auth.browser_auth", lambda: None)
    monkeypatch.setattr(
        dd_client.st,
        "session_state",
        {"auth_token": {"access_token": "graph-token"}, "access_token": "generic-token"},
    )
    assert dd_client.get_caller_table_api_token() is None

    monkeypatch.setattr(dd_client.st, "session_state", {"table_api_token": "api://table-tok"})
    assert dd_client.get_caller_table_api_token() == "api://table-tok"


def test_browser_auth_logout_enforces_csrf_with_real_browser_auth(monkeypatch):
    from platform_core.auth import RedisMSALSessionManager
    from platform_core.browser_auth import BrowserAuth
    from platform_core.redis_client import get_redis_client
    from src.api.main import app
    from src.api.routers import browser_auth as router_mod

    redis_client = get_redis_client(None, allow_in_memory_fallback=True)
    mgr = RedisMSALSessionManager(
        redis_client=redis_client,
        client_id="cid",
        client_secret="csec",
        tenant_id="tid",
        key_prefix="test:dd",
    )
    sid = mgr.create_session(user_info={"oid": "u-1"}, token_cache=None)
    csrf = mgr.generate_csrf_token(sid)
    ba = BrowserAuth(
        mgr,
        app_name="data-dictionary",
        redirect_uri="http://localhost:8501/api/v1/auth/callback",
        scopes=("User.Read",),
        csrf_cookie="dd_csrf_token",
    )
    monkeypatch.setattr(router_mod, "browser_auth", lambda: ba)

    client = TestClient(app)
    client.cookies.set(ba.session_cookie, sid)
    denied = client.post("/api/v1/auth/logout")
    assert denied.status_code == 403
    assert mgr.get_session(sid) is not None

    ok = client.post("/api/v1/auth/logout", headers={"X-CSRF-Token": csrf})
    assert ok.status_code == 200
    assert ok.json() == {"status": "signed_out"}
    assert mgr.get_session(sid) is None


def test_csv_export_neutralizes_formulas_and_hardened_helpers():
    from src.db.queries import export_schema_to_csv

    df = pd.DataFrame(
        [{"column_name": "=cmd|' /C calc'!A0", "data_type": "+STRING", "comment": "@SUM(A1:A2)"}]
    )
    csv_text = export_schema_to_csv(df, {"=cmd|' /C calc'!A0": {"business_name": "-evil", "definition": "\tevil"}})
    assert "'=cmd|' /C calc'!A0" in csv_text
    assert "'+STRING" in csv_text
    assert "'@SUM(A1:A2)" in csv_text
    assert "'-evil" in csv_text
    assert "'\tevil" in csv_text

    assert 'rel="noopener noreferrer"' in (REPO_ROOT / "src" / "pages" / "search_detail.py").read_text(encoding="utf-8")
    assert "timeout=15" in (REPO_ROOT / "src" / "comments.py").read_text(encoding="utf-8")
    assert "INSTALL vss" not in (REPO_ROOT / "src" / "semantic.py").read_text(encoding="utf-8")


def test_infra_helm_docker_and_workflows_hardened():
    compose = yaml.safe_load((REPO_ROOT / "docker-compose.yml").read_text(encoding="utf-8"))
    for svc in ("dd-redis", "dd-app", "dd-api", "dd-sync-worker"):
        ports = compose["services"][svc]["ports"]
        assert all(str(p).startswith("127.0.0.1:") for p in ports), f"{svc} must bind loopback: {ports}"

    values = yaml.safe_load((REPO_ROOT / "charts" / "data-dictionary" / "values.yaml").read_text(encoding="utf-8"))
    assert values["ingress"]["privateCidrs"] == ["10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"]

    np_text = (REPO_ROOT / "charts" / "data-dictionary" / "templates" / "networkpolicy.yaml").read_text(encoding="utf-8")
    assert '"component" "sync-job" "denyIngress" true' in np_text

    worker_text = (REPO_ROOT / "charts" / "data-dictionary" / "templates" / "sync-worker.yaml").read_text(encoding="utf-8")
    cron_text = (REPO_ROOT / "charts" / "data-dictionary" / "templates" / "cronjob.yaml").read_text(encoding="utf-8")
    assert 'ne $k "CLIENT_SECRET"' in worker_text
    assert 'ne $k "CLIENT_SECRET"' in cron_text
    assert "activeDeadlineSeconds: 3600" in cron_text
    assert "sizeLimit: 256Mi" in cron_text

    dockerfile_text = (REPO_ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert "/usr/sbin/nologin" in dockerfile_text
    assert "USER 10001:10001" in dockerfile_text
    assert "COPY --chown=appuser" not in dockerfile_text

    joint_text = (REPO_ROOT / ".github" / "workflows" / "joint-deployment.yml").read_text(encoding="utf-8")
    assert "^Teakayah/(table-data-api|admin-console)$" in joint_text

    cd_text = (REPO_ROOT / ".github" / "workflows" / "cd.yml").read_text(encoding="utf-8")
    assert "security-events: write" not in cd_text

    ado_text = (REPO_ROOT / "azure-pipelines.yml").read_text(encoding="utf-8")
    assert "bandit -r src -ll" in ado_text
    assert "pip-audit" in ado_text
    assert "trivy image" in ado_text
    assert "helm dependency build charts/data-dictionary || true" not in ado_text
    assert "image.digest=$(RESOLVED_DIGEST)" in ado_text
