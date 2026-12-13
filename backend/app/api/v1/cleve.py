"""CLEVE Claim Verification administration & overview endpoints."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Query

from app.core.dependencies import (
    AppSettings,
    CurrentMembership,
    CurrentTenant,
    CurrentUser,
    DbSession,
    require_permission,
)
from app.schemas.cleve import CleveOverviewOut
from app.services.cleve_service import CleveService

cleve_router = APIRouter(prefix="/security/claims", tags=["CLEVE"])


@cleve_router.get(
    "/overview",
    response_model=CleveOverviewOut,
    summary="Inspect claim-level evidence verification metrics and recent claims (ADMIN+)",
    dependencies=[Depends(require_permission("view_audit_logs"))],
)
async def get_cleve_overview(
    tenant: CurrentTenant,
    user: CurrentUser,
    membership: CurrentMembership,
    db: DbSession,
    settings: AppSettings,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> CleveOverviewOut:
    return await CleveService(db, settings=settings).overview(
        tenant_id=tenant.id,
        user_id=user.id,
        role=membership.role,
        limit=limit,
    )
