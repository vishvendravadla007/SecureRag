"""FastAPI application factory.

Routes are mounted twice:

* ``/api/v1/...`` — the canonical, documented prefix (spec)
* ``/...``        — compatibility alias so the existing Next.js frontend
                    (which calls root-relative paths) works unchanged

The alias is hidden from the OpenAPI schema to keep /docs clean.
"""

from __future__ import annotations

import asyncio
import logging
import secrets
from contextlib import asynccontextmanager, suppress

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy import text

from app.api import api_router
from app.core.config import Settings, get_settings
from app.core.exceptions import install_exception_handlers
from app.core.logging import configure_logging
from app.db.database import create_engine_and_factory
from app.middleware.request_context import RequestContextMiddleware
from app.services.rag import build_vector_store
from app.services.rag.llm import LLMHttpClientManager
from app.services.rate_limit import LoginRateLimiter
from app.services.rele_cache import ReleCacheService
from app.services.rele_worker import run_outbox_worker_loop
from app.services.storage import build_storage

logger = logging.getLogger("securerag.app")

OPENAPI_TAGS = [
    {"name": "Authentication", "description": "Register, login, refresh and session endpoints."},
    {"name": "Tenants", "description": "Organizations (tenants) and switching between them."},
    {"name": "Users", "description": "Member directory, invitations, roles and status."},
    {
        "name": "Documents",
        "description": "Tenant-scoped document metadata, filters and permissions.",
    },
    {"name": "Collections", "description": "Tenant-scoped knowledge collections."},
    {"name": "Chat", "description": "Conversations and messages."},
    {"name": "Audit", "description": "Audit trail (ADMIN+)."},
    {"name": "API Keys", "description": "Programmatic credentials (hashes only)."},
    {"name": "Usage", "description": "Dashboard, usage and activity analytics."},
    {"name": "Settings", "description": "Per-tenant settings screens (frontend contract)."},
    {"name": "Search", "description": "Global search across the organization."},
    {"name": "RELE", "description": "Revocable Evidence Lineage Engine & outbox management."},
    {"name": "KBPDE", "description": "Knowledge Base Poisoning Detection and Defense Engine."},
    {"name": "CLEVE", "description": "Claim-Level Evidence Verification Engine."},
    {"name": "DDVE", "description": "Distributed Data Deletion Verification Engine."},
    {"name": "CTILD", "description": "Cross-Tenant Information Leakage Detection and Prevention."},
    {"name": "Health", "description": "Liveness and readiness probes."},
]

DESCRIPTION = """
SecureRAG backend API.

**Multi-tenancy invariant:** a user belonging to Tenant A must never be able to
access Tenant B's resources. Tenant context is derived server-side from the
authenticated principal's memberships — never from client-supplied ids.
"""


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()

    if not settings.jwt_secret_key:
        if settings.is_production:
            raise RuntimeError(
                "JWT_SECRET_KEY must be set when APP_ENV=production. "
                "Generate one with: python -c \"import secrets; print(secrets.token_urlsafe(48))\""
            )
        settings.jwt_secret_key = secrets.token_urlsafe(48)
        logger.warning(
            "JWT_SECRET_KEY is not set — using an ephemeral development secret. "
            "Tokens will not survive a restart."
        )

    if settings.is_production and not settings.cookie_secure:
        logger.warning(
            "COOKIE_SECURE is false while APP_ENV=production; session cookies "
            "will be sent over plain HTTP. Set COOKIE_SECURE=true behind HTTPS."
        )

    configure_logging(settings)

    engine, session_factory = create_engine_and_factory(
        settings.database_url, echo=settings.debug
    )

    @asynccontextmanager
    async def lifespan(application: FastAPI):
        worker_task = None
        if settings.app_env != "test":
            worker_task = asyncio.create_task(
                run_outbox_worker_loop(
                    session_factory=application.state.session_factory,
                    vector_store=application.state.vector_store,
                    cache=application.state.rele_cache,
                    settings=settings,
                    storage=application.state.storage,
                    poll_interval_seconds=5.0,
                )
            )
        try:
            yield
        finally:
            if worker_task is not None:
                worker_task.cancel()
                with suppress(asyncio.CancelledError):
                    await worker_task
            llm_client = getattr(application.state, "llm_http_client", None)
            if llm_client is not None:
                await llm_client.aclose()
            rele_cache = getattr(application.state, "rele_cache", None)
            if rele_cache is not None and hasattr(rele_cache, "aclose"):
                await rele_cache.aclose()

    app = FastAPI(
        title=settings.project_name,
        version="1.0.0",
        description=DESCRIPTION,
        openapi_tags=OPENAPI_TAGS,
        docs_url="/docs",
        redoc_url="/redoc",
        openapi_url="/openapi.json",
        lifespan=lifespan,
    )
    app.state.settings = settings
    app.state.engine = engine
    app.state.session_factory = session_factory
    app.state.rate_limiter = LoginRateLimiter(settings)
    app.state.rele_cache = ReleCacheService(settings)
    app.state.llm_http_client = LLMHttpClientManager(
        read_timeout_seconds=settings.llm_timeout_seconds
    )
    # one vector store per app instance (per-tenant isolation is enforced in
    # the store itself, never by client input) — never raises at startup
    app.state.vector_store = build_vector_store(settings)
    # private document bytes: local by default, optional S3-compatible backend
    app.state.storage = build_storage(settings)

    install_exception_handlers(app)

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins_list,
        allow_credentials=True,  # cookies; never allow "*" with credentials
        allow_methods=["*"],
        allow_headers=["*"],
        expose_headers=["X-Total-Count", "X-Request-ID"],
    )
    app.add_middleware(RequestContextMiddleware)

    # ------------------------------------------------------------------ health
    @app.get("/health", tags=["Health"], summary="Liveness probe")
    async def health() -> dict:
        return {"status": "ok"}

    @app.get("/health/ready", tags=["Health"], summary="Readiness probe")
    async def ready() -> JSONResponse:
        checks: dict[str, str] = {
            "database": "ok",
            "redis": "disabled",
            "qdrant": "disabled",
        }
        try:
            async with engine.connect() as conn:
                await conn.execute(text("SELECT 1"))
        except Exception:  # noqa: BLE001 - readiness must never crash
            logger.exception("Database readiness check failed")
            checks["database"] = "error"

        if settings.redis_url:
            checks["redis"] = "ok"
            try:
                import redis.asyncio as aioredis

                client = aioredis.from_url(settings.redis_url, decode_responses=True)
                try:
                    await client.ping()
                finally:
                    await client.aclose()
            except Exception:  # noqa: BLE001
                logger.warning("Redis readiness check failed")
                checks["redis"] = "error"

        if settings.qdrant_url:
            checks["qdrant"] = "ok"
            try:
                await asyncio.to_thread(app.state.vector_store.check_health)
            except Exception as exc:  # noqa: BLE001 - readiness must never crash
                status_code = getattr(exc, "status_code", None)
                if status_code is not None:
                    logger.warning(
                        "Qdrant readiness check failed (%s, HTTP %s)",
                        type(exc).__name__,
                        status_code,
                    )
                else:
                    logger.warning("Qdrant readiness check failed (%s)", type(exc).__name__)
                checks["qdrant"] = "error"

        healthy = checks["database"] == "ok" and checks["qdrant"] != "error"
        return JSONResponse(
            status_code=200 if healthy else 503,
            content={"status": "ready" if healthy else "degraded", "checks": checks},
        )

    # ------------------------------------------------------------------- routes
    app.include_router(api_router, prefix=settings.api_v1_prefix)
    app.include_router(api_router, prefix="", include_in_schema=False)  # frontend alias

    return app


app = create_app()
