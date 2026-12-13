"""KBPDE Administrator Knowledge Base Security endpoints (ADMIN+ only)."""

from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Depends, Request

from app.core.dependencies import (
    AppSettings,
    CurrentTenant,
    CurrentUser,
    DbSession,
    ReleCacheDep,
    StorageDep,
    VectorStoreDep,
    client_context,
    require_permission,
)
from app.schemas.kbpde import (
    AdminDocumentReviewIn,
    ConflictResolveIn,
    DocumentSecurityDetailOut,
    KbSecurityOverviewOut,
    KnowledgeConflictOut,
    SecurityAssessmentSummaryOut,
)
from app.services.kbpde_service import KbpdeService
from app.services.rag import get_lexical_index

kbpde_router = APIRouter(
    prefix="/security/kb",
    tags=["KBPDE"],
    dependencies=[Depends(require_permission("view_audit_logs"))],
)


@kbpde_router.get(
    "/overview",
    response_model=KbSecurityOverviewOut,
    summary="Knowledge base poisoning & integrity security overview",
)
async def kb_security_overview(
    tenant: CurrentTenant,
    db: DbSession,
    settings: AppSettings,
) -> KbSecurityOverviewOut:
    return await KbpdeService(db, settings=settings).get_overview(tenant=tenant)


@kbpde_router.get(
    "/documents/{document_id}",
    response_model=DocumentSecurityDetailOut,
    summary="Inspect provenance history, poisoning signals, and conflicts for a document",
)
async def kb_document_security_detail(
    document_id: UUID,
    tenant: CurrentTenant,
    db: DbSession,
    settings: AppSettings,
) -> DocumentSecurityDetailOut:
    return await KbpdeService(db, settings=settings).get_document_detail(
        tenant=tenant, document_id=document_id
    )


@kbpde_router.post(
    "/documents/{document_id}/review",
    response_model=SecurityAssessmentSummaryOut,
    summary="Administrator security decision (approve, quarantine, reject, false positive)",
)
async def review_kb_document(
    document_id: UUID,
    payload: AdminDocumentReviewIn,
    request: Request,
    tenant: CurrentTenant,
    user: CurrentUser,
    db: DbSession,
    settings: AppSettings,
    vector_store: VectorStoreDep,
    storage: StorageDep,
    rele_cache: ReleCacheDep,
) -> SecurityAssessmentSummaryOut:
    ip_address, user_agent = client_context(request)
    lexical_index = get_lexical_index(settings, db=db)
    return await KbpdeService(
        db,
        settings=settings,
        vector_store=vector_store,
        lexical_index=lexical_index,
        storage=storage,
        cache=rele_cache,
    ).review_document(
        tenant=tenant,
        actor=user,
        document_id=document_id,
        payload=payload,
        ip_address=ip_address,
        user_agent=user_agent,
    )


@kbpde_router.post(
    "/documents/{document_id}/rescan",
    response_model=SecurityAssessmentSummaryOut,
    summary="Re-run integrity and poisoning analysis for a document",
)
async def rescan_kb_document(
    document_id: UUID,
    request: Request,
    tenant: CurrentTenant,
    user: CurrentUser,
    db: DbSession,
    settings: AppSettings,
    vector_store: VectorStoreDep,
    storage: StorageDep,
    rele_cache: ReleCacheDep,
) -> SecurityAssessmentSummaryOut:
    ip_address, user_agent = client_context(request)
    lexical_index = get_lexical_index(settings, db=db)
    return await KbpdeService(
        db,
        settings=settings,
        vector_store=vector_store,
        lexical_index=lexical_index,
        storage=storage,
        cache=rele_cache,
    ).rescan_document(
        tenant=tenant,
        actor=user,
        document_id=document_id,
        ip_address=ip_address,
        user_agent=user_agent,
    )


@kbpde_router.get(
    "/conflicts",
    response_model=list[KnowledgeConflictOut],
    summary="List conflicting claims across tenant documents",
)
async def list_kb_conflicts(
    tenant: CurrentTenant,
    db: DbSession,
    settings: AppSettings,
) -> list[KnowledgeConflictOut]:
    return await KbpdeService(db, settings=settings).list_conflicts(tenant=tenant)


@kbpde_router.post(
    "/conflicts/{conflict_id}/resolve",
    response_model=KnowledgeConflictOut,
    summary="Resolve or dismiss an open knowledge base claim conflict",
)
async def resolve_kb_conflict(
    conflict_id: UUID,
    payload: ConflictResolveIn,
    request: Request,
    tenant: CurrentTenant,
    user: CurrentUser,
    db: DbSession,
    settings: AppSettings,
    rele_cache: ReleCacheDep,
) -> KnowledgeConflictOut:
    ip_address, user_agent = client_context(request)
    return await KbpdeService(db, settings=settings, cache=rele_cache).resolve_conflict(
        tenant=tenant,
        actor=user,
        conflict_id=conflict_id,
        payload=payload,
        ip_address=ip_address,
        user_agent=user_agent,
    )
