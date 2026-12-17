from __future__ import annotations
import asyncio
from typing import Annotated


import pandas as pd
from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.responses import JSONResponse
from platform_core.performance import Operation, measure
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from src.api import queries
from src.api.auth import AuthenticatedUser
from src.api.deps import get_current_user
from src.api.models import ColumnInfo, TableDetail, TableSummary
from src.cache import redis_cache
from src.db.duckdb_adapter import CatalogUnavailableError

router = APIRouter(prefix="/tables", tags=["tables"])


def _clean_field(val: object) -> object:
    """Convert pandas NaN/NaT values to None for JSON/Pydantic compatibility."""
    if val is None:
        return None
    try:
        if pd.isna(val):
            return None
    except (TypeError, ValueError):
        pass
    return val


def _normalize_table_summary_row(row: dict) -> dict:
    """Normalize NaN/timestamp values and populate derived domain on a table row."""
    cleaned = {k: _clean_field(v) for k, v in row.items()}
    if cleaned.get("updated_at") is not None:
        cleaned["updated_at"] = str(cleaned["updated_at"])
    if not cleaned.get("domain"):
        schema_name = str(cleaned.get("schema_name") or "")
        cleaned["domain"] = schema_name.title() or None
    return cleaned


class TableAccessRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    names: list[Annotated[str, StringConstraints(min_length=1, max_length=1024)]] = Field(
        min_length=1, max_length=100
    )


@router.post("/authorized-names", response_model=list[str])
async def authorized_names(body: TableAccessRequest, user: AuthenticatedUser = Depends(get_current_user)):
    """Check visible links against current grants without the catalog response cache."""
    groups = redis_cache.normalize_groups(user.groups)
    names = tuple(dict.fromkeys(body.names))
    with measure(Operation.DICTIONARY_ACCESS) as sample:
        sample.items = len(names)
        try:
            allowed = await asyncio.to_thread(queries.authorized_names, groups, names)
        except CatalogUnavailableError as exc:
            raise HTTPException(status_code=503, detail="Catalog unavailable") from exc
        response = JSONResponse(content=allowed, headers={"Cache-Control": "no-store"})
        sample.response_bytes = len(response.body)
        return response


@router.get("", response_model=list[TableSummary])
async def list_tables(user: AuthenticatedUser = Depends(get_current_user)):
    """List all tables the caller is authorized to access."""
    groups = redis_cache.normalize_groups(user.groups)
    epoch = await redis_cache.get_cache_epoch()
    ck = redis_cache.cache_key("api_tables", epoch, groups)
    if (cached := await redis_cache.get(ck)) is not None:
        return JSONResponse(content=cached)

    df = await asyncio.to_thread(queries.get_authorized_tables, groups)
    result = (
        [TableSummary(**_normalize_table_summary_row(row)).model_dump() for row in df.to_dict(orient="records")]
        if df is not None and not df.empty
        else []
    )
    await redis_cache.set(ck, result, ttl=600)
    return JSONResponse(content=result)


@router.get("/{catalog}/{schema}/{table}", response_model=TableDetail)
async def get_table(
    catalog: str,
    schema: str,
    table: str,
    user: AuthenticatedUser = Depends(get_current_user),
):
    """Return column and table metadata for a specific table (404 if not found or access denied)."""
    full_name = f"{catalog}.{schema}.{table}"
    groups = redis_cache.normalize_groups(user.groups)
    epoch = await redis_cache.get_cache_epoch()
    ck = redis_cache.cache_key("api_table_detail", epoch, full_name, groups)
    if (cached := await redis_cache.get(ck)) is not None:
        return JSONResponse(content=cached)

    cols_df = await asyncio.to_thread(queries.get_table_details, full_name, groups)
    if cols_df is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Table '{full_name}' not found or access denied.",
        )

    meta = await asyncio.to_thread(queries.get_table_metadata, full_name, groups)
    if not isinstance(meta, dict):
        meta = {}

    columns = [
        ColumnInfo(
            column_name=row["column_name"],
            data_type=row["data_type"],
            description=_clean_field(row.get("description")),
        )
        for row in cols_df.to_dict(orient="records")
    ]
    result = TableDetail(
        full_name=full_name,
        description=_clean_field(meta.get("description")),
        steward_email=_clean_field(meta.get("steward_email")),
        domain=_clean_field(meta.get("domain")) or (schema.title() if schema else None),
        dq_score=_clean_field(meta.get("dq_score")),
        dq_status=_clean_field(meta.get("dq_status")),
        table_type=_clean_field(meta.get("table_type")),
        updated_at=(
            str(meta["updated_at"])
            if _clean_field(meta.get("updated_at")) is not None
            else None
        ),
        columns=columns,
    ).model_dump()
    await redis_cache.set(ck, result, ttl=600)
    return JSONResponse(content=result)
