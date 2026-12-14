"""Entra ID JWT validation for the FastAPI / MCP layer.

Validates RS256-signed tokens from Microsoft Entra ID via PyJWT
(``platform_core.auth.EntraJWTValidator``), extracts identity claims and
scoped admin roles, and resolves groups (including overage via Microsoft
Graph OAuth2 On-Behalf-Of / client credentials).
"""
from __future__ import annotations
import logging
import os
import urllib.parse
from dataclasses import dataclass, field

from platform_core.auth import (
    GRAPH_URL_PREFIX,
    MAX_GRAPH_PAGES,
    ROLES,
    AuthError,
    AuthorizationError,
    EntraJWTValidator,
    IdentityProviderUnavailable,
)
from platform_core.config import is_mock_auth_enabled
from platform_core.http_client import create_async_client

from src.cache.redis_cache import (
    cache_key,
    get as rcache_get,
    get_cache_epoch,
    set as rcache_set,
)
from src.config import CLIENT_ID, CLIENT_SECRET, TENANT_ID
from src.demo.personas import DEMO_PERSONAS

logger = logging.getLogger(__name__)

_JWKS_TTL = 3600
_MAX_GRAPH_PAGES = MAX_GRAPH_PAGES
_VALIDATORS: dict[tuple[str, str, str], EntraJWTValidator] = {}

JWKS_URL = f"https://login.microsoftonline.com/{TENANT_ID}/discovery/v2.0/keys"
ISSUER = f"https://login.microsoftonline.com/{TENANT_ID}/v2.0"

ADMIN_ROLES = ROLES

_MOCK_ADMIN_TOKENS: dict[str, tuple[str, str]] = {
    "ops-viewer": ("operations_viewer", "Operations Viewer"),
    "service-operator": ("service_operator", "Service Operator"),
    "brand-admin": ("brand_administrator", "Brand Administrator"),
    "access-approver": ("access_approver", "Access Approver"),
    "api-steward": ("api_steward", "API Steward"),
}


def reset_jwks_cache() -> None:
    """Clear cached EntraJWTValidator instances and their JWKS caches."""
    _VALIDATORS.clear()


def _is_mock_auth() -> bool:
    return is_mock_auth_enabled()


def _validate_auth_config() -> None:
    """Raise RuntimeError at startup if required auth env vars are not set.

    Called from the FastAPI lifespan so misconfiguration is caught before
    the first request, not silently during token validation.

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
    sub: str = ""
    tenant_id: str = ""
    scopes: list[str] = field(default_factory=list)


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


def _get_validator(tenant_id: str, audience: str) -> EntraJWTValidator:
    """Return a cached ``EntraJWTValidator`` for ``(tenant_id, audience)``."""
    jwks_uri = f"https://login.microsoftonline.com/{tenant_id}/discovery/v2.0/keys"
    if JWKS_URL and tenant_id == (TENANT_ID or ""):
        jwks_uri = JWKS_URL
    key = (tenant_id, audience, jwks_uri)
    validator = _VALIDATORS.get(key)
    if validator is None:
        validator = EntraJWTValidator(
            tenant_id=tenant_id,
            allowed_audiences=(audience,),
            client_id=os.getenv("CLIENT_ID") or CLIENT_ID or "",
            client_secret=os.getenv("CLIENT_SECRET") or CLIENT_SECRET or "",
            jwks_uri=jwks_uri,
            jwks_cache_ttl_seconds=_JWKS_TTL,
        )
        _VALIDATORS[key] = validator
    return validator


async def validate_token(token: str) -> AuthenticatedUser:
    """Validate an Entra ID Bearer token and return the authenticated user.

    Delegates RS256 JWKS signature, issuer, audience, expiry, and tenant
    verification to ``platform_core.auth.EntraJWTValidator`` (PyJWT).

    In development with ENABLE_MOCK_AUTH=true, accepts sentinel tokens of the
    form "mock-<dept>" (e.g. "mock-finance") and scoped admin tokens
    ("mock-ops-viewer", "mock-service-operator", "mock-brand-admin",
    "mock-access-approver", "mock-admin"). Never active in production.

    Raises:
        RuntimeError: server is misconfigured (TENANT_ID or audience missing).
        ValueError:   token is invalid (expired, wrong audience, bad signature).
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
    tenant_id = TENANT_ID

    validator = _get_validator(tenant_id, audience)
    try:
        claims = await validator.decode_access_token(token)
    except IdentityProviderUnavailable:
        raise
    except (AuthError, AuthorizationError) as exc:
        logger.warning("JWT validation failed (possible attack or expiry): %s", exc)
        raise ValueError(f"Invalid token: {exc}") from exc

    if claims.get("nonce"):
        raise ValueError("OIDC ID tokens are not accepted as API access tokens")

    if os.getenv("PLATFORM_AUTH_ENABLED", "").lower() == "true":
        scope = os.getenv("PLATFORM_AUTH_API_SCOPE", "Dictionary.Access")
        if claims.get("tid") != tenant_id or scope not in str(claims.get("scp") or "").split():
            raise ValueError("Valid delegated Dictionary access token required")

    oid = str(claims.get("oid") or claims.get("sub") or "")
    email = str(
        claims.get("preferred_username")
        or claims.get("email")
        or claims.get("upn")
        or ""
    )
    name = str(claims.get("name") or "")
    scopes = [s for s in str(claims.get("scp") or "").split() if s]

    # Groups inline in token (< ~150 groups)
    groups: list[str] = list(claims.get("groups") or [])

    # Overage: Entra omits the groups claim and signals via _claim_names or hasgroups
    if not groups and (
        "groups" in (claims.get("_claim_names") or {})
        or bool(claims.get("hasgroups"))
    ):
        groups = await _fetch_groups_graph(token, oid)

    roles = _extract_roles(claims, groups)
    return AuthenticatedUser(
        oid=oid,
        email=email,
        name=name,
        groups=groups,
        roles=roles,
        sub=str(claims.get("sub") or oid),
        tenant_id=str(claims.get("tid") or tenant_id),
        scopes=scopes,
    )


async def _fetch_groups_graph(access_token: str, user_oid: str) -> list[str]:
    """Resolve group memberships via Microsoft Graph (groups overage path).

    Exchanges the API-audience JWT for a Microsoft Graph token via OAuth2
    On-Behalf-Of (or uses client_credentials when configured) — never passes
    an API-audience token directly to Graph. Follows ``@odata.nextLink``
    pagination with strict origin validation and fails closed without caching
    errors on any failure.
    """
    epoch = await get_cache_epoch()
    ck = cache_key("api_groups", epoch, user_oid) if user_oid else ""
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
            "scope": f"{GRAPH_URL_PREFIX}.default",
        }
        graph_url = (
            f"{GRAPH_URL_PREFIX}v1.0/users/"
            f"{urllib.parse.quote(user_oid, safe='')}/getMemberObjects"
        )
    else:
        token_payload = {
            "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
            "client_id": client_id,
            "client_secret": client_secret,
            "assertion": access_token,
            "scope": f"{GRAPH_URL_PREFIX}.default",
            "requested_token_use": "on_behalf_of",
        }
        graph_url = f"{GRAPH_URL_PREFIX}v1.0/me/getMemberObjects"

    try:
        async with create_async_client(timeout=10.0) as client:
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
                if not next_url.startswith(GRAPH_URL_PREFIX):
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
