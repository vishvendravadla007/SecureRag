"""RELE administration and outbox processing endpoints."""

from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query

from app.core.dependencies import (
    CurrentTenant,
    DbSession,
    ReleCacheDep,
    VectorStoreDep,
    require_permission,
)
from app.core.exceptions import NotFoundError
from app.core.identifiers import parse_uuid
from app.schemas.rele import RevocationEventOut, RevocationProcessSummaryOut
from app.services.rele_service import ReleService
from app.services.rele_worker import RevocationOutboxProcessor, serialize_revocation_event

rele_router = APIRouter(prefix="/revocations", tags=["RELE"])


@rele_router.get(
    "/events",
    response_model=list[RevocationEventOut],
    summary="List revocation synchronization outbox events (ADMIN+)",
    dependencies=[Depends(require_permission("view_audit_logs"))],
)
async def list_revocation_events(
    tenant: CurrentTenant,
    db: DbSession,
    document_id: Annotated[str | None, Query(alias="documentId")] = None,
    status: Annotated[str | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
) -> list[RevocationEventOut]:
    parsed_doc = parse_uuid(document_id, field="documentId") if document_id else None
    return await ReleService(db).list_revocation_events(
        tenant=tenant, document_id=parsed_doc, status_filter=status, limit=limit
    )


@rele_router.post(
    "/events/process",
    response_model=RevocationProcessSummaryOut,
    summary="Process pending revocation outbox events for the tenant (ADMIN+)",
    dependencies=[Depends(require_permission("view_audit_logs"))],
)
async def process_revocation_events(
    tenant: CurrentTenant,
    db: DbSession,
    vector_store: VectorStoreDep,
    rele_cache: ReleCacheDep,
    force_retry: Annotated[bool, Query(alias="forceRetry")] = False,
) -> RevocationProcessSummaryOut:
    return await RevocationOutboxProcessor(
        db, vector_store=vector_store, cache=rele_cache
    ).process_pending_batch(tenant_id=tenant.id, force_retry=force_retry)


@rele_router.post(
    "/events/{event_id}/retry",
    response_model=RevocationEventOut,
    summary="Retry a failed or pending revocation outbox event (ADMIN+)",
    dependencies=[Depends(require_permission("view_audit_logs"))],
)
async def retry_revocation_event(
    event_id: UUID,
    tenant: CurrentTenant,
    db: DbSession,
    vector_store: VectorStoreDep,
    rele_cache: ReleCacheDep,
) -> RevocationEventOut:
    events = await ReleService(db).list_revocation_events(tenant=tenant, limit=500)
    if not any(ev.id == str(event_id) for ev in events):
        raise NotFoundError("REVOCATION_EVENT_NOT_FOUND")
    processed = await RevocationOutboxProcessor(
        db, vector_store=vector_store, cache=rele_cache
    ).process_event(event_id, force_retry=True)
    if processed is None or processed.tenant_id != tenant.id:
        raise NotFoundError("REVOCATION_EVENT_NOT_FOUND")
    return serialize_revocation_event(processed)
