import logging
from pathlib import Path

from fastapi import APIRouter, HTTPException

from src.config import DUCKDB_PATH
from src.db.write_behind import get_write_behind_runtime, write_behind_active

logger = logging.getLogger(__name__)

router = APIRouter(tags=["meta"])


@router.get("/health/live")
async def liveness() -> dict:
    return {"status": "ok"}

@router.get("/health/ready")
def readiness() -> dict:
    if write_behind_active():
        try:
            runtime = get_write_behind_runtime()
            if runtime is None or not runtime.redis.ping():
                raise RuntimeError("Redis is unavailable.")
            if not DUCKDB_PATH or not Path(DUCKDB_PATH).is_file():
                raise RuntimeError("The catalog snapshot is unavailable.")
            if runtime.snapshot.snapshot_path is None and not runtime.reload_snapshot_if_present():
                raise RuntimeError("The user-data snapshot is unavailable.")
            runtime.snapshot.query("SELECT 1")
        except Exception as exc:
            logger.warning("Dictionary readiness check failed (%s).", type(exc).__name__)
            raise HTTPException(status_code=503, detail="Service not ready") from exc
    return {"status": "ok"}
