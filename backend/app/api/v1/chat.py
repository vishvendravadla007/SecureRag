"""Chat routes — conversations and messages (tenant + owner scoped)."""

from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Request, Response, status
from fastapi.responses import StreamingResponse

from app.core.dependencies import (
    AppSettings,
    CurrentMembership,
    CurrentTenant,
    CurrentUser,
    DbSession,
    LLMHttpClientDep,
    ReleCacheDep,
    VectorStoreDep,
    client_context,
)
from app.schemas.chat import (
    ChatMessageOut,
    ConversationCreateIn,
    ConversationOut,
    FeedbackIn,
    MessageCreateIn,
)
from app.schemas.cleve import CleveMessageVerifyOut
from app.schemas.rele import MessageLineageOut, MessageRevalidationOut
from app.services.chat_service import ChatService
from app.services.cleve_service import CleveService
from app.services.rele_service import ReleLineageService

chat_router = APIRouter(prefix="/chat", tags=["Chat"])


@chat_router.get(
    "/conversations", response_model=list[ConversationOut], summary="List conversations"
)
async def list_conversations(
    tenant: CurrentTenant,
    user: CurrentUser,
    membership: CurrentMembership,
    db: DbSession,
) -> list[ConversationOut]:
    return await ChatService(db).list_conversations(
        tenant=tenant, user=user, role=membership.role
    )


@chat_router.post(
    "/conversations",
    response_model=ConversationOut,
    status_code=201,
    summary="Start a conversation",
)
async def create_conversation(
    payload: ConversationCreateIn,
    tenant: CurrentTenant,
    user: CurrentUser,
    db: DbSession,
) -> ConversationOut:
    return await ChatService(db).create_conversation(
        tenant=tenant, user=user, payload=payload
    )


@chat_router.get(
    "/conversations/{conversation_id}",
    response_model=ConversationOut,
    summary="Fetch a conversation with messages",
)
async def get_conversation(
    conversation_id: UUID,
    tenant: CurrentTenant,
    user: CurrentUser,
    membership: CurrentMembership,
    db: DbSession,
) -> ConversationOut:
    return await ChatService(db).get_conversation(
        tenant=tenant, user=user, conversation_id=conversation_id, role=membership.role
    )


@chat_router.delete(
    "/conversations/{conversation_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Delete a conversation",
)
async def delete_conversation(
    conversation_id: UUID,
    tenant: CurrentTenant,
    user: CurrentUser,
    db: DbSession,
) -> Response:
    await ChatService(db).delete_conversation(
        tenant=tenant, user=user, conversation_id=conversation_id
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@chat_router.post(
    "/conversations/{conversation_id}/messages",
    response_model=ChatMessageOut,
    status_code=201,
    summary="Ask a question / persist a message (audit: QUERY)",
)
async def persist_message(
    conversation_id: UUID,
    payload: MessageCreateIn,
    request: Request,
    tenant: CurrentTenant,
    user: CurrentUser,
    membership: CurrentMembership,
    db: DbSession,
    settings: AppSettings,
    vector_store: VectorStoreDep,
    rele_cache: ReleCacheDep,
    llm_http_client: LLMHttpClientDep,
) -> ChatMessageOut:
    """Question flow (``role="user"``): retrieve authorized chunks, generate a
    grounded answer through the configured provider, attach citations built
    from those chunks and persist the user message, the assistant message and
    the QUERY audit event together. The generated assistant message is
    returned; ``role="assistant"`` keeps the plain persistence behaviour.

    Tenant, user and document permissions are derived from the authenticated
    principal — the body cannot supply them. Generation requests are
    rate-limited under the same per-user retrieval bucket (scope ``search``)
    BEFORE any retrieval or provider work, mirroring ``POST /search/retrieve``.
    """
    if payload.role == "user":
        await request.app.state.rate_limiter.check(str(user.id), scope="search")
    ip_address, user_agent = client_context(request)
    return await ChatService(
        db,
        settings=settings,
        vector_store=vector_store,
        cache=rele_cache,
        http_client_manager=llm_http_client,
    ).persist_message(
        tenant=tenant,
        user=user,
        conversation_id=conversation_id,
        payload=payload,
        ip_address=ip_address,
        user_agent=user_agent,
        role=membership.role,
    )


@chat_router.post(
    "/conversations/{conversation_id}/messages/stream",
    summary="Stream an AI answer via SSE after full retrieval authorization",
)
async def stream_message(
    conversation_id: UUID,
    payload: MessageCreateIn,
    request: Request,
    tenant: CurrentTenant,
    user: CurrentUser,
    membership: CurrentMembership,
    db: DbSession,
    settings: AppSettings,
    vector_store: VectorStoreDep,
    rele_cache: ReleCacheDep,
    llm_http_client: LLMHttpClientDep,
) -> StreamingResponse:
    """SSE streaming chat flow with pre-stream auth/retrieval and CLEVE/RELE verification."""
    await request.app.state.rate_limiter.check(str(user.id), scope="search")
    ip_address, user_agent = client_context(request)
    svc = ChatService(
        db,
        settings=settings,
        vector_store=vector_store,
        cache=rele_cache,
        http_client_manager=llm_http_client,
    )
    prepared = await svc.prepare_stream(
        tenant=tenant,
        user=user,
        conversation_id=conversation_id,
        question=payload.content,
        role=membership.role,
    )
    return StreamingResponse(
        svc.stream_message_events(
            tenant=tenant,
            user=user,
            prepared=prepared,
            question=payload.content,
            ip_address=ip_address,
            user_agent=user_agent,
            is_disconnected=request.is_disconnected,
        ),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@chat_router.post(
    "/messages/{message_id}/feedback",
    status_code=204,
    summary="Record message feedback",
)
async def submit_feedback(
    message_id: UUID,
    payload: FeedbackIn,
    tenant: CurrentTenant,
    user: CurrentUser,
    db: DbSession,
) -> Response:
    await ChatService(db).submit_feedback(
        tenant=tenant, user=user, message_id=message_id, payload=payload
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@chat_router.get(
    "/messages/{message_id}/lineage",
    response_model=MessageLineageOut,
    summary="Inspect authorized evidence lineage and claims for an AI message",
)
async def get_message_lineage(
    message_id: UUID,
    tenant: CurrentTenant,
    user: CurrentUser,
    membership: CurrentMembership,
    db: DbSession,
) -> MessageLineageOut:
    return await ReleLineageService(db).get_message_lineage(
        tenant=tenant,
        user=user,
        role=membership.role,
        message_id=message_id,
    )


@chat_router.post(
    "/messages/{message_id}/revalidate",
    response_model=MessageRevalidationOut,
    summary="Revalidate affected claims against currently authorized evidence",
)
async def revalidate_message(
    message_id: UUID,
    request: Request,
    tenant: CurrentTenant,
    user: CurrentUser,
    membership: CurrentMembership,
    db: DbSession,
    settings: AppSettings,
    vector_store: VectorStoreDep,
    rele_cache: ReleCacheDep,
) -> MessageRevalidationOut:
    ip_address, user_agent = client_context(request)
    return await ReleLineageService(
        db, settings=settings, vector_store=vector_store, cache=rele_cache
    ).revalidate_message(
        tenant=tenant,
        user=user,
        role=membership.role,
        message_id=message_id,
        ip_address=ip_address,
        user_agent=user_agent,
    )


@chat_router.post(
    "/messages/{message_id}/verify-claims",
    response_model=CleveMessageVerifyOut,
    summary="Run real-time claim-level evidence verification on an assistant message",
)
async def verify_message_claims(
    message_id: UUID,
    request: Request,
    tenant: CurrentTenant,
    user: CurrentUser,
    membership: CurrentMembership,
    db: DbSession,
    settings: AppSettings,
) -> CleveMessageVerifyOut:
    ip_address, user_agent = client_context(request)
    return await CleveService(db, settings=settings).verify_stored_message(
        tenant=tenant,
        user=user,
        role=membership.role,
        message_id=message_id,
        ip_address=ip_address,
        user_agent=user_agent,
    )
