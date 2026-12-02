"""Entra ID JWT validation for the FastAPI / MCP layer.

Validates RS256-signed tokens from Microsoft Entra ID, extracts identity
claims and scoped admin roles, and resolves groups (including overage via
Microsoft Graph OAuth2 On-Behalf-Of / client credentials).
"""
from __future__ import annotations
import asyncio
import logging
import os
import time
import urllib.parse
from dataclasses import dataclass, field

import httpx
from jose import JWTError, jwt

from src.cache.redis_cache import cache_key, get as rcache_get, set as rcache_set
from src.config import CLIENT_ID, CLIENT_SECRET, TENANT_ID
from src.demo.personas import DEMO_PERSONAS

logger = logging.getLogger(__name__)

_JWKS_TTL = 3600
_MAX_GRAPH_PAGES = 50
_jwks_cache: dict = {}
_jwks_fetched_at: float = 0.0
_jwks_locks: dict[int, asyncio.Lock] = {}

JWKS_URL = f"https://login.microsoftonline.com/{TENANT_ID}/discovery/v2.0/keys"
ISSUER = f"https://login.microsoftonline.com/{TENANT_ID}/v2.0"

ADMIN_ROLES = frozenset({
    "operations_viewer",
    "service_operator",
    "brand_administrator",
    "access_approver",
    "admin",
})

_MOCK_ADMIN_TOKENS: dict[str, tuple[str, str]] = {
    "ops-viewer": ("operations_viewer", "Operations Viewer"),
    "service-operator": ("service_operator", "Service Operator"),
    "brand-admin": ("brand_administrator", "Brand Administrator"),
    "access-approver": ("access_approver", "Access Approver"),
}


def _get_jwks_lock() -> asyncio.Lock:
    """Return an asyncio.Lock bound to the currently running event loop."""
    loop = asyncio.get_running_loop()
    lid = id(loop)
    lock = _jwks_locks.get(lid)
    if lock is None:
        lock = asyncio.Lock()
        _jwks_locks[lid] = lock
    return lock


def _is_mock_auth() -> bool:
    return (
        os.getenv("ENABLE_MOCK_AUTH", "").lower() == "true"
        and os.getenv("ENVIRONMENT", "production") == "development"
    )


def _validate_auth_config() -> None:
    """Raise RuntimeError at startup if required auth env vars are not set.

    Called from the FastAPI lifespan so misconfiguration is caught before
    the first request, not silently during token validation.

    The critical failure mode we guard against: when CLIENT_ID and API_AUDIENCE
    are both unset, python-jose receives audience=None and skips the audience
    check entirely — any valid Entra ID token from any app would be accepted.

    Raises:
        RuntimeError: If neither CLIENT_ID nor API_AUDIENCE is set, or if TENANT_ID is missing.
    """
    if _is_mock_auth():
        logger.warning("Mock auth enabled — Entra ID validation is DISABLED. Development only.")
        return
    if not TENANT_ID:
        raise RuntimeError(
            "TENANT_ID env var must be set — required for Entra ID JWT issuer "
            "and JWKS endpoint construction"
        )
    audience = os.getenv("API_AUDIENCE") or CLIENT_ID
    if not audience:
        raise RuntimeError(
            "CLIENT_ID or API_AUDIENCE env var must be set. "
            "Without a configured audience, jwt.decode() skips the aud claim "
            "check and any Entra ID token would be accepted."
        )


@dataclass
class AuthenticatedUser:
    oid: str
    email: str
    name: str
    groups: list[str] = field(default_factory=list)
    roles: list[str] = field(default_factory=list)


def has_role(user: AuthenticatedUser, *required_roles: str) -> bool:
    """Return True if *user* holds ``admin`` (superset) or any of *required_roles*."""
    user_roles = set(getattr(user, "roles", ()) or ())
    if "admin" in user_roles:
        return True
    if not required_roles:
        return bool(user_roles)
    return bool(user_roles.intersection(required_roles))


def _extract_roles(claims: dict, groups: list[str]) -> list[str]:
    """Extract Entra app roles from JWT ``roles`` claim plus ``ADMIN_GROUPS``."""
    raw_roles = claims.get("roles")
    roles: list[str] = []
    if isinstance(raw_roles, (list, tuple, set)):
        roles = [str(r).strip() for r in raw_roles if isinstance(r, str) and r.strip()]
    elif isinstance(raw_roles, str) and raw_roles.strip():
        roles = [raw_roles.strip()]

    admin_groups = {
        g.strip() for g in os.getenv("ADMIN_GROUPS", "").split(",") if g.strip()
    }
    if admin_groups and admin_groups.intersection(groups) and "admin" not in roles:
        roles.append("admin")

    return list(dict.fromkeys(roles))


async def _get_jwks(force_refresh: bool = False) -> dict:
    """Fetch and cache Entra ID JWKS with an asyncio.Lock to prevent stampedes."""
    global _jwks_cache, _jwks_fetched_at
    now = time.monotonic()
    if not force_refresh and _jwks_cache and now - _jwks_fetched_at < _JWKS_TTL:
        return _jwks_cache

    async with _get_jwks_lock():
        now = time.monotonic()
        if not force_refresh and _jwks_cache and now - _jwks_fetched_at < _JWKS_TTL:
            return _jwks_cache
        async with httpx.AsyncClient(timeout=10) as client:
            resp = await client.get(JWKS_URL)
            resp.raise_for_status()
            _jwks_cache = resp.json()
            _jwks_fetched_at = time.monotonic()
            logger.debug("JWKS refreshed from Entra ID")
    return _jwks_cache


def _jwks_has_kid(jwks: dict, kid: str | None) -> bool:
    if not kid or not isinstance(jwks, dict):
        return True
    keys = jwks.get("keys")
    if not isinstance(keys, list):
        return False
    return any(isinstance(k, dict) and k.get("kid") == kid for k in keys)


async def validate_token(token: str) -> AuthenticatedUser:
    """Validate an Entra ID Bearer token and return the authenticated user.

    Audience defaults to CLIENT_ID; override with API_AUDIENCE env var when
    the API has its own app registration.

    In development with ENABLE_MOCK_AUTH=true, accepts sentinel tokens of the
    form "mock-<dept>" (e.g. "mock-finance") and scoped admin tokens
    ("mock-ops-viewer", "mock-service-operator", "mock-brand-admin",
    "mock-access-approver", "mock-admin"). Never active in production.

    Args:
        token (str): The JWT Bearer token extracted from the Authorization header.

    Returns:
        AuthenticatedUser: The resolved identity containing OID, email, name, groups, and roles.

    Raises:
        RuntimeError: server is misconfigured (TENANT_ID or audience missing).
                      Callers must convert this to HTTP 500, not 401.
        ValueError:   token is invalid (expired, wrong audience, bad signature).
                      Callers should return HTTP 401.
    """
    if _is_mock_auth() and token.startswith("mock-"):
        slug = token[5:]
        if slug in _MOCK_ADMIN_TOKENS:
            role_name, display_name = _MOCK_ADMIN_TOKENS[slug]
            return AuthenticatedUser(
                oid=f"mock-oid-{slug}",
                email=f"{slug}@research-org.ca",
                name=display_name,
                groups=["all_employees", "SELECT_ALL_USERS"],
                roles=[role_name],
            )
        persona = DEMO_PERSONAS.get(slug)
        if persona is None:
            raise ValueError("Unknown demo persona")
        roles = ["admin"] if slug == "admin" else []
        return AuthenticatedUser(
            oid=f"mock-oid-{slug}",
            email=persona["email"],
            name=persona["name"],
            groups=list(persona["groups"]),
            roles=roles,
        )

    # Re-read at call time so tests can monkeypatch the env.
    audience = os.getenv("API_AUDIENCE") or CLIENT_ID
    if not audience:
        raise RuntimeError(
            "Server misconfiguration: CLIENT_ID or API_AUDIENCE must be set"
        )
    if not TENANT_ID:
        raise RuntimeError("Server misconfiguration: TENANT_ID must be set")

    kid: str | None = None
    try:
        kid = jwt.get_unverified_header(token).get("kid")
    except JWTError:
        kid = None

    jwks = await _get_jwks()
    if kid and not _jwks_has_kid(jwks, kid):
        jwks = await _get_jwks(force_refresh=True)

    try:
        claims = jwt.decode(
            token,
            jwks,
            algorithms=["RS256"],
            audience=audience,
            issuer=ISSUER,
            options={"require_exp": True},
        )
    except JWTError as exc:
        logger.warning("JWT validation failed (possible attack or expiry): %s", exc)
        raise ValueError("Invalid token") from exc

    if os.getenv("PLATFORM_AUTH_ENABLED", "").lower() == "true":
        scope = os.getenv("PLATFORM_AUTH_API_SCOPE", "Dictionary.Access")
        if claims.get("tid") != TENANT_ID or scope not in str(claims.get("scp") or "").split():
            raise ValueError("Valid delegated Dictionary access token required")
    oid = claims.get("oid", "")
    email = (
        claims.get("preferred_username")
        or claims.get("email")
        or claims.get("upn", "")
    )
    name = claims.get("name", "")

    # Groups inline in token (< ~150 groups)
    groups: list[str] = claims.get("groups", [])

    # Overage: Entra omits the groups claim and signals via _claim_names
    if not groups and "groups" in claims.get("_claim_names", {}):
        groups = await _fetch_groups_graph(token, oid)

    roles = _extract_roles(claims, groups)
    return AuthenticatedUser(oid=oid, email=email, name=name, groups=groups, roles=roles)


async def _fetch_groups_graph(access_token: str, user_oid: str) -> list[str]:
    """Resolve group memberships via Microsoft Graph (groups overage path).

    Exchanges the API-audience JWT for a Microsoft Graph token via OAuth2
    On-Behalf-Of (or uses client_credentials when configured) — never passes
    an API-audience token directly to Graph. Follows ``@odata.nextLink``
    pagination with strict origin validation and fails closed without caching
    errors on any failure.
    """
    ck = cache_key("api_groups", user_oid) if user_oid else ""
    if ck:
        cached = await rcache_get(ck)
        if cached is not None:
            return cached

    tenant_id = TENANT_ID or os.getenv("TENANT_ID", "")
    client_id = os.getenv("CLIENT_ID") or CLIENT_ID or ""
    client_secret = os.getenv("CLIENT_SECRET") or CLIENT_SECRET or ""
    if not (tenant_id and client_id and client_secret):
        logger.warning(
            "Graph OBO/app credentials not configured for OID %s — failing closed.",
            user_oid or "<no oid>",
        )
        return []

    use_client_creds = os.getenv("GRAPH_USE_CLIENT_CREDENTIALS", "false").lower() == "true"
    if use_client_creds and not user_oid:
        logger.warning("Graph client_credentials overage path requires user_oid — failing closed.")
        return []

    token_url = f"https://login.microsoftonline.com/{tenant_id}/oauth2/v2.0/token"
    if use_client_creds:
        token_payload = {
            "grant_type": "client_credentials",
            "client_id": client_id,
            "client_secret": client_secret,
            "scope": "https://graph.microsoft.com/.default",
        }
        graph_url = (
            f"https://graph.microsoft.com/v1.0/users/"
            f"{urllib.parse.quote(user_oid, safe='')}/getMemberObjects"
        )
    else:
        token_payload = {
            "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
            "client_id": client_id,
            "client_secret": client_secret,
            "assertion": access_token,
            "scope": "https://graph.microsoft.com/.default",
            "requested_token_use": "on_behalf_of",
        }
        graph_url = "https://graph.microsoft.com/v1.0/me/getMemberObjects"

    try:
        async with httpx.AsyncClient(timeout=10) as client:
            token_resp = await client.post(token_url, data=token_payload)
            token_resp.raise_for_status()
            graph_token = token_resp.json().get("access_token", "")
            if not graph_token:
                raise ValueError("Token endpoint returned no access_token")

            headers = {"Authorization": f"Bearer {graph_token}"}
            resp = await client.post(
                graph_url,
                headers=headers,
                json={"securityEnabledOnly": True},
            )
            resp.raise_for_status()
            data = resp.json()
            groups: list[str] = list(data.get("value", []))
            next_url = data.get("@odata.nextLink") or ""

            seen_urls: set[str] = set()
            page_count = 0
            while next_url and next_url != "None":
                if not next_url.startswith("https://graph.microsoft.com/"):
                    logger.warning(
                        "Aborting Graph pagination due to untrusted @odata.nextLink for OID %s",
                        user_oid or "<no oid>",
                    )
                    break
                page_count += 1
                if page_count > _MAX_GRAPH_PAGES:
                    logger.error("Graph groups API exceeded %d pages, truncating.", _MAX_GRAPH_PAGES)
                    break
                if next_url in seen_urls:
                    logger.warning("Duplicate @odata.nextLink from Graph API — breaking loop.")
                    break
                seen_urls.add(next_url)

                page_resp = await client.get(next_url, headers=headers)
                page_resp.raise_for_status()
                page_data = page_resp.json()
                groups.extend(page_data.get("value", []))
                next_url = page_data.get("@odata.nextLink") or ""
    except Exception as exc:
        logger.warning("Graph API group fetch failed for OID %s: %s", user_oid or "<no oid>", exc)
        return []

    if ck:
        await rcache_set(ck, groups, ttl=3600)
    return groups
