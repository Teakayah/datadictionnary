"""Scoped Admin & Status API router implementing the Shared Cross-App Contract."""
from __future__ import annotations

import json
import logging
import os
import re
import uuid
from typing import Any, Optional

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Response, status
from platform_core.admin import (
    AuditEvent,
    IDEMPOTENCY_KEY_HEADER,
    IdempotencyGuard,
    ServiceStatus,
    require_target_environment,
    sanitize_audit_details,
    validate_target_environment,
)
from platform_core.auth import flush_entra_groups_cache
from platform_core.config import get_environment, get_tenant_id
from platform_core.http_client import CORRELATION_HEADER, correlation_id_var
from platform_core.middleware import resolve_correlation_id
from platform_core.outbox import run_with_snapshot_reload, utc_now_iso
from platform_core.redis_client import get_redis_client
from pydantic import BaseModel, Field

from src.api.auth import AuthenticatedUser, has_role
from src.api.deps import get_current_user
from src.auth_graph import clear_groups_cache
from src.cache import redis_cache

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/admin", tags=["admin"])

_READ_ROLES = (
    "operations_viewer",
    "service_operator",
    "brand_administrator",
    "access_approver",
    "api_steward",
    "admin",
)
_OPERATOR_ROLES = ("service_operator", "admin")

# In-memory fallback stores for environments without Redis/Warehouse (e.g. demo / unit tests).
_ADMIN_AUDIT_EVENTS: list[dict[str, Any]] = []
_IDEMPOTENCY_CACHE: dict[tuple[str, str, str], dict[str, Any]] = {}
_IDEMPOTENCY_GUARDS: dict[str, IdempotencyGuard] = {}
_MAX_IN_MEMORY_EVENTS = 500


def reset_admin_state() -> None:
    """Clear in-memory audit events and cached idempotency guards (for tests)."""
    _ADMIN_AUDIT_EVENTS.clear()
    _IDEMPOTENCY_CACHE.clear()
    _IDEMPOTENCY_GUARDS.clear()


def _now_iso() -> str:
    return utc_now_iso()


def _current_environment() -> str:
    return get_environment()


def _resolve_correlation_id(x_correlation_id: Optional[str], response: Response) -> str:
    candidate = correlation_id_var.get() or x_correlation_id
    cid = resolve_correlation_id(candidate)
    response.headers[CORRELATION_HEADER] = cid
    return cid


def _check_target_environment(
    x_target_environment: Optional[str],
    *,
    required: bool,
) -> str:
    return validate_target_environment(
        x_target_environment,
        expected_env=_current_environment(),
        required=required,
    )


def _get_idempotency_guard() -> IdempotencyGuard:
    redis_url = os.getenv("REDIS_URL", "").strip()
    env = _current_environment()
    cache_id = f"{env}:{redis_url}"
    guard = _IDEMPOTENCY_GUARDS.get(cache_id)
    if guard is None:
        allow_mem = env == "development" or "PYTEST_CURRENT_TEST" in os.environ
        redis_client = get_redis_client(
            redis_url or None,
            allow_in_memory_fallback=allow_mem,
            password=os.getenv("REDIS_PASSWORD") or None,
            ssl_ca_certs=os.getenv("REDIS_TLS_CA_FILE") or None,
        )
        guard = IdempotencyGuard(redis_client=redis_client, ttl_seconds=3600, key_prefix="ddic:admin:idemp")
        _IDEMPOTENCY_GUARDS[cache_id] = guard
    return guard


def _require_roles(user: AuthenticatedUser, roles: tuple[str, ...]) -> None:
    if not has_role(user, *roles):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Insufficient role permissions for this admin endpoint.",
        )


def _actor_role_label(user: AuthenticatedUser) -> str:
    roles = getattr(user, "roles", None) or []
    return str(roles[0]) if roles else "none"


def _sanitize_details(details: dict[str, Any] | None) -> dict[str, Any]:
    """Strip any secret-looking keys so tokens/credentials/row values are never exposed."""
    return sanitize_audit_details(details)


def _record_admin_audit(
    *,
    correlation_id: str,
    user: AuthenticatedUser,
    action: str,
    resource: str,
    outcome: str,
    details: dict[str, Any] | None = None,
) -> dict[str, Any]:
    env = _current_environment()
    safe_details = sanitize_audit_details(details)
    audit_obj = AuditEvent(
        correlation_id=correlation_id,
        service="data-dictionary",
        environment=env,
        actor_email=user.email or user.oid,
        actor_role=_actor_role_label(user),
        action=action,
        resource=resource,
        outcome=outcome,
        created_at=_now_iso(),
        details=safe_details,
    )
    event = audit_obj.model_dump()
    _ADMIN_AUDIT_EVENTS.append(event)
    if len(_ADMIN_AUDIT_EVENTS) > _MAX_IN_MEMORY_EVENTS:
        del _ADMIN_AUDIT_EVENTS[: len(_ADMIN_AUDIT_EVENTS) - _MAX_IN_MEMORY_EVENTS]

    # Best-effort persistence to Redis write-behind overlay + stream:pending_sync
    try:
        from src.db.write_behind import get_write_behind_runtime, write_behind_active

        if write_behind_active():
            rt = get_write_behind_runtime()
            if rt is not None:
                from platform_core.admin import AdminAuditStore

                AdminAuditStore(rt.outbox, db_manager=rt.snapshot).record_event(audit_obj)
    except Exception as exc:
        logger.debug("Admin audit write-behind persist skipped: %s", exc)

    return event


def _get_user_data_reader():
    """Return a DuckDB user_data connection when available, else None."""
    try:
        from src.db.duckdb_adapter import _duckdb_available, _DuckDBConn
        from src.config import DUCKDB_PATH
        if _duckdb_available():
            return _DuckDBConn(DUCKDB_PATH)
    except Exception:
        pass
    return None


def _get_user_data_writer():
    """Return a writable DuckDB user_data connection when available, else None."""
    try:
        from src.db.duckdb_adapter import _duckdb_available, _DuckDBConn
        from src.config import DUCKDB_PATH
        if _duckdb_available() and os.getenv("DUCKDB_READ_ONLY", "false").lower() not in ("1", "true", "yes"):
            return _DuckDBConn(DUCKDB_PATH, read_only=False)
    except Exception:
        pass
    return None


class AdminStatusResponse(ServiceStatus):
    service: str = "data-dictionary"


AdminAuditEntry = AuditEvent


class SyncTriggerRequest(BaseModel):
    scope: str = Field(default="full", max_length=64)


class GroupsCacheFlushRequest(BaseModel):
    user_oid: Optional[str] = Field(default=None, max_length=128)


def _inspect_status_write_behind(
    metrics: dict[str, Any],
) -> tuple[str, Optional[str], Optional[str]]:
    """Inspect Redis write-behind outbox/DLQ and site settings for service status."""
    from src.db.write_behind import get_write_behind_runtime

    service_status = "healthy"
    last_sync_at: Optional[str] = None
    last_failure: Optional[str] = None
    try:
        rt = get_write_behind_runtime()
        if rt is not None:
            for row in rt.read_merged("site_settings"):
                key = row.get("key")
                val = row.get("value")
                if key == "worker_heartbeat" and val:
                    last_sync_at = str(val)
                elif key == "dr_resync_status" and val and str(val).startswith("Error"):
                    last_failure = str(val)
                    service_status = "degraded"
            metrics["pending_sync"] = int(rt.redis.xlen(rt.outbox.stream_name))
            dlq_cnt = int(rt.redis.xlen(f"{rt.outbox.stream_name}:dlq"))
            metrics["failed_sync"] = dlq_cnt
            if dlq_cnt > 0:
                service_status = "degraded"
    except Exception as exc:
        logger.warning("Admin status write-behind inspection failed: %s", exc)
        service_status = "degraded"
        last_failure = "write-behind store inspection failed"
    return service_status, last_sync_at, last_failure


def _inspect_status_duckdb(
    metrics: dict[str, Any],
) -> tuple[str, Optional[str], Optional[str]]:
    """Inspect DuckDB user_data settings and pending_sync counts for service status."""
    service_status = "healthy"
    last_sync_at: Optional[str] = None
    last_failure: Optional[str] = None
    conn = _get_user_data_reader()
    if conn is None:
        return service_status, last_sync_at, last_failure
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT key, value FROM user_data.site_settings "
                "WHERE key IN ('worker_heartbeat', 'dr_resync_status', 'last_sync_trigger')"
            )
            for key, val in cur.fetchall() or []:
                if key == "worker_heartbeat" and val:
                    last_sync_at = str(val)
                elif key == "dr_resync_status" and val and str(val).startswith("Error"):
                    last_failure = str(val)
                    service_status = "degraded"
            cur.execute("SELECT status, COUNT(*) FROM user_data.pending_sync GROUP BY status")
            for st_name, cnt in cur.fetchall() or []:
                if st_name == "pending":
                    metrics["pending_sync"] = int(cnt)
                elif st_name == "failed":
                    metrics["failed_sync"] = int(cnt)
                    if int(cnt) > 0:
                        service_status = "degraded"
    except Exception as exc:
        logger.warning("Admin status DB inspection failed: %s", exc)
        service_status = "degraded"
        last_failure = "user_data store inspection failed"
    return service_status, last_sync_at, last_failure


@router.get("/status", response_model=AdminStatusResponse)
async def admin_status(
    response: Response,
    user: AuthenticatedUser = Depends(get_current_user),
    x_correlation_id: Optional[str] = Header(default=None, alias=CORRELATION_HEADER),
    env: str = Depends(require_target_environment(required=False)),
):
    """Return standardized service status, sync freshness, and operational metrics."""
    _require_roles(user, _READ_ROLES)
    _resolve_correlation_id(x_correlation_id, response)

    metrics: dict[str, Any] = {"pending_sync": 0, "failed_sync": 0}
    from src.db.write_behind import write_behind_active

    if write_behind_active():
        service_status, last_sync_at, last_failure = _inspect_status_write_behind(metrics)
    else:
        service_status, last_sync_at, last_failure = _inspect_status_duckdb(metrics)

    return AdminStatusResponse(
        service="data-dictionary",
        environment=env,
        version=os.getenv("APP_VERSION", "1.0.0"),
        git_sha=os.getenv("GIT_SHA", "unknown"),
        status=service_status,
        checked_at=_now_iso(),
        last_successful_sync_at=last_sync_at,
        last_failure=last_failure,
        metrics=metrics,
        diagnostics_url="/health/ready",
    )


def _make_steward_audit_event(
    *,
    event_id: str,
    event_type: str,
    object_type: str,
    object_name: str,
    actor_email: str,
    created_at: str,
    env: str,
) -> dict[str, Any]:
    """Build a normalized AdminAuditEntry payload from steward audit_log fields."""
    return AuditEvent(
        event_id=event_id,
        correlation_id=event_id,
        service="data-dictionary",
        environment=env,
        actor_email=actor_email,
        actor_role="steward",
        action=event_type,
        resource=object_name or object_type,
        outcome="recorded",
        created_at=created_at,
        details=sanitize_audit_details({"object_type": object_type}),
    ).model_dump()


def _collect_audit_events_write_behind(
    events: list[dict[str, Any]],
    *,
    env: str,
    correlation_id: Optional[str],
    actor: Optional[str],
    action: Optional[str],
    limit: int,
) -> None:
    """Append write-behind AdminAuditStore and steward audit_log entries into ``events``."""
    try:
        from platform_core.admin import AdminAuditStore
        from src.db.write_behind import get_write_behind_runtime

        rt = get_write_behind_runtime()
        if rt is None:
            return
        store = AdminAuditStore(rt.outbox, db_manager=rt.snapshot)
        seen_ids = {e.get("event_id") for e in events}
        listed_events = run_with_snapshot_reload(
            lambda: store.list_events(
                correlation_id=correlation_id,
                actor=actor,
                action=action,
                limit=limit,
            ),
            rt.reload_snapshot_if_present,
        )
        for ev in listed_events:
            dumped = ev.model_dump()
            if dumped.get("event_id") not in seen_ids:
                events.append(dumped)
                seen_ids.add(dumped.get("event_id"))
        for row in rt.read_merged("audit_log"):
            eid = str(row.get("event_id") or "")
            if eid and eid not in seen_ids:
                events.append(
                    _make_steward_audit_event(
                        event_id=eid,
                        event_type=str(row.get("event_type") or ""),
                        object_type=str(row.get("object_type") or ""),
                        object_name=str(row.get("object_name") or ""),
                        actor_email=str(row.get("actor_email") or ""),
                        created_at=str(row.get("created_at") or ""),
                        env=env,
                    )
                )
    except Exception as exc:
        logger.debug("Could not query write-behind audit events: %s", exc)


def _collect_audit_events_duckdb(
    events: list[dict[str, Any]],
    *,
    env: str,
    limit: int,
) -> None:
    """Append historical DuckDB steward audit_log rows into ``events``."""
    conn = _get_user_data_reader()
    if conn is None:
        return
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT event_id, event_type, object_type, object_name, actor_email, created_at "
                "FROM user_data.audit_log ORDER BY created_at DESC LIMIT %(lim)s",
                {"lim": limit},
            )
            for eid, etype, otype, oname, actor_email, created_at in cur.fetchall() or []:
                events.append(
                    _make_steward_audit_event(
                        event_id=str(eid),
                        event_type=str(etype or ""),
                        object_type=str(otype or ""),
                        object_name=str(oname or ""),
                        actor_email=str(actor_email or ""),
                        created_at=str(created_at or ""),
                        env=env,
                    )
                )
    except Exception as exc:
        logger.debug("Could not query audit_log table: %s", exc)


def _filter_and_sort_audit_events(
    events: list[dict[str, Any]],
    *,
    correlation_id: Optional[str],
    actor: Optional[str],
    action: Optional[str],
    limit: int,
) -> list[dict[str, Any]]:
    """Filter, sort newest-first, and truncate audit events."""
    filtered = events
    if correlation_id:
        filtered = [e for e in filtered if e.get("correlation_id") == correlation_id]
    if actor:
        actor_lc = actor.lower()
        filtered = [e for e in filtered if (e.get("actor_email") or "").lower() == actor_lc]
    if action:
        filtered = [e for e in filtered if e.get("action") == action]
    filtered.sort(key=lambda e: str(e.get("created_at") or ""), reverse=True)
    return filtered[:limit]


@router.get("/audit", response_model=list[AdminAuditEntry])
async def admin_audit(
    response: Response,
    correlation_id: Optional[str] = Query(default=None),
    actor: Optional[str] = Query(default=None),
    action: Optional[str] = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    user: AuthenticatedUser = Depends(get_current_user),
    x_correlation_id: Optional[str] = Header(default=None, alias=CORRELATION_HEADER),
    env: str = Depends(require_target_environment(required=False)),
):
    """Return filtered audit events without exposing table row values or credentials."""
    _require_roles(user, _READ_ROLES)
    _resolve_correlation_id(x_correlation_id, response)

    events: list[dict[str, Any]] = list(_ADMIN_AUDIT_EVENTS)
    from src.db.write_behind import write_behind_active

    if write_behind_active():
        _collect_audit_events_write_behind(
            events,
            env=env,
            correlation_id=correlation_id,
            actor=actor,
            action=action,
            limit=limit,
        )
    else:
        _collect_audit_events_duckdb(events, env=env, limit=limit)

    return _filter_and_sort_audit_events(
        events,
        correlation_id=correlation_id,
        actor=actor,
        action=action,
        limit=limit,
    )


@router.post("/sync/trigger", status_code=status.HTTP_202_ACCEPTED)
async def trigger_sync(
    response: Response,
    body: Optional[SyncTriggerRequest] = None,
    user: AuthenticatedUser = Depends(get_current_user),
    x_correlation_id: Optional[str] = Header(default=None, alias=CORRELATION_HEADER),
    env: str = Depends(require_target_environment(required=True)),
    idempotency_key: Optional[str] = Header(default=None, alias=IDEMPOTENCY_KEY_HEADER),
):
    """Trigger an approved metadata sync job."""
    _require_roles(user, _OPERATOR_ROLES)
    cid = _resolve_correlation_id(x_correlation_id, response)

    actor = user.email or user.oid
    action = "sync.trigger"
    scope = body.scope if body else "full"
    payload = {"scope": scope}
    guard = _get_idempotency_guard()

    def _do_trigger() -> tuple[int, dict[str, Any]]:
        job_id = str(uuid.uuid4())
        from src.db.write_behind import get_write_behind_runtime, write_behind_active

        if write_behind_active():
            try:
                rt = get_write_behind_runtime()
                if rt is not None:
                    from platform_core.outbox import utc_now_iso

                    rt.upsert(
                        "site_settings",
                        {
                            "key": "last_sync_trigger",
                            "value": json.dumps({"job_id": job_id, "scope": scope, "correlation_id": cid}),
                            "updated_at": utc_now_iso(),
                            "updated_by": actor,
                        },
                        actor=actor,
                        correlation_id=cid,
                    )
            except Exception as exc:
                logger.warning("Failed to persist write-behind sync trigger job: %s", exc)
        else:
            writer = _get_user_data_writer()
            if writer is not None:
                try:
                    with writer.cursor() as cur:
                        cur.execute_write(
                            "INSERT INTO user_data.pending_sync "
                            "(sync_id, sync_type, table_full_name, payload_json, queued_by, queued_at, status) "
                            "VALUES (%(id)s, 'SYNC_TRIGGER', NULL, %(payload)s, %(by)s, current_timestamp(), 'pending')",
                            {
                                "id": job_id,
                                "payload": json.dumps({"scope": scope, "correlation_id": cid}),
                                "by": actor,
                            },
                        )
                except Exception as exc:
                    logger.warning("Failed to persist sync trigger job: %s", exc)

        _record_admin_audit(
            correlation_id=cid,
            user=user,
            action=action,
            resource=f"sync:{scope}",
            outcome="accepted",
            details={"job_id": job_id, "scope": scope},
        )
        return status.HTTP_202_ACCEPTED, {
            "status": "accepted",
            "job_id": job_id,
            "scope": scope,
            "environment": env,
            "correlation_id": cid,
        }

    res = guard.execute(
        _do_trigger,
        actor=actor,
        action=action,
        idempotency_key=idempotency_key,
        payload=payload,
    )
    return res["body"]


@router.post("/sync/retry/{job_id}")
async def retry_sync_job(
    job_id: str,
    response: Response,
    user: AuthenticatedUser = Depends(get_current_user),
    x_correlation_id: Optional[str] = Header(default=None, alias=CORRELATION_HEADER),
    env: str = Depends(require_target_environment(required=True)),
    idempotency_key: Optional[str] = Header(default=None, alias=IDEMPOTENCY_KEY_HEADER),
):
    """Retry a failed sync job in pending_sync."""
    _require_roles(user, _OPERATOR_ROLES)
    cid = _resolve_correlation_id(x_correlation_id, response)

    actor = user.email or user.oid
    action = f"sync.retry:{job_id}"
    payload = {"job_id": job_id}
    guard = _get_idempotency_guard()

    def _do_retry() -> tuple[int, dict[str, Any]]:
        from src.db.write_behind import get_write_behind_runtime, write_behind_active

        if write_behind_active():
            rt = get_write_behind_runtime()
            if rt is None:
                raise HTTPException(
                    status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                    detail="Write-behind Redis store is unavailable.",
                )
            dlq_stream = f"{rt.outbox.stream_name}:dlq"
            dlq_entries = rt.redis.xrange(dlq_stream, count=500)
            matched = next(
                (
                    (dlq_id, fields)
                    for dlq_id, fields in dlq_entries
                    if dlq_id == job_id or fields.get("source_stream_id") == job_id
                ),
                None,
            )
            if matched is not None:
                dlq_id, fields = matched
                replay_fields = {
                    k: v
                    for k, v in fields.items()
                    if k not in ("source_stream_id", "error", "failed_at")
                }
                replay_fields["attempts"] = "0"
                from src.db.write_behind import DURABLE_TABLE_PKS

                table = fields.get("table", "")
                key = fields.get("pk_value", "")
                revision = fields.get("revision", "")
                if table not in DURABLE_TABLE_PKS or not key or not revision:
                    raise HTTPException(status_code=409, detail="Sync job is missing its current revision.")
                overlay = rt.outbox.overlay_key(table)
                current = rt.redis.hget(overlay, key)
                if (
                    not current
                    or json.loads(current).get("_revision") != revision
                    or rt.redis.requeue_if_current(
                        dlq_stream, rt.outbox.stream_name, dlq_id, overlay, key, current, replay_fields,
                    ) is None
                ):
                    raise HTTPException(status_code=409, detail="Sync job has already changed or been retried.")
            else:
                pending_entries = rt.redis.xrange(rt.outbox.stream_name, count=500)
                if not any(sid == job_id for sid, _ in pending_entries):
                    raise HTTPException(
                        status_code=status.HTTP_404_NOT_FOUND,
                        detail=f"Sync job '{job_id}' not found.",
                    )
        else:
            writer = _get_user_data_writer()
            if writer is not None:
                with writer.cursor() as cur:
                    cur.execute(
                        "SELECT sync_id FROM user_data.pending_sync WHERE sync_id = %(id)s",
                        {"id": job_id},
                    )
                    found = cur.fetchall()
                    if not found:
                        raise HTTPException(
                            status_code=status.HTTP_404_NOT_FOUND,
                            detail=f"Sync job '{job_id}' not found.",
                        )
                    cur.execute_write(
                        "UPDATE user_data.pending_sync "
                        "SET status = 'pending', attempts = 0, last_error = NULL "
                        "WHERE sync_id = %(id)s",
                        {"id": job_id},
                    )

        _record_admin_audit(
            correlation_id=cid,
            user=user,
            action="sync.retry",
            resource=f"sync_job:{job_id}",
            outcome="retried",
            details={"job_id": job_id},
        )
        return status.HTTP_200_OK, {
            "status": "retried",
            "job_id": job_id,
            "environment": env,
            "correlation_id": cid,
        }

    res = guard.execute(
        _do_retry,
        actor=actor,
        action=action,
        idempotency_key=idempotency_key,
        payload=payload,
    )
    return res["body"]


_SELECT_PRIVILEGES = frozenset({"SELECT", "ALL PRIVILEGES", "ALL_PRIVILEGES"})
_IDENTIFIER_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,127}$")
_PII_HINT_KEYWORDS: tuple[tuple[str, str], ...] = (
    ("ssn", "SSN"),
    ("sin", "Government ID"),
    ("passport", "Passport"),
    ("credit_card", "Payment Card"),
    ("card_number", "Payment Card"),
    ("iban", "Bank Account"),
    ("email", "Email"),
    ("phone", "Phone"),
    ("mobile", "Phone"),
    ("salary", "Compensation"),
    ("compensation", "Compensation"),
    ("dob", "Date of Birth"),
    ("birth", "Date of Birth"),
    ("address", "Address"),
)


def _validate_catalog_ident(name: str, kind: str) -> str:
    if not _IDENTIFIER_RE.fullmatch(name):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Invalid {kind} identifier.",
        )
    return name


def _infer_column_pii_hint(column_name: str) -> Optional[str]:
    lowered = column_name.lower()
    for token, label in _PII_HINT_KEYWORDS:
        if token in lowered:
            return label
    return None


def _split_privileges_rows(rows: list[dict[str, Any]]) -> tuple[list[str], list[str]]:
    select_set: set[str] = set()
    browse_set: set[str] = set()
    for row in rows:
        principal = str(row.get("principal") or "").strip()
        if not principal:
            continue
        priv = str(row.get("privilege") or "").strip().upper()
        if priv in _SELECT_PRIVILEGES:
            select_set.add(principal)
        elif priv == "BROWSE":
            browse_set.add(principal)
    return sorted(select_set), sorted(browse_set - select_set)


def _load_catalog_table_permissions(full_name: str) -> tuple[list[str], list[str]]:
    """Return ``(select_principals, browse_only_principals)`` for ``full_name``."""
    from src.config import CATALOG_CACHE, SCHEMA_CACHE, is_demo_mode
    from src.db.queries import _base_run_query
    from src.demo.data import _DEMO_GRANTS

    if is_demo_mode():
        df = _DEMO_GRANTS.get(full_name)
        rows = df.to_dict("records") if df is not None and not df.empty else []
        return _split_privileges_rows(rows)

    sql = (
        f"SELECT DISTINCT principal, privilege "
        f"FROM {CATALOG_CACHE}.{SCHEMA_CACHE}.permissions_cache "
        f"WHERE table_full_name = %(fn)s"
    )  # nosec B608
    df = _base_run_query(sql, {"fn": full_name})
    if df is None:
        raise HTTPException(503, "Catalog permissions are unavailable.")
    return _split_privileges_rows(df.to_dict("records"))


def _build_catalog_table_summary(
    row: dict[str, Any], *, needle: str, desc_field: str
) -> Optional[dict[str, Any]]:
    fn = str(row.get("full_name") or "")
    raw_desc = row.get(desc_field)
    desc = "" if raw_desc is None else str(raw_desc)
    if needle and needle not in fn.lower() and needle not in desc.lower():
        return None
    select_principals, browse_principals = _load_catalog_table_permissions(fn)
    schema_name = str(row.get("schema_name") or "")
    return {
        "full_name": fn,
        "catalog_name": str(row.get("catalog_name") or ""),
        "schema_name": schema_name,
        "table_name": str(row.get("table_name") or ""),
        "description": desc,
        "steward_email": "" if row.get("steward_email") is None else str(row.get("steward_email")),
        "domain": schema_name.title() if schema_name else "",
        "dq_score": "" if row.get("dq_score") is None else str(row.get("dq_score")),
        "dq_status": "" if row.get("dq_status") is None else str(row.get("dq_status")),
        "table_type": "" if row.get("table_type") is None else str(row.get("table_type")),
        "select_principals": select_principals,
        "select_principal_count": len(select_principals),
        "browse_only_count": len(browse_principals),
    }


def _list_catalog_tables_data(search: Optional[str] = None) -> list[dict[str, Any]]:
    """Load catalog tables with SELECT-level Entra ID principals for Admin Console publishing."""
    from src.config import CATALOG_CACHE, SCHEMA_CACHE, is_demo_mode
    from src.db.queries import _base_run_query, _get_override_table_name
    from src.demo.data import _DEMO_TABLES

    needle = (search or "").strip().lower()
    if is_demo_mode():
        tables = [
            item
            for row in _DEMO_TABLES.to_dict("records")
            if (item := _build_catalog_table_summary(row, needle=needle, desc_field="table_description")) is not None
        ]
        return sorted(tables, key=lambda t: t["full_name"])

    sql = f"""
        SELECT DISTINCT
            m.full_name, m.catalog_name, m.schema_name, m.table_name,
            COALESCE(o.description, m.comment) AS description,
            COALESCE(o.steward_email, m.steward_email) AS steward_email,
            m.table_type,
            COALESCE(CAST(dq.dq_score AS VARCHAR), '') AS dq_score,
            COALESCE(dq.last_run_status, '') AS dq_status
        FROM {CATALOG_CACHE}.{SCHEMA_CACHE}.tables_metadata m
        LEFT JOIN {_get_override_table_name()} o ON m.full_name = o.table_full_name
        LEFT JOIN {CATALOG_CACHE}.{SCHEMA_CACHE}.data_quality_cache dq ON m.full_name = dq.table_full_name
        ORDER BY m.full_name
    """  # nosec B608
    df = _base_run_query(sql, {})
    if df is None or df.empty:
        return []
    return [
        item
        for row in df.to_dict("records")
        if (item := _build_catalog_table_summary(row, needle=needle, desc_field="description")) is not None
    ]


def _load_catalog_table_detail(catalog: str, schema: str, table: str) -> Optional[dict[str, Any]]:
    """Load table metadata, columns (with PII hints), and SELECT vs BROWSE-only principals."""
    from src.config import CATALOG_CACHE, SCHEMA_CACHE, is_demo_mode
    from src.db.queries import _base_run_query, _get_override_table_name
    from src.demo.data import _DEMO_COLUMNS, _DEMO_TABLES

    full_name = f"{catalog}.{schema}.{table}"
    if is_demo_mode():
        match = _DEMO_TABLES[_DEMO_TABLES["full_name"] == full_name]
        if match.empty:
            return None
        row = match.iloc[0].to_dict()
        cols_df = _DEMO_COLUMNS.get(full_name)
        cols = cols_df.to_dict("records") if cols_df is not None and not cols_df.empty else []
        desc_key = "table_description"
        col_desc_key = "comment"
    else:
        meta_sql = f"""
            SELECT m.full_name, m.catalog_name, m.schema_name, m.table_name,
                   COALESCE(o.description, m.comment) AS description,
                   COALESCE(o.steward_email, m.steward_email) AS steward_email,
                   m.table_type,
                   COALESCE(CAST(dq.dq_score AS VARCHAR), '') AS dq_score,
                   COALESCE(dq.last_run_status, '') AS dq_status
            FROM {CATALOG_CACHE}.{SCHEMA_CACHE}.tables_metadata m
            LEFT JOIN {_get_override_table_name()} o ON m.full_name = o.table_full_name
            LEFT JOIN {CATALOG_CACHE}.{SCHEMA_CACHE}.data_quality_cache dq ON m.full_name = dq.table_full_name
            WHERE m.full_name = %(fn)s
            LIMIT 1
        """  # nosec B608
        meta_df = _base_run_query(meta_sql, {"fn": full_name})
        if meta_df is None or meta_df.empty:
            return None
        row = meta_df.iloc[0].to_dict()
        col_sql = f"""
            SELECT column_name, data_type, comment AS description
            FROM {CATALOG_CACHE}.{SCHEMA_CACHE}.columns_metadata
            WHERE table_full_name = %(fn)s
            ORDER BY column_name
        """  # nosec B608
        cols_df = _base_run_query(col_sql, {"fn": full_name})
        cols = cols_df.to_dict("records") if cols_df is not None and not cols_df.empty else []
        desc_key = "description"
        col_desc_key = "description"

    select_principals, browse_principals = _load_catalog_table_permissions(full_name)
    formatted_cols = [
        {
            "column_name": str(c.get("column_name") or ""),
            "data_type": str(c.get("data_type") or ""),
            "description": "" if c.get(col_desc_key) is None else str(c.get(col_desc_key)),
            "pii_hint": _infer_column_pii_hint(str(c.get("column_name") or "")),
        }
        for c in cols
    ]
    return {
        "full_name": full_name,
        "catalog_name": catalog,
        "schema_name": schema,
        "table_name": table,
        "description": "" if row.get(desc_key) is None else str(row.get(desc_key)),
        "steward_email": "" if row.get("steward_email") is None else str(row.get("steward_email")),
        "domain": schema.title(),
        "dq_score": "" if row.get("dq_score") is None else str(row.get("dq_score")),
        "dq_status": "" if row.get("dq_status") is None else str(row.get("dq_status")),
        "table_type": "" if row.get("table_type") is None else str(row.get("table_type")),
        "columns": formatted_cols,
        "select_principals": select_principals,
        "browse_only_principals": browse_principals,
        "browse_only_count": len(browse_principals),
        "is_public": "SELECT_ALL_USERS" in select_principals,
    }


@router.get("/catalog/tables")
async def list_catalog_tables(
    response: Response,
    search: Optional[str] = Query(default=None, max_length=128),
    user: AuthenticatedUser = Depends(get_current_user),
    x_correlation_id: Optional[str] = Header(default=None, alias=CORRELATION_HEADER),
    env: str = Depends(require_target_environment(required=False)),
):
    """List catalog tables and their SELECT-level Entra ID principals for API publishing."""
    _require_roles(user, _READ_ROLES)
    _resolve_correlation_id(x_correlation_id, response)
    return _list_catalog_tables_data(search=search)


@router.get("/catalog/tables/{catalog}/{schema}/{table}/permissions")
async def get_catalog_table_permissions(
    catalog: str,
    schema: str,
    table: str,
    response: Response,
    user: AuthenticatedUser = Depends(get_current_user),
    x_correlation_id: Optional[str] = Header(default=None, alias=CORRELATION_HEADER),
    env: str = Depends(require_target_environment(required=False)),
):
    """Return table columns, PII hints, and strict SELECT-only Entra ID principals."""
    _require_roles(user, _READ_ROLES)
    _resolve_correlation_id(x_correlation_id, response)
    _validate_catalog_ident(catalog, "catalog")
    _validate_catalog_ident(schema, "schema")
    _validate_catalog_ident(table, "table")
    detail = _load_catalog_table_detail(catalog, schema, table)
    if detail is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Table '{catalog}.{schema}.{table}' not found in catalog.",
        )
    return detail


@router.post("/groups-cache/flush")
async def flush_groups_cache(
    response: Response,
    body: Optional[GroupsCacheFlushRequest] = None,
    user_oid: Optional[str] = Query(default=None),
    user: AuthenticatedUser = Depends(get_current_user),
    x_correlation_id: Optional[str] = Header(default=None, alias=CORRELATION_HEADER),
    env: str = Depends(require_target_environment(required=True)),
    idempotency_key: Optional[str] = Header(default=None, alias=IDEMPOTENCY_KEY_HEADER),
):
    """Flush cached Entra ID group memberships and bump the API/MCP cache epoch."""
    _require_roles(user, _OPERATOR_ROLES)
    cid = _resolve_correlation_id(x_correlation_id, response)

    target_oid = (body.user_oid if body and body.user_oid else user_oid) or None
    actor = user.email or user.oid
    action = f"groups_cache.flush:{target_oid or 'all'}"
    payload = {"user_oid": target_oid}
    guard = _get_idempotency_guard()
    executed = [False]

    def _do_flush() -> tuple[int, dict[str, Any]]:
        executed[0] = True
        cleared_entries = clear_groups_cache(target_oid)
        epoch = redis_cache.bump_cache_epoch()
        _record_admin_audit(
            correlation_id=cid,
            user=user,
            action="groups_cache.flush",
            resource=f"groups_cache:{target_oid or 'all'}",
            outcome="flushed",
            details={"cleared_entries": cleared_entries, "cache_epoch": epoch},
        )
        return status.HTTP_200_OK, {
            "status": "flushed",
            "cleared_entries": cleared_entries,
            "cache_epoch": epoch,
            "environment": env,
            "correlation_id": cid,
        }

    res = guard.execute(
        _do_flush,
        actor=actor,
        action=action,
        idempotency_key=idempotency_key,
        payload=payload,
    )
    if executed[0]:
        tenant_id = get_tenant_id()
        if tenant_id:
            try:
                redis_url = os.getenv("REDIS_URL", "").strip()
                allow_mem = env == "development" or "PYTEST_CURRENT_TEST" in os.environ
                client = get_redis_client(
                    redis_url or None,
                    allow_in_memory_fallback=allow_mem,
                    password=os.getenv("REDIS_PASSWORD") or None,
                    ssl_ca_certs=os.getenv("REDIS_TLS_CA_FILE") or None,
                )
                if client is not None and hasattr(client, "incr"):
                    flush_entra_groups_cache(client, tenant_id, oid=target_oid)
            except Exception as exc:
                logger.warning("Shared Entra groups flush failed: %s", exc)
        if target_oid:
            try:
                epoch = await redis_cache.get_cache_epoch()
                await redis_cache.delete(redis_cache.cache_key("api_groups", epoch, target_oid))
                await redis_cache.delete(redis_cache.cache_key("api_groups", target_oid))
            except Exception as exc:
                logger.warning("Targeted API groups cache delete failed for %s: %s", target_oid, exc)
    return res["body"]
