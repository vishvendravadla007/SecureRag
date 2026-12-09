"""CTILD Cross-Tenant Information Leakage Detection and Prevention endpoints."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Query

from app.core.dependencies import (
    AppSettings,
    CurrentTenant,
    CurrentUser,
    DbSession,
    ReleCacheDep,
    require_permission,
)
from app.schemas.ctild import IsolationOverviewOut, IsolationSelfCheckOut
from app.services.ctild_service import CtildService

ctild_router = APIRouter(prefix="/security/isolation", tags=["CTILD"])


@ctild_router.get(
    "/overview",
    response_model=IsolationOverviewOut,
    summary="Inspect tenant isolation events and enumeration alerts (ADMIN+)",
    dependencies=[Depends(require_permission("view_audit_logs"))],
)
async def get_isolation_overview(
    tenant: CurrentTenant,
    user: CurrentUser,
    db: DbSession,
    settings: AppSettings,
    scope: Annotated[str, Query()] = "tenant",
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> IsolationOverviewOut:
    return await CtildService(db, settings=settings).overview(
        tenant=tenant, user=user, scope=scope, limit=limit
    )


@ctild_router.post(
    "/self-check",
    response_model=IsolationSelfCheckOut,
    summary="Run live non-destructive cross-tenant boundary verification checks (ADMIN+)",
    dependencies=[Depends(require_permission("view_audit_logs"))],
)
async def run_isolation_self_check(
    tenant: CurrentTenant,
    db: DbSession,
    settings: AppSettings,
    rele_cache: ReleCacheDep,
) -> IsolationSelfCheckOut:
    return await CtildService(db, settings=settings).run_isolation_self_check(
        tenant=tenant, cache=rele_cache
    )
