from __future__ import annotations
import asyncio

from fastapi import APIRouter, Depends, HTTPException, Query
from platform_core.performance import Operation, measure

from src.api import queries
from src.api.auth import AuthenticatedUser
from src.api.deps import get_current_user
from src.api.models import DatasetSearchPage, SearchResult
from src.cache import redis_cache
from src.db.duckdb_adapter import CatalogUnavailableError
from src.db.queries import find_datasets

router = APIRouter(tags=["search"])
_MAX_CACHED_RANKED_ROWS = 5_000


@router.get("/search/datasets", response_model=DatasetSearchPage)
async def search_datasets(
    q: str = Query(..., min_length=1, max_length=200),
    offset: int = Query(0, ge=0),
    limit: int = Query(25, ge=1, le=100),
    user: AuthenticatedUser = Depends(get_current_user),
):
    """Page through ranked, permission-filtered datasets grouped by table."""
    query = q.strip().lower()
    groups = redis_cache.normalize_groups(user.groups)
    epoch = await redis_cache.get_cache_epoch()
    key = redis_cache.cache_key("api_dataset_search", epoch, query, groups, offset, limit)
    if (cached := await redis_cache.get(key)) is not None:
        return cached
    ranking_key = redis_cache.cache_key("api_dataset_ranking", epoch, query, groups)
    if (cached := await redis_cache.get_ranked_page(ranking_key, offset, limit)) is not None:
        return cached

    try:
        with measure(Operation.RANK) as sample:
            datasets = await asyncio.to_thread(find_datasets, query, groups)
            sample.failed = datasets is None
            sample.items = 0 if datasets is None else len(datasets)
    except CatalogUnavailableError as exc:
        raise HTTPException(status_code=503, detail="Catalog unavailable") from exc
    if datasets is None:
        raise HTTPException(status_code=503, detail="Catalog unavailable")
    cache_ranking = len(datasets) <= _MAX_CACHED_RANKED_ROWS
    selected = datasets if cache_ranking else datasets.iloc[offset:offset + limit]
    selected = selected.astype(object)
    page = selected.where(selected.notna(), None).to_dict(orient="records")
    if cache_ranking:
        await redis_cache.set_ranked_rows(ranking_key, page)
        page = page[offset:offset + limit]
    result = {
        "results": page,
        "total_count": len(datasets),
    }
    await redis_cache.set(key, result, ttl=300)
    return result


@router.get("/search", response_model=list[SearchResult])
async def search(
    q: str = Query(..., min_length=1, max_length=200, description="Free-text search query"),
    user: AuthenticatedUser = Depends(get_current_user),
):
    """Hybrid keyword search across tables, columns, and glossary terms."""
    groups = redis_cache.normalize_groups(user.groups)
    epoch = await redis_cache.get_cache_epoch()
    ck = redis_cache.cache_key("api_search", epoch, q, groups)
    if (cached := await redis_cache.get(ck)) is not None:
        return cached

    try:
        df = await asyncio.to_thread(queries.search_metadata, q, groups)
    except CatalogUnavailableError as exc:
        raise HTTPException(status_code=503, detail="Catalog unavailable") from exc
    result = df.to_dict(orient="records") if df is not None and not df.empty else []
    await redis_cache.set(ck, result, ttl=300)
    return result
