"""DDVE Distributed Data Deletion Verification administration endpoints."""

from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request

from app.core.dependencies import (
    AppSettings,
    CurrentMembership,
    CurrentTenant,
    CurrentUser,
    DbSession,
    ReleCacheDep,
    StorageDep,
    VectorStoreDep,
    client_context,
    require_permission,
)
from app.core.exceptions import NotFoundError
from app.schemas.ddve import (
    DeletionJobOut,
    DeletionOverviewOut,
    DeletionRetrySummaryOut,
    DeletionVerificationReportOut,
)
from app.services.ddve_service import DeletionCoordinator

ddve_router = APIRouter(prefix="/security/deletions", tags=["DDVE"])


@ddve_router.get(
    "/overview",
    response_model=DeletionOverviewOut,
    summary="List distributed deletion jobs and verification summary (ADMIN+)",
    dependencies=[Depends(require_permission("view_audit_logs"))],
)
async def get_deletion_overview(
    tenant: CurrentTenant,
    db: DbSession,
    settings: AppSettings,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> DeletionOverviewOut:
    return await DeletionCoordinator(db, settings=settings).overview(
        tenant_id=tenant.id, limit=limit
    )


@ddve_router.post(
    "/documents/{document_id}",
    response_model=DeletionJobOut,
    summary="Delete a document and return its verified DDVE job & checksum report",
)
async def delete_document_verified(
    document_id: UUID,
    request: Request,
    tenant: CurrentTenant,
    user: CurrentUser,
    membership: CurrentMembership,
    db: DbSession,
    settings: AppSettings,
    vector_store: VectorStoreDep,
    storage: StorageDep,
    rele_cache: ReleCacheDep,
) -> DeletionJobOut:
    ip_address, user_agent = client_context(request)
    coord = DeletionCoordinator(
        db,
        settings=settings,
        vector_store=vector_store,
        storage=storage,
        cache=rele_cache,
    )
    job = await coord.request_deletion(
        tenant=tenant,
        user=user,
        role=membership.role,
        document_id=document_id,
        ip_address=ip_address,
        user_agent=user_agent,
    )
    completed = await coord.execute_and_verify_job(job.id)
    assert completed is not None
    return await coord.get_job_detail(tenant_id=tenant.id, job_id=completed.id)


@ddve_router.get(
    "/jobs/{job_id}",
    response_model=DeletionJobOut,
    summary="Inspect a DDVE deletion job (ADMIN+)",
    dependencies=[Depends(require_permission("view_audit_logs"))],
)
async def get_deletion_job(
    job_id: UUID,
    tenant: CurrentTenant,
    db: DbSession,
    settings: AppSettings,
) -> DeletionJobOut:
    return await DeletionCoordinator(db, settings=settings).get_job_detail(
        tenant_id=tenant.id, job_id=job_id
    )


@ddve_router.get(
    "/jobs/{job_id}/report",
    response_model=DeletionVerificationReportOut,
    summary="Inspect the SHA-256 verification report for a deletion job (ADMIN+)",
    dependencies=[Depends(require_permission("view_audit_logs"))],
)
async def get_deletion_report(
    job_id: UUID,
    tenant: CurrentTenant,
    db: DbSession,
    settings: AppSettings,
) -> DeletionVerificationReportOut:
    return await DeletionCoordinator(db, settings=settings).get_job_report(
        tenant_id=tenant.id, job_id=job_id
    )


@ddve_router.post(
    "/jobs/{job_id}/retry",
    response_model=DeletionJobOut,
    summary="Retry cleanup & re-verify a partial or failed deletion job (ADMIN+)",
    dependencies=[Depends(require_permission("view_audit_logs"))],
)
async def retry_deletion_job(
    job_id: UUID,
    tenant: CurrentTenant,
    db: DbSession,
    settings: AppSettings,
    vector_store: VectorStoreDep,
    storage: StorageDep,
    rele_cache: ReleCacheDep,
) -> DeletionJobOut:
    coord = DeletionCoordinator(
        db,
        settings=settings,
        vector_store=vector_store,
        storage=storage,
        cache=rele_cache,
    )
    existing = await coord.get_job_detail(tenant_id=tenant.id, job_id=job_id)
    if existing.tenant_id != str(tenant.id):
        raise NotFoundError("DELETION_JOB_NOT_FOUND")
    await coord.execute_and_verify_job(job_id, force_retry=True)
    return await coord.get_job_detail(tenant_id=tenant.id, job_id=job_id)


@ddve_router.post(
    "/process-pending",
    response_model=DeletionRetrySummaryOut,
    summary="Run pending DDVE deletion & verification retries for the tenant (ADMIN+)",
    dependencies=[Depends(require_permission("view_audit_logs"))],
)
async def process_pending_deletions(
    tenant: CurrentTenant,
    db: DbSession,
    settings: AppSettings,
    vector_store: VectorStoreDep,
    storage: StorageDep,
    rele_cache: ReleCacheDep,
    force_retry: Annotated[bool, Query(alias="forceRetry")] = False,
) -> DeletionRetrySummaryOut:
    return await DeletionCoordinator(
        db,
        settings=settings,
        vector_store=vector_store,
        storage=storage,
        cache=rele_cache,
    ).process_pending_jobs(tenant_id=tenant.id, force_retry=force_retry)
