"""Scoped Admin & Status API router implementing the Shared Cross-App Contract."""
from __future__ import annotations

import json
import logging
import os
import uuid
from datetime import datetime, timezone
from typing import Any, Optional

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Response, status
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
    "admin",
)
_OPERATOR_ROLES = ("service_operator", "admin")

# In-memory fallback stores for environments without Redis/Postgres (e.g. demo / unit tests).
_ADMIN_AUDIT_EVENTS: list[dict[str, Any]] = []
_IDEMPOTENCY_CACHE: dict[tuple[str, str, str], dict[str, Any]] = {}
_MAX_IN_MEMORY_EVENTS = 500
_MAX_IDEMPOTENCY_ENTRIES = 500


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _current_environment() -> str:
    return os.getenv("ENVIRONMENT", "development").strip() or "development"


def _resolve_correlation_id(x_correlation_id: Optional[str], response: Response) -> str:
    cid = (x_correlation_id or "").strip() or str(uuid.uuid4())
    response.headers["X-Correlation-ID"] = cid
    return cid


def _check_target_environment(
    x_target_environment: Optional[str],
    *,
    required: bool,
) -> str:
    current_env = _current_environment()
    target = (x_target_environment or "").strip()
    if required and not target:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="X-Target-Environment header is required for mutating admin actions.",
        )
    if target and target.lower() != current_env.lower():
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Target environment '{target}' does not match service environment '{current_env}'.",
        )
    return current_env


def _require_roles(user: AuthenticatedUser, roles: tuple[str, ...]) -> None:
    if not has_role(user, *roles):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Insufficient role permissions for this admin endpoint.",
        )


def _actor_role_label(user: AuthenticatedUser) -> str:
    roles = getattr(user, "roles", None) or []
    return str(roles[0]) if roles else "none"


async def _get_idempotent_result(
    idempotency_key: Optional[str],
    actor: str,
    action: str,
) -> Optional[dict[str, Any]]:
    if not idempotency_key:
        return None
    cache_tuple = (idempotency_key, actor, action)
    if cache_tuple in _IDEMPOTENCY_CACHE:
        return _IDEMPOTENCY_CACHE[cache_tuple]
    rk = redis_cache.cache_key("admin_idempotency", idempotency_key, actor, action)
    return await redis_cache.get(rk)


async def _store_idempotent_result(
    idempotency_key: Optional[str],
    actor: str,
    action: str,
    payload: dict[str, Any],
) -> None:
    if not idempotency_key:
        return
    if len(_IDEMPOTENCY_CACHE) >= _MAX_IDEMPOTENCY_ENTRIES:
        _IDEMPOTENCY_CACHE.pop(next(iter(_IDEMPOTENCY_CACHE)))
    _IDEMPOTENCY_CACHE[(idempotency_key, actor, action)] = payload
    rk = redis_cache.cache_key("admin_idempotency", idempotency_key, actor, action)
    await redis_cache.set(rk, payload, ttl=3600)


def _sanitize_details(details: dict[str, Any] | None) -> dict[str, Any]:
    """Strip any secret-looking keys so tokens/credentials/row values are never exposed."""
    if not details:
        return {}
    blocked = ("token", "secret", "password", "credential", "authorization", "rows", "row_values")
    return {
        k: v
        for k, v in details.items()
        if not any(b in k.lower() for b in blocked)
    }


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
    safe_details = _sanitize_details(details)
    event = {
        "event_id": str(uuid.uuid4()),
        "correlation_id": correlation_id,
        "service": "data-dictionary",
        "environment": env,
        "actor_email": user.email or user.oid,
        "actor_role": _actor_role_label(user),
        "action": action,
        "resource": resource,
        "outcome": outcome,
        "created_at": _now_iso(),
        "details": safe_details,
    }
    _ADMIN_AUDIT_EVENTS.append(event)
    if len(_ADMIN_AUDIT_EVENTS) > _MAX_IN_MEMORY_EVENTS:
        del _ADMIN_AUDIT_EVENTS[: len(_ADMIN_AUDIT_EVENTS) - _MAX_IN_MEMORY_EVENTS]

    # Best-effort persistence to Postgres user_data if enabled
    try:
        from src.db.postgres_adapter import is_postgres_backend, get_postgres_adapter
        if is_postgres_backend():
            adapter = get_postgres_adapter()
            with adapter.cursor() as cur:
                cur.execute_write(
                    """
                    INSERT INTO user_data.admin_audit_events (
                        event_id, correlation_id, service, environment,
                        actor_email, actor_role, action, resource, outcome,
                        created_at, details_json
                    ) VALUES (
                        %(event_id)s, %(correlation_id)s, %(service)s, %(environment)s,
                        %(actor_email)s, %(actor_role)s, %(action)s, %(resource)s, %(outcome)s,
                        CURRENT_TIMESTAMP, %(details_json)s
                    )
                    """,
                    {
                        **event,
                        "details_json": json.dumps(safe_details, default=str),
                    },
                )
    except Exception as exc:
        logger.debug("Admin audit Postgres persist skipped: %s", exc)

    return event


def _get_user_data_reader():
    """Return a user_data connection when available, else None."""
    try:
        from src.db.postgres_adapter import is_postgres_backend, get_postgres_adapter
        if is_postgres_backend():
            return get_postgres_adapter()
    except Exception:
        pass
    try:
        from src.db.duckdb_adapter import _duckdb_available, _DuckDBConn
        from src.config import DUCKDB_PATH
        if _duckdb_available():
            return _DuckDBConn(DUCKDB_PATH)
    except Exception:
        pass
    return None


def _get_user_data_writer():
    """Return a writable user_data connection when available, else None."""
    try:
        from src.db.postgres_adapter import is_postgres_backend, get_postgres_adapter
        if is_postgres_backend():
            return get_postgres_adapter()
    except Exception:
        pass
    try:
        from src.db.duckdb_adapter import _duckdb_available, _DuckDBConn
        from src.config import DUCKDB_PATH
        if _duckdb_available() and os.getenv("DUCKDB_READ_ONLY", "false").lower() not in ("1", "true", "yes"):
            return _DuckDBConn(DUCKDB_PATH, read_only=False)
    except Exception:
        pass
    return None


class AdminStatusResponse(BaseModel):
    service: str = "data-dictionary"
    environment: str
    version: str = "1.0.0"
    git_sha: str = "unknown"
    status: str
    checked_at: str
    last_successful_sync_at: Optional[str] = None
    last_failure: Optional[str] = None
    metrics: dict[str, Any] = Field(default_factory=dict)
    diagnostics_url: str = "/health/ready"


class AdminAuditEntry(BaseModel):
    event_id: str
    correlation_id: str
    service: str
    environment: str
    actor_email: str
    actor_role: str
    action: str
    resource: str
    outcome: str
    created_at: str
    details: dict[str, Any] = Field(default_factory=dict)


class SyncTriggerRequest(BaseModel):
    scope: str = Field(default="full", max_length=64)


class GroupsCacheFlushRequest(BaseModel):
    user_oid: Optional[str] = Field(default=None, max_length=128)


@router.get("/status", response_model=AdminStatusResponse)
async def admin_status(
    response: Response,
    user: AuthenticatedUser = Depends(get_current_user),
    x_correlation_id: Optional[str] = Header(default=None, alias="X-Correlation-ID"),
    x_target_environment: Optional[str] = Header(default=None, alias="X-Target-Environment"),
):
    """Return standardized service status, sync freshness, and operational metrics."""
    _require_roles(user, _READ_ROLES)
    _resolve_correlation_id(x_correlation_id, response)
    env = _check_target_environment(x_target_environment, required=False)

    service_status = "healthy"
    last_sync_at: Optional[str] = None
    last_failure: Optional[str] = None
    metrics: dict[str, Any] = {
        "pending_sync": 0,
        "failed_sync": 0,
    }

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
    x_correlation_id: Optional[str] = Header(default=None, alias="X-Correlation-ID"),
    x_target_environment: Optional[str] = Header(default=None, alias="X-Target-Environment"),
):
    """Return filtered audit events without exposing table row values or credentials."""
    _require_roles(user, _READ_ROLES)
    _resolve_correlation_id(x_correlation_id, response)
    env = _check_target_environment(x_target_environment, required=False)

    events: list[dict[str, Any]] = list(_ADMIN_AUDIT_EVENTS)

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
                    events.append({
                        "event_id": str(eid),
                        "correlation_id": str(eid),
                        "service": "data-dictionary",
                        "environment": env,
                        "actor_email": str(actor_email or ""),
                        "actor_role": "steward",
                        "action": str(etype or ""),
                        "resource": str(oname or otype or ""),
                        "outcome": "recorded",
                        "created_at": str(created_at or ""),
                        "details": {"object_type": str(otype or "")},
                    })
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
    x_correlation_id: Optional[str] = Header(default=None, alias="X-Correlation-ID"),
    x_target_environment: Optional[str] = Header(default=None, alias="X-Target-Environment"),
    idempotency_key: Optional[str] = Header(default=None, alias="Idempotency-Key"),
):
    """Trigger an approved metadata sync job."""
    _require_roles(user, _OPERATOR_ROLES)
    cid = _resolve_correlation_id(x_correlation_id, response)
    env = _check_target_environment(x_target_environment, required=True)

    actor = user.email or user.oid
    action = "sync.trigger"
    if cached := await _get_idempotent_result(idempotency_key, actor, action):
        return cached

    job_id = str(uuid.uuid4())
    scope = body.scope if body else "full"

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
    result = {
        "status": "accepted",
        "job_id": job_id,
        "scope": scope,
        "environment": env,
        "correlation_id": cid,
    }
    await _store_idempotent_result(idempotency_key, actor, action, result)
    return result


@router.post("/sync/retry/{job_id}")
async def retry_sync_job(
    job_id: str,
    response: Response,
    user: AuthenticatedUser = Depends(get_current_user),
    x_correlation_id: Optional[str] = Header(default=None, alias="X-Correlation-ID"),
    x_target_environment: Optional[str] = Header(default=None, alias="X-Target-Environment"),
    idempotency_key: Optional[str] = Header(default=None, alias="Idempotency-Key"),
):
    """Retry a failed sync job in pending_sync."""
    _require_roles(user, _OPERATOR_ROLES)
    cid = _resolve_correlation_id(x_correlation_id, response)
    env = _check_target_environment(x_target_environment, required=True)

    actor = user.email or user.oid
    action = f"sync.retry:{job_id}"
    if cached := await _get_idempotent_result(idempotency_key, actor, action):
        return cached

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
    result = {
        "status": "retried",
        "job_id": job_id,
        "environment": env,
        "correlation_id": cid,
    }
    await _store_idempotent_result(idempotency_key, actor, action, result)
    return result


@router.post("/groups-cache/flush")
async def flush_groups_cache(
    response: Response,
    body: Optional[GroupsCacheFlushRequest] = None,
    user_oid: Optional[str] = Query(default=None),
    user: AuthenticatedUser = Depends(get_current_user),
    x_correlation_id: Optional[str] = Header(default=None, alias="X-Correlation-ID"),
    x_target_environment: Optional[str] = Header(default=None, alias="X-Target-Environment"),
    idempotency_key: Optional[str] = Header(default=None, alias="Idempotency-Key"),
):
    """Flush cached Entra ID group memberships and bump the API/MCP cache epoch."""
    _require_roles(user, _OPERATOR_ROLES)
    cid = _resolve_correlation_id(x_correlation_id, response)
    env = _check_target_environment(x_target_environment, required=True)

    target_oid = (body.user_oid if body and body.user_oid else user_oid) or None
    actor = user.email or user.oid
    action = f"groups_cache.flush:{target_oid or 'all'}"
    if cached := await _get_idempotent_result(idempotency_key, actor, action):
        return cached

    cleared_entries = clear_groups_cache(target_oid)
    if target_oid:
        await redis_cache.delete(redis_cache.cache_key("api_groups", target_oid))
    epoch = redis_cache.bump_cache_epoch()

    _record_admin_audit(
        correlation_id=cid,
        user=user,
        action="groups_cache.flush",
        resource=f"groups_cache:{target_oid or 'all'}",
        outcome="flushed",
        details={"cleared_entries": cleared_entries, "cache_epoch": epoch},
    )
    result = {
        "status": "flushed",
        "cleared_entries": cleared_entries,
        "cache_epoch": epoch,
        "environment": env,
        "correlation_id": cid,
    }
    await _store_idempotent_result(idempotency_key, actor, action, result)
    return result
