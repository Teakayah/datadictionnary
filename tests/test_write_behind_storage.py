"""Tests for Redis Write-Behind Overlay + RO DuckDB Snapshots + PlatformSyncWorker."""

from __future__ import annotations

import ast
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import pandas as pd
import pytest
from platform_core.db import build_snapshot_db
from platform_core.outbox import utc_now_iso
from platform_core.redis_client import InMemoryRedisClient
from platform_core.sync_worker import InMemoryWarehouseSink

import src.analytics as analytics_mod
import src.api.queries as api_queries
import src.audit as audit_mod
import src.cms as cms_mod
import src.comments as comments_mod
import src.config as config_mod
import src.db.queries as db_queries
import src.notifications as notifications_mod
import src.personalization as pers_mod
import src.sync.worker as sync_worker_ui
from src.db.write_behind import (
    DURABLE_TABLES,
    DictionaryWriteBehindRuntime,
    reset_write_behind_runtime,
    set_write_behind_runtime,
)
from src.sync.write_behind_worker import (
    DictionaryWarehouseSink,
    build_dictionary_sync_worker,
    run_write_behind_cycle,
)

REPO_ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def wb_env(tmp_path, monkeypatch):
    """Configure two replica runtimes sharing one InMemoryRedisClient and a temp snapshot."""
    monkeypatch.setenv("DEMO_DATA", "false")
    monkeypatch.setenv("WRITE_BEHIND_ENABLED", "true")
    monkeypatch.setenv("EDITOR_GROUPS", "editors")
    monkeypatch.setenv("ADMIN_GROUPS", "admins")

    redis_client = InMemoryRedisClient()
    snap_path_1 = tmp_path / "ro_snapshot_1.duckdb"
    snap_path_2 = tmp_path / "ro_snapshot_2.duckdb"
    seed_tables = {
        "cms_posts": [
            {
                "post_id": "seed-post-1",
                "post_type": "announcement",
                "title": "Seed Post",
                "body": "From snapshot",
                "table_ref": None,
                "author_email": "admin@example.com",
                "created_at": "2026-01-01T00:00:00+00:00",
                "expires_at": None,
            }
        ],
        "notifications": [
            {
                "notification_id": "notif-1",
                "user_oid": "u-1",
                "table_full_name": "cat.sch.tbl",
                "change_type": "TABLE_DESC",
                "changed_by": "editor@example.com",
                "summary": "Description updated",
                "created_at": "2026-01-01T00:00:00+00:00",
                "read_at": None,
            }
        ],
    }
    ts = utc_now_iso()
    build_snapshot_db(snap_path_1, seed_tables, ts, generation=0)
    build_snapshot_db(snap_path_2, seed_tables, ts, generation=0)

    replica1 = DictionaryWriteBehindRuntime(
        redis_client=redis_client,
        snapshot_path=snap_path_1,
    )
    replica2 = DictionaryWriteBehindRuntime(
        redis_client=redis_client,
        snapshot_path=snap_path_2,
    )
    set_write_behind_runtime(replica1)
    yield {
        "redis": redis_client,
        "snap_path": snap_path_1,
        "snap_path_2": snap_path_2,
        "replica1": replica1,
        "replica2": replica2,
    }
    reset_write_behind_runtime()


def test_all_durable_tables_registered():
    expected = {
        "table_metadata_overrides",
        "business_name_overrides",
        "table_business_name_overrides",
        "comments",
        "audit_log",
        "admin_audit_events",
        "user_preferences",
        "pipeline_definitions",
        "pipeline_runs",
        "cms_posts",
        "site_settings",
        "notifications",
        "search_analytics",
    }
    assert set(DURABLE_TABLES) == expected


def test_postgres_adapter_deleted_and_no_stale_imports():
    assert not (REPO_ROOT / "src/db/postgres_adapter.py").exists()
    assert not (REPO_ROOT / "tests/test_postgres_adapter.py").exists()

    for py_path in (REPO_ROOT / "src").rglob("*.py"):
        tree = ast.parse(py_path.read_text(encoding="utf-8"), filename=str(py_path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert "postgres_adapter" not in alias.name
                    assert alias.name != "dotenv"
            elif isinstance(node, ast.ImportFrom) and node.module:
                assert "postgres_adapter" not in node.module
                assert node.module != "dotenv"


def test_config_user_data_backend(monkeypatch):
    monkeypatch.delenv("USER_DATA_BACKEND", raising=False)
    monkeypatch.delenv("WRITE_BEHIND_ENABLED", raising=False)
    monkeypatch.delenv("DUCKDB_READ_ONLY", raising=False)
    assert config_mod.get_user_data_backend() == "duckdb"

    monkeypatch.setenv("USER_DATA_BACKEND", "redis")
    assert config_mod.get_user_data_backend() == "redis"

    monkeypatch.setenv("USER_DATA_BACKEND", "postgres")
    with pytest.raises(ValueError, match="Unsupported USER_DATA_BACKEND"):
        config_mod.get_user_data_backend()


def test_cross_replica_audit_overrides_and_comments(wb_env, monkeypatch):
    import streamlit as st

    monkeypatch.setattr(
        st,
        "session_state",
        {
            "user_name": "Alice Admin",
            "user_email": "alice@example.com",
            "user_oid": "oid-alice",
            "user_groups": ["admins", "editors"],
        },
        raising=False,
    )

    with patch("src.audit.get_authorized_table_names", return_value={"cat.sch.orders"}), \
         patch("src.comments.get_authorized_table_names", return_value={"cat.sch.orders"}):
        audit_mod.save_table_metadata(
            "cat.sch.orders",
            description="Orders description v2",
            steward_email="steward@example.com",
        )
        audit_mod.save_business_name("cat.sch.orders", "order_id", "Order ID", "Primary key")
        audit_mod.save_table_business_name(
            "cat.sch.orders", "Orders", "Commandes", "All orders", "Toutes les commandes"
        )
        comments_mod.save_comment("table", "cat.sch.orders", "Looks good!", "steward@example.com")

    # Switch active replica to replica2 (different ReadOnlyDuckDBManager instance)
    set_write_behind_runtime(wb_env["replica2"])

    assert audit_mod.get_table_steward("cat.sch.orders") == "steward@example.com"
    col_ovr = audit_mod.get_column_overrides("cat.sch.orders")
    assert col_ovr["order_id"]["business_name"] == "Order ID"
    assert col_ovr["order_id"]["definition"] == "Primary key"

    tbl_ovr = audit_mod.get_table_business_name_override("cat.sch.orders")
    assert tbl_ovr["business_name_en"] == "Orders"
    assert tbl_ovr["business_name_fr"] == "Commandes"

    tree = comments_mod.get_table_comments("cat.sch.orders")
    assert len(tree) == 1
    assert tree[0]["comment_text"] == "Looks good!"

    # Check stream:pending_sync received events
    assert wb_env["redis"].xlen(wb_env["replica1"].outbox.stream_name) >= 4


def test_cross_replica_cms_tombstone_and_preferences_notifications_analytics(wb_env, monkeypatch):
    import streamlit as st

    monkeypatch.setattr(
        st,
        "session_state",
        {
            "user_name": "Alice Admin",
            "user_email": "alice@example.com",
            "user_oid": "u-1",
            "user_groups": ["admins"],
        },
        raising=False,
    )

    # Replica 1 creates a new CMS post and deletes the seeded one from baseline snapshot
    cms_mod.create_post(
        cms_mod.PostParams(
            post_type="tip",
            title="New Tip",
            body="Use filters",
            table_ref=None,
            author_email="alice@example.com",
            expiry_days=7,
        )
    )
    cms_mod.delete_post("seed-post-1")

    pers_mod._pref_upsert("cat.sch.t1", "bookmark")
    pers_mod._pref_upsert("cat.sch.t2", "bookmark")
    pers_mod._pref_delete("cat.sch.t1", "bookmark")
    pers_mod.set_editing_enabled(False, actor_email="alice@example.com")

    notifications_mod.mark_read("notif-1")

    old_ts = datetime.now(timezone.utc) - timedelta(days=10)
    analytics_mod.track_search(analytics_mod.SearchEvent("missing_tbl", 0, "alice@example.com", old_ts))

    # Replica 2 reads merged view
    set_write_behind_runtime(wb_env["replica2"])

    active_posts = cms_mod.get_active_posts()
    assert [p["title"] for p in active_posts] == ["New Tip"]

    assert pers_mod._pref_load("bookmark") == ["cat.sch.t2"]
    assert pers_mod._get_site_setting("editing_enabled") == "0"

    import src.pipelines as pipelines_mod

    pipelines_mod.create_pipeline_def(
        pipelines_mod.PipelineDefParams(
            title="Nightly ETL",
            backend="databricks",
            created_by="alice@example.com",
            databricks_job_id="12345",
        )
    )
    pipes = pipelines_mod.get_pipelines()
    assert len(pipes) == 1 and pipes[0]["title"] == "Nightly ETL"
    pid = pipes[0]["pipeline_id"]
    pipelines_mod._save_run(pid, "run-99", "alice@example.com")
    pipelines_mod._update_run(pid, "succeeded")

    set_write_behind_runtime(wb_env["replica2"])
    assert pipelines_mod.get_active_run(pid)["status"] == "succeeded"
    pipelines_mod.delete_pipeline_def(pid)
    assert pipelines_mod.get_pipelines() == []
    assert pipelines_mod.get_active_run(pid) is None
    set_write_behind_runtime(wb_env["replica2"])

    assert notifications_mod.get_unread_notifications("u-1") == []

    zeros = analytics_mod.get_zero_result_searches()
    assert len(zeros) == 1 and zeros[0]["query"] == "missing_tbl"
    alerts = analytics_mod.get_zero_result_alerts(days=7)
    assert len(alerts) == 1 and alerts[0]["query"] == "missing_tbl"


def test_api_and_db_queries_apply_redis_overlay(wb_env):
    wb_env["replica1"].upsert(
        "table_metadata_overrides",
        {
            "table_full_name": "cat.sch.t1",
            "description": "Overlay Table Desc",
            "steward_email": "new-steward@example.com",
        },
    )
    wb_env["replica1"].upsert(
        "business_name_overrides",
        {
            "table_full_name": "cat.sch.t1",
            "column_name": "col_a",
            "business_name": "Col A",
            "definition": "Overlay Col Def",
            "status": "published",
        },
    )
    set_write_behind_runtime(wb_env["replica2"])

    base_tbl_df = pd.DataFrame(
        [
            {
                "full_name": "cat.sch.t1",
                "catalog_name": "cat",
                "schema_name": "sch",
                "table_name": "t1",
                "table_description": "Old Desc",
                "steward_email": "old@example.com",
                "table_type": "MANAGED",
                "updated_at": "2026-01-01",
                "dq_score": "95",
                "dq_status": "PASS",
            }
        ]
    )
    with patch("src.api.queries._base_run_query", return_value=base_tbl_df):
        out_df = api_queries.get_authorized_tables(("g1",))
    assert out_df.iloc[0]["table_description"] == "Overlay Table Desc"
    assert out_df.iloc[0]["steward_email"] == "new-steward@example.com"

    base_cols_df = pd.DataFrame(
        [{"column_name": "col_a", "data_type": "STRING", "description": "Old Col Def"}]
    )
    with patch("src.api.queries._base_run_query", side_effect=[pd.DataFrame([{"n": 1}]), base_cols_df]):
        cols_df = api_queries.get_table_details("cat.sch.t1", ("g1",))
    assert cols_df.iloc[0]["description"] == "Overlay Col Def"

    with patch("src.db.queries.run_query", return_value=base_tbl_df):
        ui_df = db_queries.get_authorized_tables(("g1",))
    assert ui_df.iloc[0]["table_description"] == "Overlay Table Desc"


def test_sync_worker_drain_rebuild_snapshot_and_auto_reload(wb_env):
    wb_env["replica1"].upsert(
        "table_metadata_overrides",
        {
            "table_full_name": "cat.sch.t1",
            "description": "Synced Desc",
            "steward_email": "steward@example.com",
        },
    )

    sink = DictionaryWarehouseSink(delegate=InMemoryWarehouseSink())
    worker = build_dictionary_sync_worker(
        redis_client=wb_env["redis"],
        outbox=wb_env["replica1"].outbox,
        sink=sink,
    )
    drain_res, snap_res = run_write_behind_cycle(
        worker,
        snapshot_path=wb_env["snap_path"],
        duckdb_manager=wb_env["replica1"].snapshot,
        rebuild_snapshot=True,
    )
    assert drain_res.acked == 1
    assert snap_res is not None
    assert snap_res.table_counts["table_metadata_overrides"] == 1
    assert snap_res.pruned_counts["table_metadata_overrides"] == 1

    # Distribute the newly published snapshot to replica2's local path
    import shutil
    shutil.copy2(wb_env["snap_path"], wb_env["snap_path_2"])

    # Replica 2 still held generation 0; reading triggers SnapshotOutOfDate -> auto-reload -> reads from new snapshot!
    rows = wb_env["replica2"].read_merged("table_metadata_overrides", pk_value="cat.sch.t1")
    assert len(rows) == 1
    assert rows[0]["description"] == "Synced Desc"

    # Worker heartbeat written to site_settings is readable via src.sync.worker
    set_write_behind_runtime(wb_env["replica2"])
    assert sync_worker_ui.read_worker_heartbeat() != ""


def test_get_write_behind_runtime_lazy_init_and_uc_propagation(tmp_path, monkeypatch):
    from platform_core.sync_worker import DatabricksSQLWarehouseSink, SyncOperation
    from src.db.write_behind import (
        _attach_synthetic_pk,
        get_write_behind_runtime,
        normalize_timestamp_value,
    )

    reset_write_behind_runtime()
    monkeypatch.setenv("WRITE_BEHIND_ENABLED", "true")
    monkeypatch.delenv("REDIS_URL", raising=False)
    monkeypatch.setenv("ENVIRONMENT", "development")
    snap = tmp_path / "lazy.duckdb"
    build_snapshot_db(snap, {}, utc_now_iso(), generation=0)
    monkeypatch.setenv("RO_DUCKDB_PATH", str(snap))

    rt = get_write_behind_runtime()
    assert rt is not None
    assert rt.reload_snapshot_if_present() is True
    assert get_write_behind_runtime() is rt

    # Synthetic PK attachment and timestamp normalization
    rows = _attach_synthetic_pk(
        "business_name_overrides",
        [{"table_full_name": "c.s.t", "column_name": "col"}],
    )
    assert rows[0]["id"] == "c.s.t::col"
    pref_rows = _attach_synthetic_pk(
        "user_preferences",
        [{"user_oid": "u1", "table_full_name": "c.s.t", "pref_type": "bookmark"}],
    )
    assert pref_rows[0]["id"] == "u1::c.s.t::bookmark"
    assert normalize_timestamp_value(None) is None
    assert "T" in (normalize_timestamp_value(pd.Timestamp("2026-01-01T12:00:00")) or "")

    # DictionaryWarehouseSink UC side-effect forwarding
    class _FakeDbSink(DatabricksSQLWarehouseSink):
        def __init__(self):
            super().__init__(catalog="cat", schema="sch")
            self.batches = []

        def apply_batch(self, operations):
            self.batches.append(list(operations))

        def fetch_table_rows(self, table):
            return []

    sink = DictionaryWarehouseSink(delegate=_FakeDbSink(), push_uc_metadata=True)
    ops = [
        SyncOperation(
            stream_id="1-0",
            op="upsert",
            table="table_metadata_overrides",
            pk_field="table_full_name",
            pk_value="c.s.t",
            payload={"table_full_name": "c.s.t", "description": "D", "steward_email": "s@e.com"},
            updated_at=utc_now_iso(),
        ),
        SyncOperation(
            stream_id="2-0",
            op="upsert",
            table="business_name_overrides",
            pk_field="id",
            pk_value="c.s.t::col",
            payload={"id": "c.s.t::col", "table_full_name": "c.s.t", "column_name": "col", "definition": "Def", "status": "published"},
            updated_at=utc_now_iso(),
        ),
        SyncOperation(
            stream_id="3-0",
            op="upsert",
            table="table_business_name_overrides",
            pk_field="table_full_name",
            pk_value="c.s.t",
            payload={"table_full_name": "c.s.t", "business_name_en": "T", "status": "published"},
            updated_at=utc_now_iso(),
        ),
    ]
    with patch("src.sync.push._push_to_databricks") as mock_push:
        sink.apply_batch(ops)
    assert mock_push.call_count == 4
    assert sink.fetch_table_rows("table_metadata_overrides") == []
    reset_write_behind_runtime()


def test_admin_router_write_behind_status_audit_trigger_and_dlq_retry(wb_env, monkeypatch):
    from fastapi.testclient import TestClient

    import src.api.routers.admin as admin_router
    from src.api.main import app

    monkeypatch.setenv("ENVIRONMENT", "development")
    monkeypatch.setenv("ENABLE_MOCK_AUTH", "true")
    admin_router._ADMIN_AUDIT_EVENTS.clear()
    admin_router._IDEMPOTENCY_GUARD = None

    wb_env["replica1"].upsert(
        "site_settings",
        {
            "key": "worker_heartbeat",
            "value": "2026-12-02T00:00:00+00:00",
            "updated_at": "2026-12-02T00:00:00+00:00",
            "updated_by": "sync-daemon",
        },
    )
    wb_env["replica1"].upsert(
        "audit_log",
        {
            "event_id": "wb-audit-1",
            "event_type": "table_description_change",
            "object_type": "TABLE",
            "object_name": "cat.sch.t1",
            "actor_email": "steward@example.com",
            "old_value": "a",
            "new_value": "b",
            "created_at": "2026-12-02T00:00:00+00:00",
        },
    )
    rt = wb_env["replica1"]
    rt.upsert("table_metadata_overrides", {"table_full_name": "cat.sch.t1", "description": "first"})
    source_id, fields = wb_env["redis"].xrange(rt.outbox.stream_name)[-1]
    dlq_stream = f"{rt.outbox.stream_name}:dlq"
    dlq_id = wb_env["redis"].xadd(
        dlq_stream, {**fields, "source_stream_id": source_id, "attempts": "3", "error": "RuntimeError"},
    )

    client = TestClient(app)
    read_headers = {"Authorization": "Bearer mock-ops-viewer"}
    st_resp = client.get("/api/v1/admin/status", headers=read_headers)
    assert st_resp.status_code == 200
    st_body = st_resp.json()
    assert st_body["last_successful_sync_at"] == "2026-12-02T00:00:00+00:00"
    assert st_body["metrics"]["failed_sync"] == 1
    assert st_body["status"] == "degraded"

    op_headers = {
        "Authorization": "Bearer mock-service-operator",
        "X-Target-Environment": "development",
    }
    trig = client.post(
        "/api/v1/admin/sync/trigger",
        headers={**op_headers, "Idempotency-Key": "wb-trig-1"},
        json={"scope": "incremental"},
    )
    assert trig.status_code == 202
    assert trig.json()["status"] == "accepted"

    retry_ok = client.post(f"/api/v1/admin/sync/retry/{dlq_id}", headers=op_headers)
    assert retry_ok.status_code == 200
    assert retry_ok.json()["status"] == "retried"
    assert wb_env["redis"].xlen(dlq_stream) == 0

    outdated = wb_env["redis"].xadd(dlq_stream, fields)
    rt.upsert("table_metadata_overrides", {"table_full_name": "cat.sch.t1", "description": "newer"})
    assert client.post(f"/api/v1/admin/sync/retry/{outdated}", headers=op_headers).status_code == 409
    assert wb_env["redis"].xlen(dlq_stream) == 1

    retry_missing = client.post("/api/v1/admin/sync/retry/missing-id", headers=op_headers)
    assert retry_missing.status_code == 404

    audit_resp = client.get("/api/v1/admin/audit", headers=read_headers)
    assert audit_resp.status_code == 200
    ids = {e["event_id"] for e in audit_resp.json()}
    assert "wb-audit-1" in ids


def test_platform_auth_and_browser_auth_router_and_hmac_claims(monkeypatch):
    from unittest.mock import MagicMock

    from fastapi.responses import RedirectResponse
    from fastapi.testclient import TestClient

    import src.auth as auth_mod
    import src.platform_auth as pa_mod
    from src.api.main import app

    assert auth_mod._validate_id_token_claims({"nonce": "wrong"}, "expected") is False

    monkeypatch.setenv("PLATFORM_AUTH_ENABLED", "true")
    monkeypatch.setenv("ENVIRONMENT", "development")
    monkeypatch.setenv("ENABLE_MOCK_AUTH", "false")
    monkeypatch.setattr(pa_mod, "TENANT_ID", "t-1")
    monkeypatch.setattr(pa_mod, "CLIENT_ID", "c-1")
    monkeypatch.setattr(pa_mod, "CLIENT_SECRET", "s-1")
    monkeypatch.setattr(pa_mod, "REDIRECT_URI", "http://localhost:8501/")

    fake_ba = MagicMock()
    fake_ba.session_cookie = "dd-session"
    fake_ba.manager.get_session.return_value = None
    fake_ba.login.return_value = RedirectResponse("https://login.example.com/auth", status_code=302)
    fake_ba.callback.return_value = RedirectResponse("/?table=cat.sch.t1", status_code=303)

    def _fake_sign_out(req, resp):
        sid = req.cookies.get("dd-session", "")
        if sid:
            fake_ba.manager.delete_session(sid)
        resp.delete_cookie("dd-session", path="/", httponly=True, samesite="lax")
        return "https://login.example.com/logout"

    fake_ba.sign_out.side_effect = _fake_sign_out

    with patch("platform_core.browser_auth.configure_browser_auth", return_value=fake_ba) as mock_cfg:
        ba = pa_mod.browser_auth()
        assert ba is fake_ba
        mock_cfg.assert_called_once()

    client = TestClient(app)
    with patch("src.api.routers.browser_auth.browser_auth", return_value=fake_ba):
        r_login = client.get("/api/v1/auth/login?table=cat.sch.t1", follow_redirects=False)
        assert r_login.status_code == 302
        fake_ba.login.assert_called_once_with("/?table=cat.sch.t1")

        r_cb = client.get("/api/v1/auth/callback?code=c&state=s", follow_redirects=False)
        assert r_cb.status_code == 303
        fake_ba.callback.assert_called_once()

        client.cookies.set("dd-session", "sess-123")
        r_logout = client.post("/api/v1/auth/logout")
        assert r_logout.status_code == 200
        assert r_logout.json() == {"status": "signed_out"}
        fake_ba.manager.delete_session.assert_called_once_with("sess-123")
        assert "dd-session=" in (r_logout.headers.get("set-cookie") or "")


def test_first_worker_snapshot_preserves_columns_used_by_catalog_joins(wb_env, tmp_path):
    from src.sync.write_behind_worker import build_dictionary_sync_worker, run_write_behind_cycle

    runtime = wb_env["replica1"]
    worker = build_dictionary_sync_worker(runtime=runtime, sink=InMemoryWarehouseSink())
    snapshot = tmp_path / "empty.duckdb"
    run_write_behind_cycle(
        worker, snapshot_path=snapshot, duckdb_manager=runtime.snapshot, rebuild_snapshot=True,
    )
    assert runtime.snapshot.query(
        "SELECT table_full_name, description, steward_email FROM table_metadata_overrides"
    ) == []
    assert runtime.snapshot.query(
        "SELECT table_full_name, column_name, definition FROM business_name_overrides"
    ) == []


def test_daemon_retries_initial_snapshot_after_redis_startup_failure(wb_env, monkeypatch):
    from threading import Event
    from types import SimpleNamespace

    from src.sync import daemon, write_behind_worker

    stop = Event()
    monkeypatch.setattr(daemon, "_stop_event", stop)
    monkeypatch.setattr(stop, "wait", lambda _seconds: False)
    monkeypatch.setenv("DUCKDB_USER_DATA_PATH", str(wb_env["replica1"].snapshot_path))

    rebuilds = []

    def run_cycle(_worker, *, snapshot_path, duckdb_manager, rebuild_snapshot):
        rebuilds.append(rebuild_snapshot)
        if len(rebuilds) == 1:
            raise ConnectionError("Redis has not started")
        stop.set()
        return SimpleNamespace(acked=0), object()

    monkeypatch.setattr(write_behind_worker, "run_write_behind_cycle", run_cycle)
    assert daemon._run_write_behind() == 0
    assert rebuilds == [True, True]
