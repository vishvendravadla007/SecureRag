"""Chat service — conversations and messages, scoped to tenant AND owner.

The ``role="user"`` branch of :meth:`ChatService.persist_message` is the
question flow: retrieve authorized chunks through the existing tenant- and
permission-scoped retriever, bound them, generate a grounded answer through
the configured :class:`LLMProvider`, build citations from the retrieved
chunks (never from model output) and persist both messages + the QUERY audit
event in one transaction. Tenant and user identity come exclusively from the
authenticated principal; the request body cannot influence retrieval scope.
"""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.exceptions import (
    AppError,
    AuthorizationError,
    NotFoundError,
    ServiceNotConfiguredError,
)
from app.core.identifiers import parse_uuid
from app.core.permissions import Role
from app.models import Collection, Conversation, Message, Tenant, User
from app.repositories import CollectionRepository, ConversationRepository, UserRepository
from app.schemas.chat import (
    ChatMessageOut,
    ConversationCreateIn,
    ConversationOut,
    FeedbackIn,
    MessageCreateIn,
)
from app.services.audit_service import AuditService
from app.services.cleve_service import CleveService, ValidatedAnswerResult
from app.services.rag import get_llm_provider, get_retriever
from app.services.rag.answer import SYSTEM_PROMPT, bound_context
from app.services.rag.base import RetrievedChunk, VectorStore
from app.services.rele_cache import ReleCacheService
from app.services.rele_service import ReleLineageService
from app.services.settings_service import SettingsService

logger = logging.getLogger("securerag.chat")

DEFAULT_TITLE = "New conversation"

# retrieval size for one question — the same bound the context builder sends
CHAT_TOP_K = 8
MAX_MODEL_LENGTH = 80


def serialize_message(message: Message) -> ChatMessageOut:
    return ChatMessageOut(
        id=str(message.id),
        role=message.role,  # type: ignore[arg-type]
        content=message.content,
        citations=message.citations,
        created_at=message.created_at,
        model=message.model,
        latency_ms=message.latency_ms,
        token_count=message.token_count,
        feedback=message.feedback,  # type: ignore[arg-type]
    )


def serialize_conversation(conversation: Conversation) -> ConversationOut:
    messages = sorted(conversation.messages, key=lambda item: item.created_at)
    return ConversationOut(
        id=str(conversation.id),
        title=conversation.title,
        collection_id=str(conversation.collection_id) if conversation.collection_id else None,
        updated_at=conversation.updated_at,
        message_count=len(messages),
        messages=[serialize_message(message) for message in messages],
    )


class ChatService:
    def __init__(
        self,
        db: AsyncSession,
        *,
        settings: Settings | None = None,
        vector_store: VectorStore | None = None,
        cache: ReleCacheService | None = None,
    ) -> None:
        self.db = db
        self.repository = ConversationRepository(db)
        self.audit = AuditService(db)
        # generation context — supplied by the chat route for question flow
        self.settings = settings
        self.vector_store = vector_store
        self.cache = cache

    async def _resolve_role(
        self, *, tenant: Tenant, user: User, role: Role | None
    ) -> Role:
        if role is not None:
            return role
        membership = await UserRepository(self.db).membership(user.id, tenant.id)
        if membership is None:
            raise AuthorizationError(
                "TENANT_ACCESS_DENIED",
                "You are not a member of the requested organization.",
            )
        return membership.role

    async def list_conversations(
        self, *, tenant: Tenant, user: User, role: Role | None = None
    ) -> list[ConversationOut]:
        resolved_role = await self._resolve_role(tenant=tenant, user=user, role=role)
        rows = await self.repository.list_for_user(tenant.id, user.id)
        lineage = ReleLineageService(
            self.db,
            settings=self.settings,
            vector_store=self.vector_store,
            cache=self.cache,
        )
        results: list[ConversationOut] = []
        for conversation in rows:
            msgs = await lineage.authorize_messages(
                tenant=tenant,
                user=user,
                role=resolved_role,
                messages=conversation.messages,
            )
            results.append(
                ConversationOut(
                    id=str(conversation.id),
                    title=conversation.title,
                    collection_id=(
                        str(conversation.collection_id)
                        if conversation.collection_id
                        else None
                    ),
                    updated_at=conversation.updated_at,
                    message_count=len(msgs),
                    messages=msgs,
                )
            )
        return results

    async def get_conversation(
        self,
        *,
        tenant: Tenant,
        user: User,
        conversation_id: uuid.UUID,
        role: Role | None = None,
    ) -> ConversationOut:
        resolved_role = await self._resolve_role(tenant=tenant, user=user, role=role)
        conversation = await self.repository.get(
            tenant.id, conversation_id, user_id=user.id
        )
        if conversation is None:
            raise NotFoundError("CONVERSATION_NOT_FOUND")
        msgs = await ReleLineageService(
            self.db,
            settings=self.settings,
            vector_store=self.vector_store,
            cache=self.cache,
        ).authorize_messages(
            tenant=tenant,
            user=user,
            role=resolved_role,
            messages=conversation.messages,
        )
        return ConversationOut(
            id=str(conversation.id),
            title=conversation.title,
            collection_id=(
                str(conversation.collection_id)
                if conversation.collection_id
                else None
            ),
            updated_at=conversation.updated_at,
            message_count=len(msgs),
            messages=msgs,
        )

    async def create_conversation(
        self,
        *,
        tenant: Tenant,
        user: User,
        payload: ConversationCreateIn,
    ) -> ConversationOut:
        collection_id = None
        if payload.collection_id:
            collection = await CollectionRepository(self.db).get(
                tenant.id, parse_uuid(payload.collection_id, field="collectionId")
            )
            if collection is None:
                raise NotFoundError("COLLECTION_NOT_FOUND")
            collection_id = collection.id

        conversation = Conversation(
            tenant_id=tenant.id,
            user_id=user.id,
            title=payload.title,
            collection_id=collection_id,
            # new conversations have no messages yet; initialize the collection
            # so serialization never triggers a lazy load
            messages=[],
        )
        await self.repository.add(conversation)
        await self.db.commit()
        return serialize_conversation(conversation)

    async def delete_conversation(
        self, *, tenant: Tenant, user: User, conversation_id: uuid.UUID
    ) -> None:
        conversation = await self.repository.get(
            tenant.id, conversation_id, user_id=user.id
        )
        if conversation is None:
            raise NotFoundError("CONVERSATION_NOT_FOUND")
        await self.repository.delete(conversation)
        await self.db.commit()

    async def persist_message(
        self,
        *,
        tenant: Tenant,
        user: User,
        conversation_id: uuid.UUID,
        payload: MessageCreateIn,
        ip_address: str | None,
        user_agent: str | None,
        role: Role | None = None,
    ) -> ChatMessageOut:
        """Persist one message — for ``role="user"`` this is the question flow.

        Order of operations: tenant + owner scoped conversation fetch →
        retrieval through the existing permission-checked retriever → second
        authorization check before context assembly → bounded context →
        provider generation → citations built from retrieved chunks → user
        message, title update, QUERY audit, generated assistant message and RELE
        evidence lineage + claims committed together.
        """
        conversation = await self.repository.get(
            tenant.id, conversation_id, user_id=user.id
        )
        if conversation is None:
            raise NotFoundError("CONVERSATION_NOT_FOUND")

        assistant_message: Message | None = None
        generated_context: list[RetrievedChunk] = []
        has_conflicts = False
        cleve_result: ValidatedAnswerResult | None = None
        if payload.role == "user":
            resolved_role = await self._resolve_role(tenant=tenant, user=user, role=role)
            (
                assistant_message,
                generated_context,
                has_conflicts,
                cleve_result,
            ) = await self._generate_answer(
                tenant=tenant,
                user=user,
                role=resolved_role,
                conversation=conversation,
                question=payload.content,
            )

        message = Message(
            conversation_id=conversation.id,
            role=payload.role,
            content=payload.content,
            citations=payload.citations,
            model=payload.model,
            latency_ms=payload.latency_ms,
            token_count=payload.token_count,
        )
        await self.repository.add_message(message)

        conversation.updated_at = datetime.now(UTC)
        if conversation.title == DEFAULT_TITLE and payload.role == "user":
            conversation.title = payload.content[:48]

        if payload.role == "user":
            await self.audit.log(
                user=user,
                tenant=tenant,
                action="QUERY",
                resource_type="conversation",
                resource_id=conversation.id,
                resource_label=conversation.title,
                ip_address=ip_address,
                user_agent=user_agent,
                metadata={"preview": payload.content[:120]},
            )

        if assistant_message is not None:
            # built by _generate_answer AFTER the user message, so message
            # ordering by created_at always puts the question first
            await self.repository.add_message(assistant_message)
            lineage_svc = ReleLineageService(self.db, settings=self.settings)
            await lineage_svc.record_message_lineage(
                tenant_id=tenant.id,
                conversation_id=conversation.id,
                message_id=assistant_message.id,
                content=assistant_message.content,
                context=generated_context,
                citations=assistant_message.citations or [],
                cleve_claims=cleve_result.claims if cleve_result else None,
                doc_versions=cleve_result.doc_versions if cleve_result else None,
                doc_trust_statuses=cleve_result.doc_trust_statuses if cleve_result else None,
                regeneration_attempts=(
                    cleve_result.regeneration_attempts if cleve_result else 0
                ),
            )
            if cleve_result and cleve_result.regeneration_attempts > 0:
                await self.audit.log(
                    user=user,
                    tenant=tenant,
                    action="CLEVE_ANSWER_VALIDATED",
                    resource_type="message",
                    resource_id=assistant_message.id,
                    resource_label=conversation.title,
                    ip_address=ip_address,
                    user_agent=user_agent,
                    metadata={
                        "regeneration_attempts": str(cleve_result.regeneration_attempts),
                        "claims_checked": str(len(cleve_result.claims)),
                    },
                )

        await self.db.commit()
        if assistant_message is not None:
            resolved_role = await self._resolve_role(tenant=tenant, user=user, role=role)
            authorized = await ReleLineageService(
                self.db,
                settings=self.settings,
                vector_store=self.vector_store,
                cache=self.cache,
            ).authorize_messages(
                tenant=tenant,
                user=user,
                role=resolved_role,
                messages=[assistant_message],
            )
            out = authorized[0] if authorized else serialize_message(assistant_message)
            out.has_conflicting_evidence = bool(
                has_conflicts or (cleve_result.has_conflicting_evidence if cleve_result else False)
            )
            return out
        return serialize_message(message)

    async def _generate_answer(
        self,
        *,
        tenant: Tenant,
        user: User,
        role: Role,
        conversation: Conversation,
        question: str,
    ) -> tuple[Message, list[RetrievedChunk], bool, ValidatedAnswerResult]:
        """Retrieve authorized chunks and produce the grounded assistant message.

        Fails fast with SERVICE_NOT_CONFIGURED (501) when no provider is
        configured — a real generation request never falls back to a canned or
        simulated answer. Retrieval reuses the existing factory and
        tenant/permission boundary; authorization is re-verified immediately before
        context assembly (Step 8 fail-closed check).
        """
        if self.settings is None or self.vector_store is None:
            raise ServiceNotConfiguredError(
                "SERVICE_NOT_CONFIGURED", "Answer generation is not configured."
            )

        # resolve configuration BEFORE retrieval so an unconfigured deployment
        # answers 501 without doing any retrieval or upstream work
        provider = get_llm_provider(self.settings)

        ai_settings = await SettingsService(self.db).get_section(tenant=tenant, section="ai")
        retriever = get_retriever(
            self.settings, db=self.db, vector_store=self.vector_store
        )
        if not ai_settings.reranking_enabled and hasattr(retriever, "reranker"):
            retriever.reranker = None
        collection_ids = (
            [str(conversation.collection_id)] if conversation.collection_id else None
        )
        top_k = min(max(int(ai_settings.retrieval_top_k or CHAT_TOP_K), 1), 20)
        chunks = await retriever.retrieve(
            query=question,
            tenant_id=str(tenant.id),
            user_id=str(user.id),
            collection_ids=collection_ids,
            top_k=top_k,
        )
        lineage = ReleLineageService(self.db)
        authorized_chunks = await lineage.filter_authorized_chunks(
            tenant_id=tenant.id,
            user_id=user.id,
            role=role,
            chunks=chunks,
        )
        excluded_count = len(chunks) - len(authorized_chunks)
        if excluded_count > 0:
            await self.audit.log(
                user=user,
                tenant=tenant,
                action="KBPDE_RETRIEVAL_EXCLUDED",
                resource_type="conversation",
                resource_id=conversation.id,
                resource_label=conversation.title,
                metadata={"excluded_chunks": str(excluded_count)},
            )
        context = bound_context(authorized_chunks)
        conflicted_docs = await lineage._conflicted_document_ids(
            tenant_id=tenant.id,
            candidate_doc_ids={c.document_id for c in context if c.document_id},
        )
        has_conflicts = bool(conflicted_docs)
        collection_names = await self._collection_names(tenant, context)
        max_tokens = min(max(int(ai_settings.max_response_tokens or 1024), 64), 8192)

        try:
            result = await provider.generate(
                system=SYSTEM_PROMPT,
                prompt=question,
                context=context,
                max_tokens=max_tokens,
            )
        except AppError:
            raise  # SERVICE_NOT_CONFIGURED / SERVICE_UNAVAILABLE keep their status
        except Exception as exc:  # noqa: BLE001 - never leak provider internals
            logger.exception("Answer generation failed")
            raise AppError("SERVICE_UNAVAILABLE") from exc

        content = (result.content or "").strip()
        if not content:
            # A thinking model can consume its whole token budget on reasoning
            # and return HTTP 200 with empty content. Log it so operators can
            # distinguish this from a transport failure.
            logger.warning("LLM provider returned an empty answer")
            raise AppError(
                "SERVICE_UNAVAILABLE", "The answer provider returned an empty response."
            )

        cleve = CleveService(self.db, settings=self.settings)
        # Only pass LLM provider to CLEVE when claim contradicts retrieved evidence
        # (prevents redundant LLM calls on mocked tests while keeping single bounded correction).
        precheck = cleve._evaluate_text(
            text=content,
            chunks=context,
            support_threshold=float(getattr(self.settings, "cleve_support_threshold", 0.45)),
            open_conflict_docs=set(conflicted_docs),
            doc_trust_statuses={},
        )
        correction_provider = (
            provider
            if any(c.cleve_status == "CONTRADICTED" for c in precheck)
            else None
        )
        validated = await cleve.validate_generated_answer(
            tenant_id=tenant.id,
            question=question,
            draft_content=content,
            context=context,
            collection_names=collection_names,
            provider=correction_provider,
            max_tokens=max_tokens,
        )

        msg = Message(
            conversation_id=conversation.id,
            role="assistant",
            content=validated.content,
            # rebuilt from the retrieved chunks above — model output only
            # supplies which [n] markers appear in the answer text
            citations=validated.citations,
            model=(result.model or "").strip()[:MAX_MODEL_LENGTH] or None,
            latency_ms=max(0, int(result.latency_ms or 0)),
            token_count=max(0, int(result.token_count or 0)),
        )
        return msg, context, (has_conflicts or validated.has_conflicting_evidence), validated

    async def _collection_names(
        self, tenant: Tenant, context: list[RetrievedChunk]
    ) -> dict[str, str]:
        """Tenant-scoped display names for the context's collections only."""
        ids: set[uuid.UUID] = set()
        for chunk in context:
            if not chunk.collection_id:
                continue
            try:
                ids.add(uuid.UUID(str(chunk.collection_id)))
            except ValueError:
                continue  # malformed payload id — no display name
        if not ids:
            return {}
        rows = (
            await self.db.execute(
                select(Collection.id, Collection.name).where(
                    Collection.tenant_id == tenant.id, Collection.id.in_(ids)
                )
            )
        ).all()
        return {str(collection_id): name for collection_id, name in rows}

    async def submit_feedback(
        self,
        *,
        tenant: Tenant,
        user: User,
        message_id: uuid.UUID,
        payload: FeedbackIn,
    ) -> None:
        resolved = await self.repository.get_message(tenant.id, message_id)
        if resolved is None:
            raise NotFoundError("MESSAGE_NOT_FOUND")
        message, conversation = resolved
        if conversation.user_id != user.id:
            raise NotFoundError("MESSAGE_NOT_FOUND")
        message.feedback = payload.feedback
        await self.db.commit()

