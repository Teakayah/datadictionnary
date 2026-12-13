"""Async Redis cache with graceful degradation.

All public functions silently swallow Redis errors so a missing or
unavailable Redis instance never breaks the API or MCP server.
"""
from __future__ import annotations
import hashlib
import json
import logging
import os
from typing import Any, Optional

logger = logging.getLogger(__name__)

_client: Optional[Any] = None
_CACHE_EPOCH_KEY = "ddic:cache_epoch"
_local_cache_epoch: int = 0


def _redis_kwargs() -> dict[str, Any]:
    """Build optional auth/TLS kwargs from environment without breaking bare URLs."""
    kwargs: dict[str, Any] = {"decode_responses": True}
    password = os.getenv("REDIS_PASSWORD", "")
    if password:
        kwargs["password"] = password
    ca_file = os.getenv("REDIS_TLS_CA_FILE", "")
    if ca_file:
        kwargs["ssl_ca_certs"] = ca_file
    return kwargs


def _get_client() -> Optional[Any]:
    """Return an async Redis client, or None if REDIS_URL is unset / unavailable."""
    global _client
    if _client is not None:
        return _client
    url = os.getenv("REDIS_URL", "")
    if not url:
        return None
    try:
        import redis.asyncio as aioredis
        _client = aioredis.from_url(url, **_redis_kwargs())
        logger.info("Redis client initialised: %s", url.split("@")[-1])
    except Exception as exc:  # pragma: no cover
        logger.warning("Redis init failed (%s) — running without cache", exc)
        _client = None
    return _client


def normalize_groups(groups: Any) -> tuple[str, ...]:
    """Return a canonically sorted, deduplicated tuple of group strings."""
    return tuple(sorted({str(g) for g in (groups or ()) if g is not None}))


def bump_cache_epoch() -> int:
    """Increment the cache namespace version so stale API/MCP entries are bypassed."""
    global _local_cache_epoch
    _local_cache_epoch += 1
    url = os.getenv("REDIS_URL", "")
    if url:
        try:
            import redis as sync_redis
            kwargs = _redis_kwargs()
            kwargs["socket_connect_timeout"] = 1
            kwargs["socket_timeout"] = 1
            client = sync_redis.from_url(url, **kwargs)
            val = client.incr(_CACHE_EPOCH_KEY)
            try:
                client.close()
            except Exception:
                pass
            return int(val)
        except Exception as exc:
            logger.debug("Redis epoch INCR error: %s", exc)
    return _local_cache_epoch


async def get_cache_epoch() -> str:
    """Return the current cache namespace epoch string."""
    client = _get_client()
    remote_epoch = "0"
    if client is not None:
        try:
            val = await client.get(_CACHE_EPOCH_KEY)
            if val is not None:
                remote_epoch = str(val)
        except Exception as exc:
            logger.debug("Redis epoch GET error: %s", exc)
    return f"{remote_epoch}:{_local_cache_epoch}"


def cache_key(*parts: Any) -> str:
    """Stable, namespaced cache key derived from arbitrary args.

    WHY IT EXISTS:
    We generate cache keys by hashing the query parameters and the user groups.
    This ensures that cache hits are securely isolated by permission boundary.
    If a user searches for the same query as an admin, they will get a different
    cache hit containing only the subset of tables they are authorized to access,
    because the user groups array is part of the hash input.

    Args:
        *parts (Any): Arbitrary arguments to serialize and hash.

    Returns:
        str: A stable, namespaced cache key string.
    """
    raw = json.dumps(parts, sort_keys=True, default=str)
    digest = hashlib.sha256(raw.encode()).hexdigest()[:24]
    return f"ddic:{digest}"


async def get(key: str) -> Optional[Any]:
    """Return a cached value or None.

    Args:
        key (str): The cache key to retrieve.

    Returns:
        Optional[Any]: The deserialized cached value, or None if not found or on error.
    """
    client = _get_client()
    if client is None:
        return None
    try:
        value = await client.get(key)
        return json.loads(value) if value is not None else None
    except Exception as exc:
        logger.debug("Redis GET error: %s", exc)
        return None


async def set(key: str, value: Any, ttl: int = 300) -> None:
    """Store a value with a TTL in seconds.

    Args:
        key (str): The cache key to store.
        value (Any): The value to cache.
        ttl (int, optional): Time-to-live in seconds. Defaults to 300.
    """
    client = _get_client()
    if client is None:
        return
    try:
        await client.setex(key, ttl, json.dumps(value, default=str))
    except Exception as exc:
        logger.debug("Redis SET error: %s", exc)


async def delete(key: str) -> None:
    """Delete a key from the cache.

    Args:
        key (str): The cache key to delete.
    """
    client = _get_client()
    if client is None:
        return
    try:
        await client.delete(key)
    except Exception as exc:
        logger.debug("Redis DELETE error: %s", exc)


async def get_ranked_page(key: str, offset: int, limit: int) -> dict[str, Any] | None:
    """Fetch the total and a page of ranked records in a single Redis transaction."""
    client = _get_client()
    if client is None:
        return None
    try:
        async with client.pipeline() as pipe:
            pipe.lindex(key, 0)
            pipe.lrange(key, offset + 1, offset + limit)
            count, records = await pipe.execute()
        if count is not None:
            return {"total_count": int(count), "results": [json.loads(record) for record in records]}
    except Exception as exc:
        logger.debug("Redis ranked page error: %s", exc)
    return None


async def set_ranked_rows(key: str, rows: list[dict[str, Any]], ttl: int = 300) -> None:
    """Replace a ranking atomically. The first list element holds the total count."""
    client = _get_client()
    if client is None:
        return
    records = [json.dumps(row, default=str) for row in rows]
    if sum(len(record) for record in records) > 2 * 1024 * 1024:
        return
    try:
        async with client.pipeline() as pipe:
            pipe.delete(key)
            pipe.rpush(key, str(len(records)), *records)
            pipe.expire(key, ttl)
            await pipe.execute()
    except Exception as exc:
        logger.debug("Redis ranked rows write error: %s", exc)
