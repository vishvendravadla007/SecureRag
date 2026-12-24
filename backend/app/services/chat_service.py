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

import asyncio
import hashlib
import inspect
import json
import logging
import re
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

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
from app.core.permissions import Role, role_at_least
from app.models import Collection, Conversation, Document, Message, Tenant, User
from app.repositories import (
    CollectionRepository,
    ConversationRepository,
    DocumentRepository,
    UserRepository,
)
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
from app.services.rag.answer import (
    SYSTEM_PROMPT,
    bound_context,
    build_answer_cache_key,
    build_retrieval_cache_key,
    normalize_cache_query,
    select_max_tokens,
)
from app.services.rag.base import RetrievedChunk, VectorStore
from app.services.rele_cache import ReleCacheService
from app.services.rele_service import ReleLineageService
from app.services.settings_service import SettingsService

logger = logging.getLogger("securerag.chat")

DEFAULT_TITLE = "New conversation"

# retrieval size for one question — the same bound the context builder sends
CHAT_TOP_K = 8
MAX_MODEL_LENGTH = 80
MAX_CATALOG_DOCS = 50
MAX_HISTORY_MESSAGES = 6
_CACHE_BLOCKED_TRUST = frozenset(
    {"RESTRICTED", "QUARANTINED", "REJECTED", "ANALYSIS_FAILED", "DELETING"}
)
_SENSITIVE_ANSWER_CLASSIFICATIONS = frozenset({"confidential", "restricted"})


def _provider_extra_kwargs(
    fn: Any, *, history: list[dict[str, str]], catalog: str
) -> dict[str, Any]:
    """Pass optional history/catalog kwargs only when the provider accepts them."""
    extra: dict[str, Any] = {}
    try:
        params = inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return extra
    accepts_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
    if history and (accepts_var_kw or "history" in params):
        extra["history"] = history
    if catalog and (accepts_var_kw or "catalog" in params):
        extra["catalog"] = catalog
    return extra


def _is_follow_up_turn(question: str, history: list[dict[str, str]]) -> bool:
    """True when ``history`` has any prior user prompt different from ``question``.

    Only self-contained turns (empty history, or repeating the exact same user
    question across every turn in ``history``) may read/write the global answer
    cache, preventing a repeated follow-up like ``"What about its security?"``
    from poisoning fresh conversations with stale context.
    """
    if not history:
        return False
    norm_q = normalize_cache_query(question)
    prior_users = [
        normalize_cache_query(m.get("content", ""))
        for m in history
        if m.get("role") == "user" and (m.get("content") or "").strip()
    ]
    return any(prev != norm_q for prev in prior_users)


_CATALOG_INTENT_RE = re.compile(
    r"\b(how\s+many|count|number\s+of|list|all|which|show|what)\b.{0,40}"
    r"\b(doc|docs|document|documents|file|files|pdf|docx|txt|csv|json|md|collection|"
    r"collections|upload|uploaded|processing|ready|failed|indexed|workspace)\b"
    r"|\b(pdf|docx|txt|csv|processing|failed|uploaded|collections?)\b",
    re.IGNORECASE,
)


def _needs_document_catalog(question: str, chunks: list[RetrievedChunk]) -> bool:
    """Include workspace document metadata only when relevant or context is empty."""
    if not chunks:
        return True
    return bool(_CATALOG_INTENT_RE.search(question or ""))


def _split_validated_release_chunks(text: str, *, max_chunks: int = 4) -> list[str]:
    """Split verified answer text into balanced whitespace-aligned SSE release batches."""
    if not text:
        return []
    if max_chunks <= 1 or len(text) < 24:
        return [text]
    tokens = re.findall(r"\S+\s*", text)
    if len(tokens) <= 1:
        return [text]
    batch_count = min(max_chunks, len(tokens))
    base, rem = divmod(len(tokens), batch_count)
    batches: list[str] = []
    cursor = 0
    for idx in range(batch_count):
        size = base + (1 if idx < rem else 0)
        part = "".join(tokens[cursor : cursor + size])
        if part:
            batches.append(part)
        cursor += size
    return batches or [text]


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


@dataclass
class _CachedRetrievalBundle:
    chunks: list[RetrievedChunk]
    doc_versions: dict[str, int]
    doc_trust_statuses: dict[str, str]
    conflicted_docs: set[str]
    classifications: dict[str, str]


@dataclass
class _CachedVerifiedAnswer:
    validated: ValidatedAnswerResult
    context: list[RetrievedChunk]
    collection_names: dict[str, str]
    model_name: str
    token_count: int


@dataclass
class PreparedChatGeneration:
    conversation: Conversation
    role: Role
    provider: Any
    context: list[RetrievedChunk]
    doc_versions: dict[str, int]
    doc_trust_statuses: dict[str, str]
    conflicted_docs: set[str]
    collection_names: dict[str, str]
    max_tokens: int
    doc_classifications: dict[str, str] = field(default_factory=dict)
    retrieval_cache_key: str = ""
    answer_cache_key: str = ""
    cached_answer: ValidatedAnswerResult | None = None
    cached_model: str = ""
    cached_token_count: int = 0
    cache_latency_ms: int = 0
    catalog_context: str = ""
    history: list[dict[str, str]] = field(default_factory=list)
    history_dependent: bool = False


def _sse_event(event: str, payload: dict[str, Any]) -> str:
    return f"event: {event}\ndata: {json.dumps(payload, separators=(',', ':'))}\n\n"


class ChatService:
    def __init__(
        self,
        db: AsyncSession,
        *,
        settings: Settings | None = None,
        vector_store: VectorStore | None = None,
        cache: ReleCacheService | None = None,
        http_client_manager: Any | None = None,
    ) -> None:
        self.db = db
        self.repository = ConversationRepository(db)
        self.audit = AuditService(db)
        # generation context — supplied by the chat route for question flow
        self.settings = settings
        self.vector_store = vector_store
        self.cache = cache
        self.http_client_manager = http_client_manager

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
            tenant.id, conversation_id, user_id=user.id, include_messages=False
        )
        if conversation is None:
            raise NotFoundError("CONVERSATION_NOT_FOUND")

        assistant_message: Message | None = None
        generated_context: list[RetrievedChunk] = []
        has_conflicts = False
        cleve_result: ValidatedAnswerResult | None = None
        resolved_role: Role | None = None
        prepared: PreparedChatGeneration | None = None
        if payload.role == "user":
            resolved_role = await self._resolve_role(tenant=tenant, user=user, role=role)
            prepared = await self._prepare_generation_context(
                tenant=tenant,
                user=user,
                role=resolved_role,
                conversation=conversation,
                question=payload.content,
            )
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
                prepared=prepared,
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
            query_meta: dict[str, str] = {"preview": payload.content[:120]}
            if prepared is not None and prepared.cached_answer is not None:
                query_meta["cache_hit"] = "answer"
            await self.audit.log(
                user=user,
                tenant=tenant,
                action="QUERY",
                resource_type="conversation",
                resource_id=conversation.id,
                resource_label=conversation.title,
                ip_address=ip_address,
                user_agent=user_agent,
                metadata=query_meta,
            )

        lineage_rows = []
        claim_rows = []
        links_by_claim: dict[uuid.UUID, list] = {}
        lineage_svc = ReleLineageService(
            self.db,
            settings=self.settings,
            vector_store=self.vector_store,
            cache=self.cache,
        )
        if assistant_message is not None:
            # built by _generate_answer AFTER the user message, so message
            # ordering by created_at always puts the question first
            await self.repository.add_message(assistant_message)
            lineage_rows, claim_rows, links_by_claim = await lineage_svc.record_message_lineage(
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
        if (
            assistant_message is not None
            and cleve_result is not None
            and prepared is not None
            and prepared.cached_answer is None
        ):
            await self._maybe_cache_verified_answer(
                tenant=tenant,
                user=user,
                prepared=prepared,
                validated=cleve_result,
                model_name=assistant_message.model or "",
                token_count=assistant_message.token_count or 0,
            )
        if assistant_message is not None:
            assert resolved_role is not None
            return await lineage_svc.serialize_created_message(
                tenant=tenant,
                user=user,
                role=resolved_role,
                message=assistant_message,
                lineage_rows=lineage_rows,
                claim_rows=claim_rows,
                links_by_claim=links_by_claim,
                has_conflicts=bool(
                    has_conflicts
                    or (cleve_result.has_conflicting_evidence if cleve_result else False)
                ),
            )
        return serialize_message(message)

    def _effective_reranker_id(self, *, reranking_enabled: bool) -> str:
        if not reranking_enabled:
            return "none"
        return str(getattr(self.settings, "reranker_provider", None) or "heuristic")

    @staticmethod
    def _is_retrieval_cacheable(
        *,
        chunks: list[RetrievedChunk],
        trust_statuses: dict[str, str],
        classifications: dict[str, str],
    ) -> bool:
        if not chunks:
            return False
        if any(cls == "restricted" for cls in classifications.values()):
            return False
        if any(status in _CACHE_BLOCKED_TRUST for status in trust_statuses.values()):
            return False
        return True

    def _is_answer_cacheable(
        self,
        *,
        prepared: PreparedChatGeneration,
        validated: ValidatedAnswerResult,
    ) -> bool:
        if self.cache is None or not prepared.answer_cache_key:
            return False
        if prepared.history and prepared.history_dependent:
            return False
        if not prepared.context or prepared.conflicted_docs or validated.has_conflicting_evidence:
            return False
        if not validated.claims or not all(
            claim.cleve_status == "SUPPORTED" for claim in validated.claims
        ):
            return False
        if any(
            cls in _SENSITIVE_ANSWER_CLASSIFICATIONS
            for cls in prepared.doc_classifications.values()
        ):
            return False
        if any(status in _CACHE_BLOCKED_TRUST for status in validated.doc_trust_statuses.values()):
            return False
        return True

    async def _maybe_cache_verified_answer(
        self,
        *,
        tenant: Tenant,
        user: User,
        prepared: PreparedChatGeneration,
        validated: ValidatedAnswerResult,
        model_name: str,
        token_count: int,
    ) -> None:
        if not self._is_answer_cacheable(prepared=prepared, validated=validated):
            return
        assert self.cache is not None
        doc_ids = sorted(
            {str(c.document_id) for c in prepared.context if c.document_id}
            | {str(k) for k in validated.doc_versions}
        )
        if not doc_ids:
            return
        await self.cache.put(
            tenant_id=str(tenant.id),
            user_id=str(user.id),
            key=prepared.answer_cache_key,
            value=_CachedVerifiedAnswer(
                validated=validated,
                context=prepared.context,
                collection_names=prepared.collection_names,
                model_name=model_name[:MAX_MODEL_LENGTH],
                token_count=max(0, int(token_count or 0)),
            ),
            document_ids=doc_ids,
        )

    async def _try_get_cached_answer(
        self,
        *,
        tenant: Tenant,
        user: User,
        role: Role,
        lineage: ReleLineageService,
        key: str,
    ) -> _CachedVerifiedAnswer | None:
        if self.cache is None or not key:
            return None

        async def _authorize(doc_ids: list[str]) -> set[str]:
            allowed = await lineage.authorize_cached_documents(
                tenant_id=tenant.id,
                user_id=user.id,
                role=role,
                candidate_doc_ids=doc_ids,
                require_non_confidential=True,
            )
            return allowed if len(allowed) == len(set(doc_ids)) else set()

        hit = await self.cache.get_authorized(
            tenant_id=str(tenant.id),
            user_id=str(user.id),
            key=key,
            authorize_fn=_authorize,
        )
        if hit is None or not isinstance(hit, _CachedVerifiedAnswer):
            return None

        (
            live_chunks,
            live_versions,
            live_trusts,
            live_conflicts,
        ) = await lineage.authorize_with_context(
            tenant_id=tenant.id,
            user_id=user.id,
            role=role,
            chunks=hit.context,
        )
        if (
            len(live_chunks) != len(hit.context)
            or live_versions != hit.validated.doc_versions
            or live_trusts != hit.validated.doc_trust_statuses
            or bool(live_conflicts)
            or any(
                cls in _SENSITIVE_ANSWER_CLASSIFICATIONS
                for cls in lineage._last_doc_classifications.values()
            )
            or any(status in _CACHE_BLOCKED_TRUST for status in live_trusts.values())
        ):
            await self.cache.invalidate_tenant(tenant_id=str(tenant.id))
            return None
        return hit

    async def _try_get_cached_retrieval(
        self,
        *,
        tenant: Tenant,
        user: User,
        role: Role,
        lineage: ReleLineageService,
        key: str,
    ) -> _CachedRetrievalBundle | None:
        if self.cache is None or not key:
            return None

        async def _authorize(doc_ids: list[str]) -> set[str]:
            allowed = await lineage.authorize_cached_documents(
                tenant_id=tenant.id,
                user_id=user.id,
                role=role,
                candidate_doc_ids=doc_ids,
                require_non_confidential=False,
            )
            return allowed if len(allowed) == len(set(doc_ids)) else set()

        hit = await self.cache.get_authorized(
            tenant_id=str(tenant.id),
            user_id=str(user.id),
            key=key,
            authorize_fn=_authorize,
        )
        if hit is None or not isinstance(hit, _CachedRetrievalBundle):
            return None

        (
            live_chunks,
            live_versions,
            live_trusts,
            live_conflicts,
        ) = await lineage.authorize_with_context(
            tenant_id=tenant.id,
            user_id=user.id,
            role=role,
            chunks=hit.chunks,
        )
        if (
            len(live_chunks) != len(hit.chunks)
            or live_versions != hit.doc_versions
            or live_trusts != hit.doc_trust_statuses
            or live_conflicts != hit.conflicted_docs
            or any(cls == "restricted" for cls in lineage._last_doc_classifications.values())
            or any(status in _CACHE_BLOCKED_TRUST for status in live_trusts.values())
        ):
            await self.cache.invalidate_tenant(tenant_id=str(tenant.id))
            return None
        return _CachedRetrievalBundle(
            chunks=live_chunks,
            doc_versions=live_versions,
            doc_trust_statuses=live_trusts,
            conflicted_docs=live_conflicts,
            classifications=dict(lineage._last_doc_classifications),
        )

    async def _run_cleve_validation(
        self,
        *,
        tenant_id: uuid.UUID,
        question: str,
        draft_content: str,
        prepared: PreparedChatGeneration,
    ) -> ValidatedAnswerResult:
        cleve = CleveService(self.db, settings=self.settings)
        precheck = cleve._evaluate_text(
            text=draft_content,
            chunks=prepared.context,
            support_threshold=float(getattr(self.settings, "cleve_support_threshold", 0.45)),
            open_conflict_docs=set(prepared.conflicted_docs),
            doc_trust_statuses=prepared.doc_trust_statuses,
            catalog_context=prepared.catalog_context,
        )
        correction_provider = (
            prepared.provider
            if any(c.cleve_status == "CONTRADICTED" for c in precheck)
            else None
        )
        return await cleve.validate_generated_answer(
            tenant_id=tenant_id,
            question=question,
            draft_content=draft_content,
            context=prepared.context,
            collection_names=prepared.collection_names,
            provider=correction_provider,
            max_tokens=prepared.max_tokens,
            preloaded_context=(
                prepared.doc_versions,
                prepared.doc_trust_statuses,
                prepared.conflicted_docs,
            ),
            catalog_context=prepared.catalog_context,
        )

    async def _prepare_generation_context(
        self,
        *,
        tenant: Tenant,
        user: User,
        role: Role,
        conversation: Conversation,
        question: str,
    ) -> PreparedChatGeneration:
        """Execute retrieval, Step-8 authorization, KBPDE/conflict loading, and prompt sizing."""
        if self.settings is None or self.vector_store is None:
            raise ServiceNotConfiguredError(
                "SERVICE_NOT_CONFIGURED", "Answer generation is not configured."
            )

        started = time.monotonic()
        provider = (
            get_llm_provider(
                self.settings, http_client_manager=self.http_client_manager
            )
            if self.http_client_manager is not None
            else get_llm_provider(self.settings)
        )
        ai_settings = await SettingsService(self.db).get_section(tenant=tenant, section="ai")
        collection_id_str = (
            str(conversation.collection_id) if conversation.collection_id else ""
        )
        collection_ids = [collection_id_str] if collection_id_str else None
        top_k = min(max(int(ai_settings.retrieval_top_k or CHAT_TOP_K), 1), 20)
        configured_max = min(max(int(ai_settings.max_response_tokens or 1024), 64), 8192)
        reranker_id = self._effective_reranker_id(
            reranking_enabled=bool(ai_settings.reranking_enabled)
        )
        max_tokens_for_answer = select_max_tokens(
            question, configured_max, has_context=True
        )
        retrieval_cache_key = build_retrieval_cache_key(
            tenant_id=str(tenant.id),
            user_id=str(user.id),
            role=role.value,
            query=question,
            top_k=top_k,
            retrieval_mode=self.settings.retrieval_mode,
            reranker_provider=reranker_id,
            rerank_top_k=self.settings.reranker_top_k,
            reranker_max_candidates=self.settings.reranker_max_candidates,
            embedding_provider=self.settings.embedding_provider,
            collection_id=collection_id_str,
            prefix="chat_retrieval",
        )
        answer_cache_key = build_answer_cache_key(
            tenant_id=str(tenant.id),
            user_id=str(user.id),
            role=role.value,
            query=question,
            top_k=top_k,
            retrieval_mode=self.settings.retrieval_mode,
            reranker_provider=reranker_id,
            rerank_top_k=self.settings.reranker_top_k,
            reranker_max_candidates=self.settings.reranker_max_candidates,
            embedding_provider=self.settings.embedding_provider,
            model=str(
                getattr(provider, "model", None)
                or getattr(ai_settings, "default_model", None)
                or ""
            ),
            max_tokens=max_tokens_for_answer,
            collection_id=collection_id_str,
        )
        lineage = ReleLineageService(
            self.db,
            settings=self.settings,
            vector_store=self.vector_store,
            cache=self.cache,
        )
        history = await self._load_recent_history(
            tenant=tenant,
            user=user,
            role=role,
            conversation_id=conversation.id,
            lineage=lineage,
        )
        history_dependent = _is_follow_up_turn(question, history)
        # Only build the workspace document catalog eagerly when the question
        # looks metadata/file-oriented (or if retrieval later returns empty).
        catalog_context = (
            await self._build_document_catalog(
                tenant=tenant,
                user=user,
                role=role,
                collection_id=conversation.collection_id,
            )
            if _CATALOG_INTENT_RE.search(question or "")
            else ""
        )
        if catalog_context:
            cat_digest = hashlib.sha256(catalog_context.encode("utf-8")).hexdigest()[:12]
            answer_cache_key = f"{answer_cache_key}:cat={cat_digest}"

        if self.cache is not None and not history_dependent:
            cached_ans = await self._try_get_cached_answer(
                tenant=tenant,
                user=user,
                role=role,
                lineage=lineage,
                key=answer_cache_key,
            )
            if cached_ans is not None:
                return PreparedChatGeneration(
                    conversation=conversation,
                    role=role,
                    provider=provider,
                    context=cached_ans.context,
                    doc_versions=cached_ans.validated.doc_versions,
                    doc_trust_statuses=cached_ans.validated.doc_trust_statuses,
                    conflicted_docs=set(),
                    collection_names=cached_ans.collection_names,
                    max_tokens=max_tokens_for_answer,
                    doc_classifications=dict(lineage._last_doc_classifications),
                    retrieval_cache_key=retrieval_cache_key,
                    answer_cache_key=answer_cache_key,
                    cached_answer=cached_ans.validated,
                    cached_model=cached_ans.model_name,
                    cached_token_count=cached_ans.token_count,
                    cache_latency_ms=max(1, int((time.monotonic() - started) * 1000)),
                    catalog_context=catalog_context,
                    history=history,
                    history_dependent=history_dependent,
                )

        cached_ret = (
            await self._try_get_cached_retrieval(
                tenant=tenant,
                user=user,
                role=role,
                lineage=lineage,
                key=retrieval_cache_key,
            )
            if self.cache is not None
            else None
        )
        if cached_ret is not None:
            authorized_chunks = cached_ret.chunks
            doc_versions = cached_ret.doc_versions
            doc_trust_statuses = cached_ret.doc_trust_statuses
            conflicted_docs = cached_ret.conflicted_docs
            doc_classifications = cached_ret.classifications
        else:
            retriever = get_retriever(
                self.settings, db=self.db, vector_store=self.vector_store
            )
            if not ai_settings.reranking_enabled and hasattr(retriever, "reranker"):
                retriever.reranker = None
            elif hasattr(retriever, "rerank_top_k") and hasattr(
                retriever, "_rerank_pool_limit"
            ):
                # Honor the tenant's configured retrieval_top_k in chat instead
                # of silently clipping top-8 down to the default reranker_top_k=5.
                retriever.rerank_top_k = max(
                    int(retriever.rerank_top_k),
                    min(top_k, int(retriever._rerank_pool_limit)),
                )
            chunks = await retriever.retrieve(
                query=question,
                tenant_id=str(tenant.id),
                user_id=str(user.id),
                collection_ids=collection_ids,
                top_k=top_k,
                role=role,
            )
            (
                authorized_chunks,
                doc_versions,
                doc_trust_statuses,
                conflicted_docs,
            ) = await lineage.authorize_with_context(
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
            doc_classifications = dict(lineage._last_doc_classifications)
            if self.cache is not None and self._is_retrieval_cacheable(
                chunks=authorized_chunks,
                trust_statuses=doc_trust_statuses,
                classifications=doc_classifications,
            ):
                ret_doc_ids = sorted(
                    {chunk.document_id for chunk in authorized_chunks if chunk.document_id}
                )
                if ret_doc_ids:
                    await self.cache.put(
                        tenant_id=str(tenant.id),
                        user_id=str(user.id),
                        key=retrieval_cache_key,
                        value=_CachedRetrievalBundle(
                            chunks=authorized_chunks,
                            doc_versions=doc_versions,
                            doc_trust_statuses=doc_trust_statuses,
                            conflicted_docs=conflicted_docs,
                            classifications=doc_classifications,
                        ),
                        document_ids=ret_doc_ids,
                    )

        context = bound_context(authorized_chunks)
        if not catalog_context and _needs_document_catalog(question, context):
            catalog_context = await self._build_document_catalog(
                tenant=tenant,
                user=user,
                role=role,
                collection_id=conversation.collection_id,
            )
            cat_digest = hashlib.sha256(catalog_context.encode("utf-8")).hexdigest()[:12]
            answer_cache_key = f"{answer_cache_key}:cat={cat_digest}"
        collection_names = await self._collection_names(tenant, context)
        max_tokens = select_max_tokens(
            question, configured_max, has_context=bool(context)
        )
        return PreparedChatGeneration(
            conversation=conversation,
            role=role,
            provider=provider,
            context=context,
            doc_versions=doc_versions,
            doc_trust_statuses=doc_trust_statuses,
            conflicted_docs=conflicted_docs,
            collection_names=collection_names,
            max_tokens=max_tokens,
            doc_classifications=doc_classifications,
            retrieval_cache_key=retrieval_cache_key,
            answer_cache_key=answer_cache_key,
            catalog_context=catalog_context,
            history=history,
            history_dependent=history_dependent,
        )

    async def _verify_live_supporting_evidence(
        self,
        *,
        tenant: Tenant,
        user: User,
        prepared: PreparedChatGeneration,
        validated: ValidatedAnswerResult | None = None,
        lineage_svc: ReleLineageService | None = None,
    ) -> None:
        """Fail closed unless tenant membership, supporting docs, versions, and trust hold live.

        Also rejects any citation ``documentId`` not originating from ``prepared.context``
        so model-invented document references can never be persisted or released.
        """
        context_doc_ids = {
            str(chunk.document_id) for chunk in prepared.context if chunk.document_id
        }
        if validated is not None:
            for cit in validated.citations or []:
                cit_doc_id = str(cit.get("documentId") or "")
                if cit_doc_id and cit_doc_id not in context_doc_ids:
                    raise AppError(
                        "INVALID_EVIDENCE_CITATION",
                        "Answer referenced unauthorized or unknown source evidence.",
                        status_code=403,
                    )

        verifier = lineage_svc or ReleLineageService(
            self.db,
            settings=self.settings,
            vector_store=self.vector_store,
            cache=self.cache,
        )
        ok, reason = await verifier.verify_live_evidence_access(
            tenant_id=tenant.id,
            user_id=user.id,
            role=prepared.role,
            candidate_doc_ids=context_doc_ids,
            expected_versions=prepared.doc_versions,
            expected_trusts=prepared.doc_trust_statuses,
        )
        if not ok:
            if reason == "DOCUMENT_EVIDENCE_STALE":
                raise AppError(
                    "DOCUMENT_EVIDENCE_STALE",
                    "Supporting document evidence changed during generation. Please retry.",
                    status_code=409,
                )
            if reason == "TENANT_ACCESS_REVOKED":
                raise AppError(
                    "TENANT_ACCESS_REVOKED",
                    "Tenant membership is no longer active.",
                    status_code=403,
                )
            raise AppError(
                "DOCUMENT_ACCESS_REVOKED",
                "Access to one or more supporting documents was revoked during generation.",
                status_code=403,
            )
        if prepared.catalog_context:
            live_catalog = await self._build_document_catalog(
                tenant=tenant,
                user=user,
                role=prepared.role,
                collection_id=prepared.conversation.collection_id,
            )
            if live_catalog != prepared.catalog_context:
                raise AppError(
                    "DOCUMENT_EVIDENCE_STALE",
                    "Workspace document catalog changed during generation. Please retry.",
                    status_code=409,
                )

    async def _persist_validated_turn(
        self,
        *,
        tenant: Tenant,
        user: User,
        prepared: PreparedChatGeneration,
        question: str,
        validated: ValidatedAnswerResult,
        model_name: str,
        latency_ms: int,
        token_count: int,
        ip_address: str | None,
        user_agent: str | None,
        from_cache: bool,
    ) -> ChatMessageOut:
        """Verify live permissions, persist messages + lineage atomically, and populate cache."""
        lineage_svc = ReleLineageService(
            self.db,
            settings=self.settings,
            vector_store=self.vector_store,
            cache=self.cache,
        )
        await self._verify_live_supporting_evidence(
            tenant=tenant,
            user=user,
            prepared=prepared,
            validated=validated,
            lineage_svc=lineage_svc,
        )

        conversation = prepared.conversation
        user_msg = Message(
            conversation_id=conversation.id,
            role="user",
            content=question,
        )
        await self.repository.add_message(user_msg)

        conversation.updated_at = datetime.now(UTC)
        if conversation.title == DEFAULT_TITLE:
            conversation.title = question[:48]

        query_meta: dict[str, str] = {"preview": question[:120]}
        if from_cache:
            query_meta["cache_hit"] = "answer"
        await self.audit.log(
            user=user,
            tenant=tenant,
            action="QUERY",
            resource_type="conversation",
            resource_id=conversation.id,
            resource_label=conversation.title,
            ip_address=ip_address,
            user_agent=user_agent,
            metadata=query_meta,
        )

        assistant_msg = Message(
            conversation_id=conversation.id,
            role="assistant",
            content=validated.content,
            citations=validated.citations,
            model=(model_name or "").strip()[:MAX_MODEL_LENGTH] or None,
            latency_ms=max(0, int(latency_ms or 0)),
            token_count=max(0, int(token_count or 0)),
        )
        await self.repository.add_message(assistant_msg)

        lineage_rows, claim_rows, links_by_claim = await lineage_svc.record_message_lineage(
            tenant_id=tenant.id,
            conversation_id=conversation.id,
            message_id=assistant_msg.id,
            content=assistant_msg.content,
            context=prepared.context,
            citations=assistant_msg.citations or [],
            cleve_claims=validated.claims,
            doc_versions=validated.doc_versions,
            doc_trust_statuses=validated.doc_trust_statuses,
            regeneration_attempts=validated.regeneration_attempts,
        )
        if not from_cache and validated.regeneration_attempts > 0:
            await self.audit.log(
                user=user,
                tenant=tenant,
                action="CLEVE_ANSWER_VALIDATED",
                resource_type="message",
                resource_id=assistant_msg.id,
                resource_label=conversation.title,
                ip_address=ip_address,
                user_agent=user_agent,
                metadata={
                    "regeneration_attempts": str(validated.regeneration_attempts),
                    "claims_checked": str(len(validated.claims)),
                },
            )

        await self.db.commit()
        if not from_cache:
            await self._maybe_cache_verified_answer(
                tenant=tenant,
                user=user,
                prepared=prepared,
                validated=validated,
                model_name=model_name,
                token_count=token_count,
            )
        has_conflicts = bool(prepared.conflicted_docs) or validated.has_conflicting_evidence
        return await lineage_svc.serialize_created_message(
            tenant=tenant,
            user=user,
            role=prepared.role,
            message=assistant_msg,
            lineage_rows=lineage_rows,
            claim_rows=claim_rows,
            links_by_claim=links_by_claim,
            has_conflicts=has_conflicts,
            preverified_live=True,
        )

    async def _validate_and_persist_turn(
        self,
        *,
        tenant: Tenant,
        user: User,
        prepared: PreparedChatGeneration,
        question: str,
        draft_content: str,
        model_name: str,
        latency_ms: int,
        token_count: int,
        ip_address: str | None,
        user_agent: str | None,
    ) -> ChatMessageOut:
        """Validate draft with CLEVE and persist messages/lineage atomically."""
        validated = await self._run_cleve_validation(
            tenant_id=tenant.id,
            question=question,
            draft_content=draft_content,
            prepared=prepared,
        )
        return await self._persist_validated_turn(
            tenant=tenant,
            user=user,
            prepared=prepared,
            question=question,
            validated=validated,
            model_name=model_name,
            latency_ms=latency_ms,
            token_count=token_count,
            ip_address=ip_address,
            user_agent=user_agent,
            from_cache=False,
        )

    async def prepare_stream(
        self,
        *,
        tenant: Tenant,
        user: User,
        conversation_id: uuid.UUID,
        question: str,
        role: Role | None = None,
    ) -> PreparedChatGeneration:
        """Run all pre-stream auth, retrieval, KBPDE, and permission checks BEFORE SSE opens."""
        conversation = await self.repository.get(
            tenant.id, conversation_id, user_id=user.id, include_messages=False
        )
        if conversation is None:
            raise NotFoundError("CONVERSATION_NOT_FOUND")
        resolved_role = await self._resolve_role(tenant=tenant, user=user, role=role)
        return await self._prepare_generation_context(
            tenant=tenant,
            user=user,
            role=resolved_role,
            conversation=conversation,
            question=question,
        )

    async def stream_message_events(
        self,
        *,
        tenant: Tenant,
        user: User,
        prepared: PreparedChatGeneration,
        question: str,
        ip_address: str | None,
        user_agent: str | None,
        is_disconnected: Callable[[], Awaitable[bool]] | None = None,
    ) -> AsyncIterator[str]:
        """Buffer generation, verify CLEVE & live access atomically, then emit verified SSE."""
        started = time.monotonic()
        provider = prepared.provider
        model_name = (prepared.cached_model or str(getattr(provider, "model", "") or ""))[
            :MAX_MODEL_LENGTH
        ]
        if prepared.cached_answer is not None:
            cached = prepared.cached_answer
            try:
                if is_disconnected is not None and await is_disconnected():
                    await self.db.rollback()
                    return
                yield _sse_event(
                    "status",
                    {
                        "stage": "verifying",
                        "provisional": False,
                        "cached": True,
                        "hasConflictingEvidence": False,
                        "model": model_name,
                    },
                )
                final_msg = await self._persist_validated_turn(
                    tenant=tenant,
                    user=user,
                    prepared=prepared,
                    question=question,
                    validated=cached,
                    model_name=model_name,
                    latency_ms=max(1, int(prepared.cache_latency_ms)),
                    token_count=max(0, int(prepared.cached_token_count)),
                    ip_address=ip_address,
                    user_agent=user_agent,
                    from_cache=True,
                )
                yield _sse_event(
                    "status",
                    {
                        "stage": "streaming",
                        "provisional": False,
                        "verified": True,
                        "cached": True,
                        "hasConflictingEvidence": final_msg.has_conflicting_evidence,
                        "model": model_name,
                    },
                )
                release_batches = _split_validated_release_chunks(final_msg.content)
                for batch_idx, batch in enumerate(release_batches):
                    if is_disconnected is not None and await is_disconnected():
                        return
                    if batch_idx > 0:
                        await self._verify_live_supporting_evidence(
                            tenant=tenant,
                            user=user,
                            prepared=prepared,
                            validated=cached,
                        )
                    yield _sse_event(
                        "token",
                        {"delta": batch, "provisional": False, "verified": True},
                    )
                yield _sse_event(
                    "done",
                    {
                        "provisional": False,
                        "verified": True,
                        "cached": True,
                        "message": final_msg.model_dump(mode="json", by_alias=True),
                    },
                )
            except asyncio.CancelledError:
                await self.db.rollback()
                raise
            except AppError as exc:
                await self.db.rollback()
                yield _sse_event("error", {"code": exc.code, "message": exc.message})
            except Exception:  # noqa: BLE001 - never leak internal/DB tracebacks
                logger.exception("Cached SSE answer release failed")
                await self.db.rollback()
                yield _sse_event(
                    "error",
                    {
                        "code": "SERVICE_UNAVAILABLE",
                        "message": "The answer provider could not complete the stream.",
                    },
                )
            return

        yield _sse_event(
            "status",
            {
                "stage": "generating",
                "provisional": False,
                "hasConflictingEvidence": bool(prepared.conflicted_docs),
                "model": model_name,
            },
        )

        draft_parts: list[str] = []
        reported_tokens = 0
        reported_latency = 0

        try:
            stream_fn = getattr(provider, "stream", None)
            if callable(stream_fn):
                extra_kwargs = _provider_extra_kwargs(
                    stream_fn, history=prepared.history, catalog=prepared.catalog_context
                )
                stream_iter = stream_fn(
                    system=SYSTEM_PROMPT,
                    prompt=question,
                    context=prepared.context,
                    max_tokens=prepared.max_tokens,
                    **extra_kwargs,
                )
                try:
                    async for chunk in stream_iter:
                        if is_disconnected is not None and await is_disconnected():
                            await self.db.rollback()
                            return
                        if chunk.model:
                            model_name = chunk.model[:MAX_MODEL_LENGTH]
                        if chunk.delta:
                            draft_parts.append(chunk.delta)
                        if chunk.done:
                            if chunk.token_count:
                                reported_tokens = chunk.token_count
                            if chunk.latency_ms:
                                reported_latency = chunk.latency_ms
                finally:
                    aclose_fn = getattr(stream_iter, "aclose", None)
                    if callable(aclose_fn):
                        await aclose_fn()
            else:
                extra_kwargs = _provider_extra_kwargs(
                    provider.generate,
                    history=prepared.history,
                    catalog=prepared.catalog_context,
                )
                result = await provider.generate(
                    system=SYSTEM_PROMPT,
                    prompt=question,
                    context=prepared.context,
                    max_tokens=prepared.max_tokens,
                    **extra_kwargs,
                )
                if is_disconnected is not None and await is_disconnected():
                    await self.db.rollback()
                    return
                if result.model:
                    model_name = result.model[:MAX_MODEL_LENGTH]
                reported_tokens = int(result.token_count or 0)
                reported_latency = int(result.latency_ms or 0)
                text_out = (result.content or "").strip()
                if text_out:
                    draft_parts.append(text_out)

            if is_disconnected is not None and await is_disconnected():
                await self.db.rollback()
                return

            content = "".join(draft_parts).strip()
            if not content:
                await self.db.rollback()
                yield _sse_event(
                    "error",
                    {
                        "code": "SERVICE_UNAVAILABLE",
                        "message": "The answer provider returned an empty response.",
                    },
                )
                return

            # Pre-CLEVE permission/version/trust check avoids unnecessary regeneration work.
            await self._verify_live_supporting_evidence(
                tenant=tenant,
                user=user,
                prepared=prepared,
            )

            yield _sse_event(
                "status",
                {
                    "stage": "verifying",
                    "provisional": False,
                    "hasConflictingEvidence": bool(prepared.conflicted_docs),
                    "model": model_name,
                },
            )

            validated = await self._run_cleve_validation(
                tenant_id=tenant.id,
                question=question,
                draft_content=content,
                prepared=prepared,
            )
            if is_disconnected is not None and await is_disconnected():
                await self.db.rollback()
                return

            elapsed_ms = reported_latency or int((time.monotonic() - started) * 1000)
            token_count = reported_tokens or max(1, len(content) // 4)
            final_msg = await self._persist_validated_turn(
                tenant=tenant,
                user=user,
                prepared=prepared,
                question=question,
                validated=validated,
                model_name=model_name,
                latency_ms=elapsed_ms,
                token_count=token_count,
                ip_address=ip_address,
                user_agent=user_agent,
                from_cache=False,
            )

            yield _sse_event(
                "status",
                {
                    "stage": "streaming",
                    "provisional": False,
                    "verified": True,
                    "hasConflictingEvidence": final_msg.has_conflicting_evidence,
                    "model": model_name,
                },
            )

            release_batches = _split_validated_release_chunks(final_msg.content)
            for batch_idx, batch in enumerate(release_batches):
                if is_disconnected is not None and await is_disconnected():
                    return
                if batch_idx > 0:
                    await self._verify_live_supporting_evidence(
                        tenant=tenant,
                        user=user,
                        prepared=prepared,
                        validated=validated,
                    )
                yield _sse_event(
                    "token",
                    {"delta": batch, "provisional": False, "verified": True},
                )

            yield _sse_event(
                "done",
                {
                    "provisional": False,
                    "verified": True,
                    "message": final_msg.model_dump(mode="json", by_alias=True),
                },
            )
        except asyncio.CancelledError:
            await self.db.rollback()
            raise
        except AppError as exc:
            await self.db.rollback()
            yield _sse_event("error", {"code": exc.code, "message": exc.message})
        except Exception:  # noqa: BLE001 - never leak upstream/provider tracebacks
            logger.exception("SSE answer stream failed")
            await self.db.rollback()
            yield _sse_event(
                "error",
                {
                    "code": "SERVICE_UNAVAILABLE",
                    "message": "The answer provider could not complete the stream.",
                },
            )

    async def _generate_answer(
        self,
        *,
        tenant: Tenant,
        user: User,
        role: Role,
        conversation: Conversation,
        question: str,
        prepared: PreparedChatGeneration | None = None,
    ) -> tuple[Message, list[RetrievedChunk], bool, ValidatedAnswerResult]:
        """Retrieve authorized chunks and produce the grounded assistant message."""
        if prepared is None:
            prepared = await self._prepare_generation_context(
                tenant=tenant,
                user=user,
                role=role,
                conversation=conversation,
                question=question,
            )

        if prepared.cached_answer is not None:
            cached = prepared.cached_answer
            msg = Message(
                conversation_id=conversation.id,
                role="assistant",
                content=cached.content,
                citations=cached.citations,
                model=(prepared.cached_model or "").strip()[:MAX_MODEL_LENGTH] or None,
                latency_ms=max(1, int(prepared.cache_latency_ms or 1)),
                token_count=max(0, int(prepared.cached_token_count or 0)),
            )
            return (msg, prepared.context, False, cached)

        try:
            extra_kwargs = _provider_extra_kwargs(
                prepared.provider.generate,
                history=prepared.history,
                catalog=prepared.catalog_context,
            )
            result = await prepared.provider.generate(
                system=SYSTEM_PROMPT,
                prompt=question,
                context=prepared.context,
                max_tokens=prepared.max_tokens,
                **extra_kwargs,
            )
        except AppError:
            raise
        except Exception as exc:  # noqa: BLE001 - never leak provider internals
            logger.exception("Answer generation failed")
            raise AppError("SERVICE_UNAVAILABLE") from exc

        content = (result.content or "").strip()
        if not content:
            logger.warning("LLM provider returned an empty answer")
            raise AppError(
                "SERVICE_UNAVAILABLE", "The answer provider returned an empty response."
            )

        validated = await self._run_cleve_validation(
            tenant_id=tenant.id,
            question=question,
            draft_content=content,
            prepared=prepared,
        )

        msg = Message(
            conversation_id=conversation.id,
            role="assistant",
            content=validated.content,
            citations=validated.citations,
            model=(result.model or "").strip()[:MAX_MODEL_LENGTH] or None,
            latency_ms=max(0, int(result.latency_ms or 0)),
            token_count=max(0, int(result.token_count or 0)),
        )
        return (
            msg,
            prepared.context,
            (bool(prepared.conflicted_docs) or validated.has_conflicting_evidence),
            validated,
        )

    async def _build_document_catalog(
        self,
        *,
        tenant: Tenant,
        user: User,
        role: Role,
        collection_id: uuid.UUID | None,
    ) -> str:
        """Build a tenant- and permission-scoped summary of authorized documents."""
        stmt = (
            select(
                Document.name,
                Document.file_type,
                Document.status,
                Document.page_count,
                Collection.name,
            )
            .outerjoin(Collection, Document.collection_id == Collection.id)
            .where(
                Document.tenant_id == tenant.id,
                DocumentRepository.not_revoked_clause(user.id),
                DocumentRepository.not_blocked_by_kbpde_clause(),
            )
        )
        if not role_at_least(role, Role.ADMIN):
            stmt = stmt.where(DocumentRepository.visibility_clause(user.id, role.value))
        if collection_id is not None:
            stmt = stmt.where(Document.collection_id == collection_id)
        rows = (await self.db.execute(stmt.order_by(Document.created_at.desc()))).all()
        if not rows:
            return "Total authorized documents: 0."

        counts: dict[str, int] = {}
        for _, _, doc_status, _, _ in rows:
            key = str(doc_status or "unknown").lower()
            counts[key] = counts.get(key, 0) + 1
        summary_parts = [f"{k}: {v}" for k, v in sorted(counts.items())]
        lines = [
            f"Total authorized documents: {len(rows)} ({', '.join(summary_parts)})."
        ]
        for doc_name, file_type, doc_status, page_count, col_name in rows[:MAX_CATALOG_DOCS]:
            col_label = col_name or "Unfiled"
            lines.append(
                f"- {doc_name} (type={file_type}, status={doc_status}, "
                f"pages={int(page_count or 0)}, collection={col_label})"
            )
        if len(rows) > MAX_CATALOG_DOCS:
            lines.append(f"... and {len(rows) - MAX_CATALOG_DOCS} more authorized document(s).")
        return "\n".join(lines)

    async def _load_recent_history(
        self,
        *,
        tenant: Tenant,
        user: User,
        role: Role,
        conversation_id: uuid.UUID,
        lineage: ReleLineageService,
    ) -> list[dict[str, str]]:
        """Load recent authorized turns so revoked content can never enter LLM context."""
        rows = list(
            (
                await self.db.execute(
                    select(Message)
                    .where(Message.conversation_id == conversation_id)
                    .order_by(Message.created_at.desc())
                    .limit(MAX_HISTORY_MESSAGES)
                )
            )
            .scalars()
            .all()
        )
        if not rows:
            return []
        authorized = await lineage.authorize_messages(
            tenant=tenant,
            user=user,
            role=role,
            messages=rows,
        )
        turns: list[dict[str, str]] = []
        for msg in authorized:
            if msg.role not in {"user", "assistant"}:
                continue
            if msg.role == "assistant" and (
                msg.revalidation_required or (msg.revoked_citation_count or 0) > 0
            ):
                # Also drop the immediately preceding question so a revoked Q/A
                # pair never leaves dangling consecutive user turns.
                if turns and turns[-1]["role"] == "user":
                    turns.pop()
                continue
            text_val = (msg.content or "").strip()
            if text_val:
                turns.append({"role": msg.role, "content": text_val[:1200]})
        return turns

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

