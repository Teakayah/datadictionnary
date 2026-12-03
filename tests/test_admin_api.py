"""Tests for the Scoped Admin & Status API (src/api/routers/admin.py)."""
from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from src.api.main import app
from src.api.routers import admin as admin_router


@pytest.fixture(autouse=True)
def _reset_admin_state(monkeypatch):
    monkeypatch.setenv("ENVIRONMENT", "development")
    monkeypatch.setenv("ENABLE_MOCK_AUTH", "true")
    admin_router.reset_admin_state()
    yield
    admin_router.reset_admin_state()


@pytest.fixture()
def client():
    with patch("src.api.main._validate_auth_config"):
        with TestClient(app, raise_server_exceptions=False) as c:
            yield c


def test_admin_status_requires_auth(client):
    resp = client.get("/api/v1/admin/status")
    assert resp.status_code == 401


@pytest.mark.parametrize(
    "token",
    [
        "mock-ops-viewer",
        "mock-service-operator",
        "mock-brand-admin",
        "mock-access-approver",
        "mock-admin",
    ],
)
def test_admin_status_allows_scoped_admin_roles(client, token):
    resp = client.get(
        "/api/v1/admin/status",
        headers={"Authorization": f"Bearer {token}", "X-Correlation-ID": "corr-123"},
    )
    assert resp.status_code == 200
    assert resp.headers["x-correlation-id"] == "corr-123"
    body = resp.json()
    assert body["service"] == "data-dictionary"
    assert body["environment"] == "development"
    assert body["status"] in ("healthy", "degraded", "unavailable")
    assert body["diagnostics_url"] == "/health/ready"


def test_admin_status_denies_standard_user(client):
    resp = client.get(
        "/api/v1/admin/status",
        headers={"Authorization": "Bearer mock-finance"},
    )
    assert resp.status_code == 403


def test_admin_status_rejects_mismatched_target_environment(client):
    resp = client.get(
        "/api/v1/admin/status",
        headers={
            "Authorization": "Bearer mock-ops-viewer",
            "X-Target-Environment": "production",
        },
    )
    assert resp.status_code == 409


@pytest.mark.parametrize(
    "token,expected_status",
    [
        ("mock-ops-viewer", 403),
        ("mock-brand-admin", 403),
        ("mock-access-approver", 403),
        ("mock-finance", 403),
        ("mock-service-operator", 202),
        ("mock-admin", 202),
    ],
)
def test_sync_trigger_role_enforcement(client, token, expected_status):
    resp = client.post(
        "/api/v1/admin/sync/trigger",
        headers={
            "Authorization": f"Bearer {token}",
            "X-Target-Environment": "development",
        },
        json={"scope": "full"},
    )
    assert resp.status_code == expected_status


def test_mutating_admin_action_requires_target_environment_and_rejects_mismatch(client):
    missing_env = client.post(
        "/api/v1/admin/sync/trigger",
        headers={"Authorization": "Bearer mock-service-operator"},
    )
    assert missing_env.status_code == 409

    wrong_env = client.post(
        "/api/v1/admin/sync/trigger",
        headers={
            "Authorization": "Bearer mock-service-operator",
            "X-Target-Environment": "staging",
        },
    )
    assert wrong_env.status_code == 409


def test_idempotency_key_returns_cached_result_without_reexecuting(client):
    with patch("src.api.routers.admin.clear_groups_cache", return_value=3) as mock_clear, \
         patch("src.api.routers.admin.redis_cache.bump_cache_epoch", return_value=7) as mock_bump, \
         patch("src.api.routers.admin.redis_cache.get", AsyncMock(return_value=None)), \
         patch("src.api.routers.admin.redis_cache.set", AsyncMock()):
        headers = {
            "Authorization": "Bearer mock-service-operator",
            "X-Target-Environment": "development",
            "X-Correlation-ID": "cid-idem-1",
            "Idempotency-Key": "idem-key-1",
        }
        r1 = client.post("/api/v1/admin/groups-cache/flush", headers=headers)
        r2 = client.post("/api/v1/admin/groups-cache/flush", headers=headers)

    assert r1.status_code == 200
    assert r2.status_code == 200
    assert r1.json() == r2.json()
    mock_clear.assert_called_once_with(None)
    mock_bump.assert_called_once()


def test_audit_endpoint_filters_by_correlation_actor_action_and_never_leaks_secrets(client):
    r_trig = client.post(
        "/api/v1/admin/sync/trigger",
        headers={
            "Authorization": "Bearer mock-service-operator",
            "X-Target-Environment": "development",
            "X-Correlation-ID": "trace-abc",
        },
    )
    assert r_trig.status_code == 202

    r_flush = client.post(
        "/api/v1/admin/groups-cache/flush",
        headers={
            "Authorization": "Bearer mock-admin",
            "X-Target-Environment": "development",
            "X-Correlation-ID": "trace-xyz",
        },
    )
    assert r_flush.status_code == 200

    audit_resp = client.get(
        "/api/v1/admin/audit?correlation_id=trace-abc",
        headers={"Authorization": "Bearer mock-ops-viewer"},
    )
    assert audit_resp.status_code == 200
    rows = audit_resp.json()
    assert len(rows) == 1
    assert rows[0]["correlation_id"] == "trace-abc"
    assert rows[0]["action"] == "sync.trigger"
    assert rows[0]["actor_email"] == "service-operator@research-org.ca"
    assert "token" not in str(rows[0]).lower()


def test_retry_sync_job_404_when_missing_and_200_when_present(client):
    mock_writer = MagicMock()
    mock_cur = MagicMock()
    mock_writer.cursor.return_value.__enter__.return_value = mock_cur

    with patch("src.api.routers.admin._get_user_data_writer", return_value=mock_writer):
        mock_cur.fetchall.return_value = []
        r_missing = client.post(
            "/api/v1/admin/sync/retry/missing-job",
            headers={
                "Authorization": "Bearer mock-service-operator",
                "X-Target-Environment": "development",
            },
        )
        assert r_missing.status_code == 404

        mock_cur.fetchall.return_value = [("job-42",)]
        r_ok = client.post(
            "/api/v1/admin/sync/retry/job-42",
            headers={
                "Authorization": "Bearer mock-service-operator",
                "X-Target-Environment": "development",
            },
        )
        assert r_ok.status_code == 200
        assert r_ok.json()["status"] == "retried"
        assert r_ok.json()["job_id"] == "job-42"


def test_admin_audit_reloads_stale_ro_snapshot_on_snapshot_out_of_date(client, tmp_path, monkeypatch):
    from platform_core.admin import AUDIT_TABLE_NAME, AdminAuditStore, AuditEvent
    from platform_core.db import build_snapshot_db
    from platform_core.redis_client import InMemoryRedisClient
    from platform_core.sync_worker import InMemoryWarehouseSink, PlatformSyncWorker
    from src.db.write_behind import (
        DURABLE_TABLES,
        DictionaryWriteBehindRuntime,
        reset_write_behind_runtime,
        set_write_behind_runtime,
    )

    monkeypatch.setenv("WRITE_BEHIND_ENABLED", "true")
    snap_path = tmp_path / "dict_audit.duckdb"
    tables = (*DURABLE_TABLES, AUDIT_TABLE_NAME)
    build_snapshot_db(snap_path, {t: [] for t in tables}, "2026-12-01T10:00:00+00:00", generation=0)

    redis_client = InMemoryRedisClient()
    rt_writer = DictionaryWriteBehindRuntime(redis_client=redis_client, snapshot_path=snap_path)
    rt_stale = DictionaryWriteBehindRuntime(redis_client=redis_client, snapshot_path=snap_path)
    AdminAuditStore(rt_writer.outbox, db_manager=rt_writer.snapshot).record_event(
        AuditEvent(
            event_id="dd-stale-1",
            correlation_id="cid-dd-stale",
            service="data-dictionary",
            environment="development",
            actor_email="admin@research-org.ca",
            actor_role="admin",
            action="groups_cache.flush",
            resource="all",
            outcome="success",
        )
    )
    worker = PlatformSyncWorker(
        redis_client=redis_client, sink=InMemoryWarehouseSink(),
        outbox=rt_writer.outbox, stream_name=rt_writer.outbox.stream_name,
    )
    assert worker.drain_once().acked == 1
    assert worker.rebuild_ro_snapshot(snap_path, tables, duckdb_manager=rt_writer.snapshot).generation >= 1

    set_write_behind_runtime(rt_stale)
    try:
        resp = client.get("/api/v1/admin/audit", headers={"Authorization": "Bearer mock-ops-viewer"})
        assert resp.status_code == 200
        assert any(row["event_id"] == "dd-stale-1" for row in resp.json())
    finally:
        rt_writer.snapshot.close()
        rt_stale.snapshot.close()
        reset_write_behind_runtime()
