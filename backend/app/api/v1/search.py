"""Global search + semantic retrieval routes (frontend contract)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Request

from app.core.dependencies import (
    AppSettings,
    CurrentMembership,
    CurrentTenant,
    CurrentUser,
    DbSession,
    ReleCacheDep,
    VectorStoreDep,
    require_permission,
)
from app.schemas.retrieval import RetrievedChunkOut, RetrieveIn
from app.schemas.settings import SearchResultOut
from app.services.rag import get_retriever
from app.services.rag.answer import build_retrieval_cache_key
from app.services.rag.base import RetrievedChunk
from app.services.rele_service import ReleLineageService
from app.services.search_service import SearchService

_CACHE_BLOCKED_TRUST = {"RESTRICTED", "QUARANTINED", "REJECTED", "ANALYSIS_FAILED", "DELETING"}


@dataclass
class _SearchCacheBundle:
    """Version-stamped retrieval payload stored in RELE cache."""

    chunks: list[RetrievedChunk]
    doc_versions: dict[str, int]
    doc_trust_statuses: dict[str, str]

search_router = APIRouter(prefix="/search", tags=["Search"])


@search_router.get(
    "",
    response_model=list[SearchResultOut],
    summary="Search the organization",
    dependencies=[Depends(require_permission("view_documents"))],
)
async def search(
    request: Request,
    tenant: CurrentTenant,
    user: CurrentUser,
    membership: CurrentMembership,
    db: DbSession,
    q: Annotated[str, Query(min_length=1, max_length=200)] = "",
) -> list[SearchResultOut]:
    """Document search behind the retrieval authorization boundary.

    Rate-limited per authenticated user (server-derived identity — the
    tenant header/cookies cannot move the bucket) BEFORE any query work.
    """
    await request.app.state.rate_limiter.check(str(user.id), scope="search")
    return await SearchService(db).search(
        tenant=tenant, user=user, role=membership.role, query=q
    )


def _out(chunk: RetrievedChunk) -> RetrievedChunkOut:
    return RetrievedChunkOut(
        chunk_id=chunk.chunk_id,
        document_id=chunk.document_id,
        collection_id=chunk.collection_id,
        content=chunk.text,
        score=chunk.score,
        page=chunk.page_number,
        filename=chunk.filename,
        metadata=chunk.metadata,
        rerank_score=chunk.rerank_score,
    )


@search_router.post(
    "/retrieve",
    response_model=list[RetrievedChunkOut],
    summary="Permission-aware semantic retrieval",
    dependencies=[Depends(require_permission("view_documents"))],
)
async def retrieve(
    payload: RetrieveIn,
    request: Request,
    tenant: CurrentTenant,
    user: CurrentUser,
    membership: CurrentMembership,
    db: DbSession,
    settings: AppSettings,
    vector_store: VectorStoreDep,
    rele_cache: ReleCacheDep,
) -> list[RetrievedChunkOut]:
    """Tenant-scoped similarity search over indexed document chunks.

    The tenant and user come from the authenticated principal; document
    visibility is checked against CURRENT permissions in the database on
    every request. The request body cannot influence either. The retrieval
    mode (vector/hybrid) and the meaning of ``score`` are server-side
    configuration — the request body cannot select them. The rate limit is
    keyed by the authenticated user id and applied before any retrieval
    work starts.
    """
    await request.app.state.rate_limiter.check(str(user.id), scope="search")
    lineage = ReleLineageService(db)
    cache_key = build_retrieval_cache_key(
        tenant_id=str(tenant.id),
        user_id=str(user.id),
        role=membership.role.value,
        query=payload.query,
        top_k=payload.top_k,
        retrieval_mode=settings.retrieval_mode,
        reranker_provider=getattr(settings, "reranker_provider", None),
        rerank_top_k=settings.reranker_top_k,
        reranker_max_candidates=settings.reranker_max_candidates,
        embedding_provider=settings.embedding_provider,
    )

    async def _authorize_cached(doc_ids: list[str], value: Any) -> set[str]:
        if not isinstance(value, _SearchCacheBundle):
            return set()
        required = set(doc_ids)
        if not required or not value.doc_versions:
            return set()
        if not required.issubset(value.doc_versions.keys()):
            return set()
        if any(
            not isinstance(value.doc_versions[doc_id], int)
            or value.doc_versions[doc_id] < 1
            for doc_id in required
        ):
            return set()
        allowed = await lineage.authorize_cached_documents(
            tenant_id=tenant.id,
            user_id=user.id,
            role=membership.role,
            candidate_doc_ids=doc_ids,
            expected_versions=value.doc_versions,
            expected_trusts=value.doc_trust_statuses or None,
            require_non_confidential=False,
        )
        return allowed if len(allowed) == len(required) else set()

    cached_bundle = await rele_cache.get_authorized(
        tenant_id=str(tenant.id),
        user_id=str(user.id),
        key=cache_key,
        authorize_value_fn=_authorize_cached,
    )
    if (
        isinstance(cached_bundle, _SearchCacheBundle)
        and cached_bundle.chunks
        and all(
            chunk.document_id in cached_bundle.doc_versions
            for chunk in cached_bundle.chunks
            if chunk.document_id
        )
    ):
        return [_out(chunk) for chunk in cached_bundle.chunks]

    retriever = get_retriever(settings, db=db, vector_store=vector_store)
    chunks = await retriever.retrieve(
        query=payload.query,
        tenant_id=str(tenant.id),
        user_id=str(user.id),
        top_k=payload.top_k,
        role=membership.role,
    )
    if not chunks:
        return []

    (
        authorized_chunks,
        doc_versions,
        doc_trust_statuses,
        _conflicted_docs,
    ) = await lineage.authorize_with_context(
        tenant_id=tenant.id,
        user_id=user.id,
        role=membership.role,
        chunks=chunks,
    )
    doc_ids = sorted({chunk.document_id for chunk in authorized_chunks if chunk.document_id})
    has_restricted = any(
        cls == "restricted" for cls in lineage._last_doc_classifications.values()
    ) or any(status in _CACHE_BLOCKED_TRUST for status in doc_trust_statuses.values())
    has_all_versions = bool(doc_ids) and all(
        isinstance(doc_versions.get(doc_id), int) and doc_versions[doc_id] >= 1
        for doc_id in doc_ids
    )
    if authorized_chunks and has_all_versions and not has_restricted:
        await rele_cache.put(
            tenant_id=str(tenant.id),
            user_id=str(user.id),
            key=cache_key,
            value=_SearchCacheBundle(
                chunks=authorized_chunks,
                doc_versions=doc_versions,
                doc_trust_statuses=doc_trust_statuses,
            ),
            document_ids=doc_ids,
        )
    return [_out(chunk) for chunk in authorized_chunks]
