import logging

from fastapi import APIRouter, HTTPException

from src.db.duckdb_adapter import warm_search_catalog
from src.db.write_behind import get_write_behind_runtime, write_behind_active

logger = logging.getLogger(__name__)

router = APIRouter(tags=["meta"])


@router.get("/health/live")
async def liveness() -> dict:
    return {"status": "ok"}

@router.get("/health/ready")
def readiness() -> dict:
    try:
        uses_write_behind = write_behind_active()
        warm_search_catalog(required=uses_write_behind)
        if uses_write_behind:
            runtime = get_write_behind_runtime()
            if runtime is None or not runtime.redis.ping():
                raise RuntimeError("Redis is unavailable.")
            if runtime.snapshot.snapshot_path is None and not runtime.reload_snapshot_if_present():
                raise RuntimeError("The user-data snapshot is unavailable.")
            runtime.snapshot.query("SELECT 1")
    except Exception as exc:
        logger.warning("Dictionary readiness check failed (%s).", type(exc).__name__)
        raise HTTPException(status_code=503, detail="Service not ready") from exc
    return {"status": "ok"}
