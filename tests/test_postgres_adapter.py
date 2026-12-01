"""Unit and concurrency tests for src/db/postgres_adapter.py."""
from __future__ import annotations

import concurrent.futures
import json
import threading
from unittest.mock import MagicMock, patch

import pytest

import src.db.postgres_adapter as pg_mod
from src.db.postgres_adapter import (
    PostgresUserDataAdapter,
    _POSTGRES_SCHEMA_STATEMENTS,
    _to_postgres_sql,
    is_postgres_backend,
    reset_postgres_adapter,
    validate_postgres_config,
)


@pytest.fixture(autouse=True)
def _reset_singleton():
    reset_postgres_adapter()
    yield
    reset_postgres_adapter()


class TestBackendSelection:
    def test_defaults_to_duckdb(self, monkeypatch):
        monkeypatch.delenv("USER_DATA_BACKEND", raising=False)
        assert is_postgres_backend() is False

    def test_postgres_requires_dsn(self, monkeypatch):
        monkeypatch.setenv("USER_DATA_BACKEND", "postgres")
        monkeypatch.delenv("POSTGRES_DSN", raising=False)
        assert is_postgres_backend() is True
        with pytest.raises(RuntimeError, match="POSTGRES_DSN must be set"):
            validate_postgres_config()

    def test_invalid_backend_raises_value_error(self, monkeypatch):
        monkeypatch.setenv("USER_DATA_BACKEND", "sqlite")
        with pytest.raises(ValueError, match="Unsupported USER_DATA_BACKEND"):
            is_postgres_backend()


class TestSqlTranslation:
    def test_translates_timestamps_arrays_and_insert_or_ignore(self):
        sql, params = _to_postgres_sql(
            "UPDATE user_data.pending_sync SET last_attempt_at = current_localtimestamp() "
            "WHERE sync_id IN %(ids)s AND payload_json->>'column_name' = %(col)s",
            {"ids": ("a", "b"), "col": "amount"},
        )
        assert "CURRENT_TIMESTAMP" in sql
        assert "= ANY(%(ids)s)" in sql
        assert "payload_json::jsonb->>'column_name'" in sql
        assert params == {"ids": ["a", "b"], "col": "amount"}

        ins_sql, ins_params = _to_postgres_sql(
            "INSERT OR IGNORE INTO user_data.audit_log (event_id) VALUES (?)",
            ["e1"],
        )
        assert ins_sql.startswith("INSERT INTO user_data.audit_log")
        assert "ON CONFLICT DO NOTHING" in ins_sql
        assert "%s" in ins_sql
        assert ins_params == ("e1",)


class TestSchemaMigration:
    def test_migrate_schema_covers_all_required_user_data_tables(self):
        executed: list[str] = []

        class _FakeCur:
            description = None

            def execute(self, sql, params=None):
                executed.append(sql)

            def fetchall(self):
                return []

            def close(self):
                pass

        class _FakeConn:
            def cursor(self):
                return _FakeCur()

            def commit(self):
                pass

            def rollback(self):
                pass

            def close(self):
                pass

        adapter = PostgresUserDataAdapter("postgresql://user:pass@localhost/db", conn_factory=lambda _: _FakeConn())
        adapter.migrate_schema()

        combined = "\n".join(executed)
        assert "CREATE SCHEMA IF NOT EXISTS user_data" in combined
        for table in (
            "audit_log",
            "admin_audit_events",
            "pending_sync",
            "user_preferences",
            "preferences",
            "comments",
            "table_metadata_overrides",
            "business_name_overrides",
            "table_business_name_overrides",
            "pipeline_definitions",
            "pipeline_runs",
            "site_settings",
            "search_analytics",
        ):
            assert f"user_data.{table}" in combined, f"Missing DDL for user_data.{table}"


class TestSkipLockedConcurrency:
    def test_claim_pending_sync_batch_uses_for_update_skip_locked(self):
        captured: list[tuple[str, dict]] = []

        class _FakeCur:
            description = [
                ("sync_id",), ("sync_type",), ("table_full_name",),
                ("payload_json",), ("attempts",), ("queued_by",),
            ]

            def execute(self, sql, params=None):
                captured.append((sql, params))

            def fetchall(self):
                return [("s1", "TABLE_DESC", "c.s.t", '{"definition":"hi"}', 1, "u@test.com")]

            def close(self):
                pass

        class _FakeConn:
            def cursor(self):
                return _FakeCur()

            def commit(self):
                pass

            def rollback(self):
                pass

            def close(self):
                pass

        adapter = PostgresUserDataAdapter("postgresql://localhost/db", conn_factory=lambda _: _FakeConn())
        rows = adapter.claim_pending_sync_batch(batch_size=10, max_attempts=3)
        assert len(rows) == 1
        assert "FOR UPDATE SKIP LOCKED" in captured[0][0]
        assert captured[0][1] == {"max": 3, "limit": 10}

    def test_concurrent_workers_drain_without_duplicates_or_lost_rows(self):
        """Simulate two concurrent sync workers claiming via SKIP LOCKED."""
        lock = threading.Lock()
        queue_rows: dict[str, dict] = {
            f"sync-{i}": {
                "sync_id": f"sync-{i}",
                "sync_type": "TABLE_DESC",
                "table_full_name": f"cat.sch.tbl_{i}",
                "payload_json": json.dumps({"definition": f"desc {i}"}),
                "attempts": 0,
                "status": "pending",
                "queued_by": "editor@test.com",
                "last_error": None,
            }
            for i in range(12)
        }

        class _SimCur:
            def __init__(self):
                self.description = None
                self._res = []

            def execute(self, sql, params=None):
                norm = " ".join(sql.split())
                if "FOR UPDATE SKIP LOCKED" in norm:
                    limit = params["limit"]
                    max_att = params["max"]
                    claimed = []
                    with lock:
                        for row in queue_rows.values():
                            if row["status"] == "pending" and row["attempts"] < max_att:
                                row["status"] = "syncing"
                                row["attempts"] += 1
                                claimed.append((
                                    row["sync_id"],
                                    row["sync_type"],
                                    row["table_full_name"],
                                    row["payload_json"],
                                    row["attempts"],
                                    row["queued_by"],
                                ))
                                if len(claimed) >= limit:
                                    break
                    self.description = [
                        ("sync_id",), ("sync_type",), ("table_full_name",),
                        ("payload_json",), ("attempts",), ("queued_by",),
                    ]
                    self._res = claimed
                elif "SET status='done'" in norm:
                    with lock:
                        queue_rows[params["id"]]["status"] = "done"
                    self.description = None
                    self._res = []
                else:
                    self.description = None
                    self._res = []

            def fetchall(self):
                return list(self._res)

            def close(self):
                pass

        class _SimConn:
            def cursor(self):
                return _SimCur()

            def commit(self):
                pass

            def rollback(self):
                pass

            def close(self):
                pass

        adapter = PostgresUserDataAdapter("postgresql://localhost/db", conn_factory=lambda _: _SimConn())
        pushed: list[str] = []
        push_lock = threading.Lock()

        def _fake_push(stype, table_fn, payload):
            with push_lock:
                pushed.append(table_fn)

        from src.sync.push import _process_sync_queue

        with patch("src.sync.push._push_to_databricks", side_effect=_fake_push), \
             patch("src.sync.push._notify_bookmarkers"), \
             patch("src.sync.push._SYNC_BATCH_SIZE", 4):
            def _worker():
                total = 0
                while True:
                    n = _process_sync_queue(conn=adapter)
                    if not n:
                        break
                    total += n
                return total

            with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
                counts = list(pool.map(lambda _: _worker(), range(3)))

        assert sum(counts) == 12
        assert len(pushed) == 12
        assert len(set(pushed)) == 12
        assert all(r["status"] == "done" for r in queue_rows.values())


class TestDaemonConnPostgresDispatch:
    def test_daemon_conn_uses_postgres_when_enabled(self, monkeypatch):
        monkeypatch.setenv("USER_DATA_BACKEND", "postgres")
        monkeypatch.setenv("POSTGRES_DSN", "postgresql://localhost/dd")
        fake_adapter = MagicMock()
        fake_adapter.open = True
        with patch("src.sync.daemon_db.get_postgres_adapter", return_value=fake_adapter):
            from src.sync.daemon_db import DaemonConn
            dc = DaemonConn()
            assert dc.open is True
            assert dc._claims_sync_atomically is True
            dc.claim_pending_sync_batch(batch_size=5, max_attempts=3)
            fake_adapter.claim_pending_sync_batch.assert_called_once_with(batch_size=5, max_attempts=3)
            dc.close()
            fake_adapter.close.assert_called_once()
