"""FastAPI application — REST API + MCP server for the Data Dictionary.

Start with:
    uvicorn src.api.main:app --host 0.0.0.0 --port 8080

Endpoints
---------
GET  /health/live                        liveness probe (no auth)
GET  /health/ready                       readiness probe (no auth)
GET  /api/v1/tables                      list authorized tables
GET  /api/v1/tables/{cat}/{schema}/{tbl} table columns + descriptions
GET  /api/v1/search?q=...               hybrid keyword search
GET  /api/v1/lineage/{cat}/{schema}/{tbl} lineage graph
POST /mcp                                MCP Streamable HTTP endpoint
GET  /docs                               OpenAPI UI
"""
from __future__ import annotations
import asyncio
import json
import logging
import os
from contextlib import asynccontextmanager

from fastapi import FastAPI
from platform_core.middleware import build_cors_origins, register_platform_middleware

from src.api.auth import _validate_auth_config, validate_token
from src.api.routers import admin, browser_auth, health, lineage, search, tables
from src.db.duckdb_adapter import warm_search_catalog
from src.db.write_behind import write_behind_active
from src.mcp_server.server import _current_user, mcp

# Ensure multi-worker / multi-pod API instances attach user_data in read-only mode by default.
os.environ.setdefault("DUCKDB_READ_ONLY", "true")

logger = logging.getLogger(__name__)


# ── Startup validation ────────────────────────────────────────────────────────

@asynccontextmanager
async def lifespan(app: FastAPI):
    _validate_auth_config()
    app.openapi()
    browser_auth.browser_auth()
    try:
        await asyncio.to_thread(warm_search_catalog, required=write_behind_active())
    except Exception as exc:
        # Keep probes available while a missing snapshot is being provisioned.
        logger.warning("Could not warm the Dictionary catalog (%s).", type(exc).__name__)
    yield


# ── CORS ─────────────────────────────────────────────────────────────────────
# Strict CORS origins via platform_core.middleware.build_cors_origins():
# explicit dev origins only in development, always [] outside development.
ALLOWED_ORIGINS: list[str] = build_cors_origins()


# ── FastAPI app ───────────────────────────────────────────────────────────────

app = FastAPI(
    title="Data Dictionary API",
    description=(
        "Permission-filtered REST API and MCP server for the Databricks "
        "Business Data Dictionary. All endpoints require a valid Microsoft "
        "Entra ID Bearer token."
    ),
    version="1.0.0",
    lifespan=lifespan,
    openapi_tags=[
        {"name": "meta", "description": "Health checks"},
        {"name": "tables", "description": "Table listings and column details"},
        {"name": "search", "description": "Full-text and hybrid search"},
        {"name": "lineage", "description": "Data lineage traversal"},
        {"name": "admin", "description": "Scoped administrative status, audit, and sync operations"},
    ],
)

register_platform_middleware(
    app,
    allowed_origins=ALLOWED_ORIGINS,
    allow_credentials=False,          # Bearer token in header, never cookies
    allow_methods=("GET", "POST", "OPTIONS"),
    allow_headers=(
        "Authorization",
        "Content-Type",
        "Accept",
        "X-Correlation-ID",
        "X-Target-Environment",
        "Idempotency-Key",
    ),
    expose_headers=("X-Correlation-ID",),
)

app.include_router(health.router)
app.include_router(browser_auth.router)
app.include_router(tables.router, prefix="/api/v1")
app.include_router(search.router, prefix="/api/v1")
app.include_router(lineage.router, prefix="/api/v1")
app.include_router(admin.router, prefix="/api/v1")


# ── MCP sub-app with auth middleware ──────────────────────────────────────────

class _MCPAuthMiddleware:
    """ASGI middleware that validates Bearer tokens before the MCP handler.

    This is intentionally independent of FastAPI's dependency injection so
    that test-time dependency_overrides cannot bypass MCP authentication.
    """

    def __init__(self, mcp_app) -> None:
        self._app = mcp_app

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] not in ("http", "websocket"):
            await self._app(scope, receive, send)
            return

        headers = {k.lower(): v for k, v in scope.get("headers", [])}
        auth = headers.get(b"authorization", b"").decode()

        if not auth.startswith("Bearer "):
            await self._reject(send, 401, "Authentication required")
            return

        try:
            user = await validate_token(auth[7:])
        except RuntimeError:
            # Server misconfiguration — do not leak details to caller.
            logger.error("MCP auth: server misconfiguration in validate_token")
            await self._reject(send, 500, "Authentication service misconfigured")
            return
        except ValueError as exc:
            logger.warning("MCP token rejected: %s", exc)
            await self._reject(send, 401, "Invalid or expired token")
            return

        token = _current_user.set(user)
        try:
            await self._app(scope, receive, send)
        finally:
            _current_user.reset(token)

    @staticmethod
    async def _reject(send, status: int, detail: str) -> None:
        body = json.dumps({"detail": detail}).encode()
        # Security headers are injected by _SecurityHeadersMiddleware (the outer
        # ASGI wrapper) — do not add them here to avoid duplicates.
        await send({
            "type": "http.response.start",
            "status": status,
            "headers": [
                (b"content-type", b"application/json"),
                (b"www-authenticate", b"Bearer"),
                (b"content-length", str(len(body)).encode()),
            ],
        })
        await send({"type": "http.response.body", "body": body})


mcp_asgi = mcp.streamable_http_app()
app.mount("/mcp", _MCPAuthMiddleware(mcp_asgi))
