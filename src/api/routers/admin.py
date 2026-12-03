"""Scoped Admin & Status API router implementing the Shared Cross-App Contract."""
from __future__ import annotations

import json
import logging
import os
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
from platform_core.config import get_environment
from platform_core.http_client import CORRELATION_HEADER, correlation_id_var
from platform_core.outbox import SnapshotOutOfDate, utc_now_iso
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
    cid = (x_correlation_id or "").strip() or correlation_id_var.get() or str(uuid.uuid4())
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

    service_status = "healthy"
    last_sync_at: Optional[str] = None
    last_failure: Optional[str] = None
    metrics: dict[str, Any] = {
        "pending_sync": 0,
        "failed_sync": 0,
    }

    from src.db.write_behind import get_write_behind_runtime, write_behind_active

    if write_behind_active():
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
    else:
        conn = _get_user_data_reader()
        if conn is not None:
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
                    cur.execute(
                        "SELECT status, COUNT(*) FROM user_data.pending_sync GROUP BY status"
                    )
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

    from src.db.write_behind import get_write_behind_runtime, write_behind_active

    if write_behind_active():
        try:
            rt = get_write_behind_runtime()
            if rt is not None:
                from platform_core.admin import AdminAuditStore

                store = AdminAuditStore(rt.outbox, db_manager=rt.snapshot)
                seen_ids = {e.get("event_id") for e in events}
                listed_events = []
                for attempt in range(2):
                    try:
                        listed_events = store.list_events(
                            correlation_id=correlation_id,
                            actor=actor,
                            action=action,
                            limit=limit,
                        )
                        break
                    except SnapshotOutOfDate:
                        if attempt == 0 and rt.reload_snapshot_if_present():
                            continue
                        raise
                for ev in listed_events:
                    dumped = ev.model_dump()
                    if dumped.get("event_id") not in seen_ids:
                        events.append(dumped)
                        seen_ids.add(dumped.get("event_id"))
                for row in rt.read_merged("audit_log"):
                    eid = str(row.get("event_id") or "")
                    if eid and eid not in seen_ids:
                        events.append(
                            AuditEvent(
                                event_id=eid,
                                correlation_id=eid,
                                service="data-dictionary",
                                environment=env,
                                actor_email=str(row.get("actor_email") or ""),
                                actor_role="steward",
                                action=str(row.get("event_type") or ""),
                                resource=str(row.get("object_name") or row.get("object_type") or ""),
                                outcome="recorded",
                                created_at=str(row.get("created_at") or ""),
                                details=sanitize_audit_details({"object_type": str(row.get("object_type") or "")}),
                            ).model_dump()
                        )
        except Exception as exc:
            logger.debug("Could not query write-behind audit events: %s", exc)
    else:
        conn = _get_user_data_reader()
        if conn is not None:
            try:
                with conn.cursor() as cur:
                    cur.execute(
                        "SELECT event_id, event_type, object_type, object_name, actor_email, created_at "
                        "FROM user_data.audit_log ORDER BY created_at DESC LIMIT %(lim)s",
                        {"lim": limit},
                    )
                    for eid, etype, otype, oname, actor_email, created_at in cur.fetchall() or []:
                        events.append(
                            AuditEvent(
                                event_id=str(eid),
                                correlation_id=str(eid),
                                service="data-dictionary",
                                environment=env,
                                actor_email=str(actor_email or ""),
                                actor_role="steward",
                                action=str(etype or ""),
                                resource=str(oname or otype or ""),
                                outcome="recorded",
                                created_at=str(created_at or ""),
                                details=sanitize_audit_details({"object_type": str(otype or "")}),
                            ).model_dump()
                        )
            except Exception as exc:
                logger.debug("Could not query audit_log table: %s", exc)

    if correlation_id:
        events = [e for e in events if e.get("correlation_id") == correlation_id]
    if actor:
        events = [e for e in events if (e.get("actor_email") or "").lower() == actor.lower()]
    if action:
        events = [e for e in events if e.get("action") == action]

    events.sort(key=lambda e: str(e.get("created_at") or ""), reverse=True)
    return events[:limit]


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
    if executed[0] and target_oid:
        await redis_cache.delete(redis_cache.cache_key("api_groups", target_oid))
    return res["body"]
