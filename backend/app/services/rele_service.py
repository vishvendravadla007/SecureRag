"""Revocable Evidence Lineage Engine (RELE) core services.

Handles:
1. Authoritative document grant / revocation with Transactional Outbox events.
2. Evidence lineage capture on AI answer generation.
3. Fail-closed conversation history authorization & citation redaction.
4. Claim-level evidence revalidation against currently authorized evidence.
"""

from __future__ import annotations

import logging
import re
import uuid
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.exceptions import AppError, NotFoundError
from app.core.identifiers import parse_uuid
from app.core.permissions import Role, role_at_least
from app.models import (
    AnswerClaim,
    AnswerEvidenceLineage,
    ClaimEvidenceLink,
    Collection,
    Conversation,
    Document,
    DocumentPermission,
    KnowledgeConflict,
    Membership,
    Message,
    RevocationEvent,
    Tenant,
    User,
    utcnow,
)
from app.repositories import (
    ConversationRepository,
    DocumentRepository,
    UserRepository,
)
from app.schemas.chat import ChatMessageOut
from app.schemas.rele import (
    AnswerClaimOut,
    DocumentAccessEntryOut,
    DocumentRevocationsOut,
    EvidenceLineageOut,
    GrantAccessIn,
    GrantAccessOut,
    MessageLineageOut,
    MessageRevalidationOut,
    RevocationEventOut,
    RevokeAccessIn,
    RevokeAccessOut,
)
from app.services.audit_service import AuditService
from app.services.document_service import DocumentService
from app.services.rag import get_llm_provider, get_retriever
from app.services.rag.answer import SYSTEM_PROMPT, bound_context, build_citations
from app.services.rag.base import RetrievedChunk, VectorStore
from app.services.rele_cache import ReleCacheService
from app.services.rele_worker import RevocationOutboxProcessor, serialize_revocation_event

logger = logging.getLogger("securerag.rele")

_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9\[])")
_MARKER_RE = re.compile(r"\[(\d{1,2})\]")
_WORD_RE = re.compile(r"[a-z0-9]{3,}")
_STOPWORDS = frozenset(
    {
        "the",
        "and",
        "for",
        "that",
        "with",
        "this",
        "from",
        "are",
        "was",
        "were",
        "have",
        "has",
        "will",
        "not",
        "but",
        "can",
        "what",
        "when",
        "where",
        "which",
        "about",
        "into",
        "only",
        "their",
        "there",
        "these",
        "those",
        "your",
        "does",
    }
)


def _extract_claims(content: str) -> list[tuple[str, list[int]]]:
    """Split generated answer text into claim statements + their ``[n]`` markers."""
    raw = (content or "").strip()
    if not raw:
        return []

    paragraphs = [line.strip() for line in raw.splitlines() if line.strip()]
    claims: list[tuple[str, list[int]]] = []
    for para in paragraphs:
        # Clean leading markdown bullet or numbering prefix without losing info.
        parts = _SENTENCE_SPLIT_RE.split(para) if len(para) > 120 else [para]
        if len(parts) == 1:
            parts = _SENTENCE_SPLIT_RE.split(para)
        for part in parts:
            cleaned = part.strip()
            if not cleaned:
                continue
            markers = [int(m.group(1)) for m in _MARKER_RE.finditer(cleaned)]
            claims.append((cleaned, markers))

    if not claims:
        markers = [int(m.group(1)) for m in _MARKER_RE.finditer(raw)]
        claims.append((raw, markers))
    return claims


def _meaningful_terms(text: str) -> set[str]:
    return {t for t in _WORD_RE.findall((text or "").lower()) if t not in _STOPWORDS}


class ReleService:
    """Manages document revocation/grant permissions and outbox inspection."""

    def __init__(
        self,
        db: AsyncSession,
        *,
        vector_store: VectorStore | None = None,
        cache: ReleCacheService | None = None,
    ) -> None:
        self.db = db
        self.doc_repo = DocumentRepository(db)
        self.user_repo = UserRepository(db)
        self.audit = AuditService(db)
        self.vector_store = vector_store
        self.cache = cache

    async def revoke_access(
        self,
        *,
        tenant: Tenant,
        actor: User,
        actor_role: Role,
        document_id: uuid.UUID,
        payload: RevokeAccessIn,
        ip_address: str | None,
        user_agent: str | None,
    ) -> RevokeAccessOut:
        document = await self._require_manageable_document(
            tenant=tenant, actor=actor, actor_role=actor_role, document_id=document_id
        )
        target_uuid = parse_uuid(payload.user_id, field="userId")
        target_membership = await self.user_repo.membership(target_uuid, tenant.id)
        if target_membership is None:
            raise AppError(
                "VALIDATION_ERROR",
                "Target user must be an active member of this organization.",
                status_code=422,
            )

        existing = (
            await self.db.execute(
                select(DocumentPermission).where(
                    DocumentPermission.document_id == document.id,
                    DocumentPermission.user_id == target_uuid,
                    DocumentPermission.role.is_(None),
                )
            )
        ).scalar_one_or_none()

        reason = (payload.reason or "").strip() or None
        if existing is not None and existing.status == "REVOKED":
            # Safe idempotent handling: do not fail or duplicate revocations.
            latest_event = (
                await self.db.execute(
                    select(RevocationEvent)
                    .where(
                        RevocationEvent.tenant_id == tenant.id,
                        RevocationEvent.document_id == document.id,
                        RevocationEvent.affected_user_id == target_uuid,
                        RevocationEvent.event_type == "ACCESS_REVOKED",
                    )
                    .order_by(RevocationEvent.created_at.desc())
                    .limit(1)
                )
            ).scalar_one_or_none()
            if latest_event is None:
                latest_event = RevocationEvent(
                    tenant_id=tenant.id,
                    document_id=document.id,
                    affected_user_id=target_uuid,
                    actor_user_id=actor.id,
                    event_type="ACCESS_REVOKED",
                    status="PENDING",
                    payload={"idempotent": True, "reason": reason or ""},
                )
                self.db.add(latest_event)
                await self.db.commit()
                if latest_event.status == "PENDING":
                    processed = await self._run_outbox_event(latest_event.id)
                    if processed is not None:
                        latest_event = processed
            return RevokeAccessOut(
                document_id=str(document.id),
                user_id=str(target_uuid),
                permission_status="REVOKED",
                idempotent=True,
                revoked_at=existing.revoked_at,
                revoked_by=str(existing.revoked_by) if existing.revoked_by else None,
                reason=existing.revocation_reason,
                event=serialize_revocation_event(latest_event),
            )

        now = utcnow()
        if existing is None:
            existing = DocumentPermission(
                tenant_id=tenant.id,
                document_id=document.id,
                user_id=target_uuid,
                role=None,
                permission_level="READ",
                status="REVOKED",
                granted_at=now,
                granted_by=actor.id,
                revoked_at=now,
                revoked_by=actor.id,
                revocation_reason=reason,
            )
            self.db.add(existing)
        else:
            existing.tenant_id = tenant.id
            existing.status = "REVOKED"
            existing.revoked_at = now
            existing.revoked_by = actor.id
            existing.revocation_reason = reason

        # Outbox event + affected lineage marking + audit committed atomically.
        outbox_event = RevocationEvent(
            tenant_id=tenant.id,
            document_id=document.id,
            affected_user_id=target_uuid,
            actor_user_id=actor.id,
            event_type="ACCESS_REVOKED",
            status="PENDING",
            payload={
                "reason": reason or "",
                "permission_level": existing.permission_level,
                "actor_id": str(actor.id),
            },
        )
        self.db.add(outbox_event)
        await self.db.flush()

        await self._flag_user_lineage_revoked(
            tenant_id=tenant.id, document_id=document.id, user_id=target_uuid
        )
        await self.audit.log(
            user=actor,
            tenant=tenant,
            action="DOCUMENT_ACCESS_REVOKED",
            resource_type="document",
            resource_id=document.id,
            resource_label=document.name,
            ip_address=ip_address,
            user_agent=user_agent,
            metadata={
                "affected_user_id": str(target_uuid),
                "reason": reason or "",
                "event_id": str(outbox_event.id),
            },
        )
        await self.db.commit()

        if self.cache is not None:
            await self.cache.invalidate_user_document(
                tenant_id=str(tenant.id),
                user_id=str(target_uuid),
                document_id=str(document.id),
            )

        processed = await self._run_outbox_event(outbox_event.id)
        if processed is not None:
            outbox_event = processed

        return RevokeAccessOut(
            document_id=str(document.id),
            user_id=str(target_uuid),
            permission_status="REVOKED",
            idempotent=False,
            revoked_at=existing.revoked_at,
            revoked_by=str(actor.id),
            reason=existing.revocation_reason,
            event=serialize_revocation_event(outbox_event),
        )

    async def grant_access(
        self,
        *,
        tenant: Tenant,
        actor: User,
        actor_role: Role,
        document_id: uuid.UUID,
        payload: GrantAccessIn,
        ip_address: str | None,
        user_agent: str | None,
    ) -> GrantAccessOut:
        document = await self._require_manageable_document(
            tenant=tenant, actor=actor, actor_role=actor_role, document_id=document_id
        )
        target_uuid = parse_uuid(payload.user_id, field="userId")
        target_membership = await self.user_repo.membership(target_uuid, tenant.id)
        if target_membership is None:
            raise AppError(
                "VALIDATION_ERROR",
                "Target user must be an active member of this organization.",
                status_code=422,
            )

        existing = (
            await self.db.execute(
                select(DocumentPermission).where(
                    DocumentPermission.document_id == document.id,
                    DocumentPermission.user_id == target_uuid,
                    DocumentPermission.role.is_(None),
                )
            )
        ).scalar_one_or_none()

        now = utcnow()
        if existing is None:
            existing = DocumentPermission(
                tenant_id=tenant.id,
                document_id=document.id,
                user_id=target_uuid,
                role=None,
                permission_level=payload.permission_level,
                status="ACTIVE",
                granted_at=now,
                granted_by=actor.id,
            )
            self.db.add(existing)
        else:
            existing.tenant_id = tenant.id
            existing.permission_level = payload.permission_level
            existing.status = "ACTIVE"
            existing.granted_at = now
            existing.granted_by = actor.id
            existing.revoked_at = None
            existing.revoked_by = None
            existing.revocation_reason = None

        outbox_event = RevocationEvent(
            tenant_id=tenant.id,
            document_id=document.id,
            affected_user_id=target_uuid,
            actor_user_id=actor.id,
            event_type="ACCESS_GRANTED",
            status="PENDING",
            payload={
                "permission_level": payload.permission_level,
                "actor_id": str(actor.id),
            },
        )
        self.db.add(outbox_event)
        await self.db.flush()

        await self.audit.log(
            user=actor,
            tenant=tenant,
            action="DOCUMENT_ACCESS_GRANTED",
            resource_type="document",
            resource_id=document.id,
            resource_label=document.name,
            ip_address=ip_address,
            user_agent=user_agent,
            metadata={
                "affected_user_id": str(target_uuid),
                "permission_level": payload.permission_level,
                "event_id": str(outbox_event.id),
            },
        )
        await self.db.commit()

        if self.cache is not None:
            await self.cache.invalidate_user_document(
                tenant_id=str(tenant.id),
                user_id=str(target_uuid),
                document_id=str(document.id),
            )

        processed = await self._run_outbox_event(outbox_event.id)
        if processed is not None:
            outbox_event = processed

        return GrantAccessOut(
            document_id=str(document.id),
            user_id=str(target_uuid),
            permission_level=existing.permission_level,  # type: ignore[arg-type]
            permission_status="ACTIVE",
            granted_at=existing.granted_at,
            event=serialize_revocation_event(outbox_event),
        )

    async def list_document_revocations(
        self,
        *,
        tenant: Tenant,
        actor: User,
        actor_role: Role,
        document_id: uuid.UUID,
    ) -> DocumentRevocationsOut:
        document = await self._require_manageable_document(
            tenant=tenant, actor=actor, actor_role=actor_role, document_id=document_id
        )
        grants = list(
            (
                await self.db.execute(
                    select(DocumentPermission)
                    .where(DocumentPermission.document_id == document.id)
                    .order_by(DocumentPermission.updated_at.desc())
                )
            )
            .scalars()
            .all()
        )
        events = list(
            (
                await self.db.execute(
                    select(RevocationEvent)
                    .where(
                        RevocationEvent.tenant_id == tenant.id,
                        RevocationEvent.document_id == document.id,
                    )
                    .order_by(RevocationEvent.created_at.desc())
                    .limit(50)
                )
            )
            .scalars()
            .all()
        )

        user_ids: set[uuid.UUID] = set()
        for grant in grants:
            if grant.user_id:
                user_ids.add(grant.user_id)
            if grant.revoked_by:
                user_ids.add(grant.revoked_by)
        users_by_id: dict[uuid.UUID, User] = {}
        if user_ids:
            user_rows = (
                await self.db.execute(select(User).where(User.id.in_(list(user_ids))))
            ).scalars().all()
            users_by_id = {u.id: u for u in user_rows}

        latest_sync_by_user: dict[uuid.UUID, str] = {}
        for ev in events:
            latest_sync_by_user.setdefault(ev.affected_user_id, ev.status)

        entries: list[DocumentAccessEntryOut] = []
        for grant in grants:
            target_user = users_by_id.get(grant.user_id) if grant.user_id else None
            revoker = users_by_id.get(grant.revoked_by) if grant.revoked_by else None
            entries.append(
                DocumentAccessEntryOut(
                    id=str(grant.id),
                    user_id=str(grant.user_id) if grant.user_id else None,
                    user_name=target_user.name if target_user else None,
                    user_email=target_user.email if target_user else None,
                    role=grant.role,
                    permission_level=grant.permission_level,  # type: ignore[arg-type]
                    status=grant.status,  # type: ignore[arg-type]
                    granted_at=grant.granted_at,
                    revoked_at=grant.revoked_at,
                    revoked_by=str(grant.revoked_by) if grant.revoked_by else None,
                    revoked_by_name=revoker.name if revoker else None,
                    revocation_reason=grant.revocation_reason,
                    latest_sync_status=(
                        latest_sync_by_user.get(grant.user_id)  # type: ignore[arg-type]
                        if grant.user_id
                        else None
                    ),
                )
            )

        return DocumentRevocationsOut(
            document_id=str(document.id),
            entries=entries,
            events=[serialize_revocation_event(ev) for ev in events],
        )

    async def list_revocation_events(
        self,
        *,
        tenant: Tenant,
        document_id: uuid.UUID | None = None,
        status_filter: str | None = None,
        limit: int = 100,
    ) -> list[RevocationEventOut]:
        query = select(RevocationEvent).where(RevocationEvent.tenant_id == tenant.id)
        if document_id is not None:
            query = query.where(RevocationEvent.document_id == document_id)
        if status_filter and status_filter != "all":
            query = query.where(RevocationEvent.status == status_filter.upper())
        query = query.order_by(RevocationEvent.created_at.desc()).limit(limit)
        rows = (await self.db.execute(query)).scalars().all()
        return [serialize_revocation_event(ev) for ev in rows]

    async def _require_manageable_document(
        self,
        *,
        tenant: Tenant,
        actor: User,
        actor_role: Role,
        document_id: uuid.UUID,
    ) -> Document:
        row = await self.doc_repo.get(tenant.id, document_id)
        if row is None:
            raise NotFoundError("DOCUMENT_NOT_FOUND")
        document, _, _ = row
        grants = list(
            (
                await self.db.execute(
                    select(DocumentPermission).where(
                        DocumentPermission.document_id == document.id
                    )
                )
            )
            .scalars()
            .all()
        )
        if not DocumentService._can_view(actor_role, actor.id, document, grants):
            raise NotFoundError("DOCUMENT_NOT_FOUND")

        has_doc_admin = any(
            grant.user_id == actor.id
            and grant.status == "ACTIVE"
            and grant.permission_level == "ADMIN"
            for grant in grants
        )
        if not role_at_least(actor_role, Role.MANAGER) and not has_doc_admin:
            raise AppError(
                "INSUFFICIENT_ROLE",
                "Managing document access requires the MANAGER role or document ADMIN permission.",
                status_code=403,
            )
        return document

    async def _flag_user_lineage_revoked(
        self, *, tenant_id: uuid.UUID, document_id: uuid.UUID, user_id: uuid.UUID
    ) -> None:
        convo_ids = list(
            (
                await self.db.execute(
                    select(Conversation.id).where(
                        Conversation.tenant_id == tenant_id,
                        Conversation.user_id == user_id,
                    )
                )
            )
            .scalars()
            .all()
        )
        if not convo_ids:
            return
        await self.db.execute(
            update(AnswerEvidenceLineage)
            .where(
                AnswerEvidenceLineage.tenant_id == tenant_id,
                AnswerEvidenceLineage.conversation_id.in_(convo_ids),
                AnswerEvidenceLineage.document_id == document_id,
            )
            .values(evidence_status="REVOKED")
        )
        claim_ids = list(
            (
                await self.db.execute(
                    select(ClaimEvidenceLink.claim_id)
                    .join(AnswerClaim, AnswerClaim.id == ClaimEvidenceLink.claim_id)
                    .where(
                        ClaimEvidenceLink.tenant_id == tenant_id,
                        ClaimEvidenceLink.document_id == document_id,
                        AnswerClaim.conversation_id.in_(convo_ids),
                        AnswerClaim.verification_status == "VERIFIED",
                    )
                )
            )
            .scalars()
            .all()
        )
        if claim_ids:
            await self.db.execute(
                update(AnswerClaim)
                .where(AnswerClaim.id.in_(claim_ids))
                .values(verification_status="REVALIDATION_REQUIRED")
            )

    async def _run_outbox_event(self, event_id: uuid.UUID) -> RevocationEvent | None:
        processor = RevocationOutboxProcessor(
            self.db, vector_store=self.vector_store, cache=self.cache
        )
        return await processor.process_event(event_id)


class ReleLineageService:
    """Evidence lineage capture, fail-closed conversation gating & claim revalidation."""

    def __init__(
        self,
        db: AsyncSession,
        *,
        settings: Settings | None = None,
        vector_store: VectorStore | None = None,
        cache: ReleCacheService | None = None,
    ) -> None:
        self.db = db
        self.settings = settings
        self.vector_store = vector_store
        self.cache = cache
        self.conversation_repo = ConversationRepository(db)
        self.audit = AuditService(db)
        self._last_doc_classifications: dict[str, str] = {}

    async def _authorized_document_states(
        self,
        *,
        tenant_id: uuid.UUID,
        user_id: uuid.UUID,
        role: Role,
        candidate_doc_ids: list[str] | set[str],
    ) -> dict[str, tuple[int, str]]:
        """Single batched PostgreSQL check returning ``{doc_id: (version, security_status)}``."""
        parsed_ids: list[uuid.UUID] = []
        for raw_id in candidate_doc_ids:
            if not raw_id:
                continue
            try:
                parsed_ids.append(uuid.UUID(str(raw_id)))
            except ValueError:
                continue
        if not parsed_ids:
            return {}

        try:
            query = select(
                Document.id,
                Document.version_number,
                Document.security_status,
            ).where(
                Document.tenant_id == tenant_id,
                Document.id.in_(list(set(parsed_ids))),
                DocumentRepository.not_revoked_clause(user_id),
                DocumentRepository.not_blocked_by_kbpde_clause(),
            )
            if not role_at_least(role, Role.ADMIN):
                query = query.where(
                    DocumentRepository.visibility_clause(user_id, role.value)
                )
            rows = (await self.db.execute(query)).all()
            return {
                str(doc_id): (int(version_num or 1), str(sec_status or "VERIFIED"))
                for doc_id, version_num, sec_status in rows
            }
        except Exception as exc:  # noqa: BLE001 - fail closed
            logger.exception("Fail-closed authorization lookup error")
            raise AppError(
                "AUTHORIZATION_CHECK_FAILED",
                "Could not verify document access permissions.",
                status_code=503,
            ) from exc

    async def authorized_document_ids(
        self,
        *,
        tenant_id: uuid.UUID,
        user_id: uuid.UUID,
        role: Role,
        candidate_doc_ids: list[str] | set[str],
    ) -> set[str]:
        """Single batched PostgreSQL truth check for document visibility (fail-closed)."""
        return set(
            await self._authorized_document_states(
                tenant_id=tenant_id,
                user_id=user_id,
                role=role,
                candidate_doc_ids=candidate_doc_ids,
            )
        )

    async def verify_live_evidence_access(
        self,
        *,
        tenant_id: uuid.UUID,
        user_id: uuid.UUID,
        role: Role | None = None,
        candidate_doc_ids: list[str] | set[str],
        expected_versions: dict[str, int] | None = None,
        expected_trusts: dict[str, str] | None = None,
    ) -> tuple[bool, str | None]:
        """Fail-closed PostgreSQL truth check for live generation & answer release.

        Validates active tenant ``Membership`` plus per-document visibility,
        revocation status, KBPDE trust/quarantine status, and (when provided)
        live ``version_number`` / ``security_status`` parity. Unlike
        ``authorize_cached_documents``, permits ``restricted`` documents when
        explicitly authorized for live generation.
        """
        raw_ids = {str(raw_id) for raw_id in candidate_doc_ids if raw_id}
        parsed_ids: list[uuid.UUID] = []
        for raw_id in raw_ids:
            try:
                parsed_ids.append(uuid.UUID(raw_id))
            except ValueError:
                return False, "DOCUMENT_ACCESS_REVOKED"

        try:
            live_role = (
                await self.db.execute(
                    select(Membership.role).where(
                        Membership.tenant_id == tenant_id,
                        Membership.user_id == user_id,
                    )
                )
            ).scalar_one_or_none()
        except Exception as exc:  # noqa: BLE001 - fail closed
            logger.exception("Fail-closed membership verification error")
            raise AppError(
                "AUTHORIZATION_CHECK_FAILED",
                "Could not verify tenant access permissions.",
                status_code=503,
            ) from exc

        if live_role is None:
            return False, "TENANT_ACCESS_REVOKED"

        if not parsed_ids:
            return True, None

        unique_ids = list(set(parsed_ids))
        try:
            query = select(
                Document.id,
                Document.version_number,
                Document.security_status,
            ).where(
                Document.tenant_id == tenant_id,
                Document.id.in_(unique_ids),
                DocumentRepository.not_revoked_clause(user_id),
                DocumentRepository.not_blocked_by_kbpde_clause(),
            )
            if not role_at_least(live_role, Role.ADMIN):
                query = query.where(
                    DocumentRepository.visibility_clause(user_id, live_role.value)
                )
            rows = (await self.db.execute(query)).all()
        except Exception as exc:  # noqa: BLE001 - fail closed
            logger.exception("Fail-closed live evidence verification error")
            raise AppError(
                "AUTHORIZATION_CHECK_FAILED",
                "Could not verify document access permissions.",
                status_code=503,
            ) from exc

        rows_by_id = {
            str(doc_id): (int(version_num or 1), str(sec_status or "VERIFIED"))
            for doc_id, version_num, sec_status in rows
        }
        if len(rows_by_id) != len(unique_ids):
            return False, "DOCUMENT_ACCESS_REVOKED"

        for key, (ver, trust) in rows_by_id.items():
            if expected_versions is not None and expected_versions.get(key) != ver:
                return False, "DOCUMENT_EVIDENCE_STALE"
            if expected_trusts is not None and expected_trusts.get(key) != trust:
                return False, "DOCUMENT_EVIDENCE_STALE"
            if trust in {"QUARANTINED", "BLOCKED", "POISONED"}:
                return False, "DOCUMENT_ACCESS_REVOKED"

        return True, None

    async def authorize_with_context(
        self,
        *,
        tenant_id: uuid.UUID,
        user_id: uuid.UUID,
        role: Role,
        chunks: list[RetrievedChunk],
    ) -> tuple[list[RetrievedChunk], dict[str, int], dict[str, str], set[str]]:
        """Fail-closed Step-8 authorization + verification metadata in <= 2 queries.

        Combines document visibility, version, KBPDE security status, and open
        conflict loading so downstream CLEVE validation does not re-query the
        same ``documents`` and ``kb_conflicts`` tables redundantly.
        """
        if not chunks:
            return [], {}, {}, set()

        parsed_ids: list[uuid.UUID] = []
        for chunk in chunks:
            if not chunk.document_id:
                continue
            try:
                parsed_ids.append(uuid.UUID(str(chunk.document_id)))
            except ValueError:
                continue
        unique_uuids = list(set(parsed_ids))
        if not unique_uuids:
            return [], {}, {}, set()

        try:
            query = select(
                Document.id,
                Document.version_number,
                Document.security_status,
                Document.classification,
            ).where(
                Document.tenant_id == tenant_id,
                Document.id.in_(unique_uuids),
                DocumentRepository.not_revoked_clause(user_id),
                DocumentRepository.not_blocked_by_kbpde_clause(),
            )
            if not role_at_least(role, Role.ADMIN):
                query = query.where(
                    DocumentRepository.visibility_clause(user_id, role.value)
                )
            rows = (await self.db.execute(query)).all()
        except Exception as exc:  # noqa: BLE001 - fail closed
            logger.exception("Fail-closed authorization lookup error")
            raise AppError(
                "AUTHORIZATION_CHECK_FAILED",
                "Could not verify document access permissions.",
                status_code=503,
            ) from exc

        allowed_ids: set[str] = set()
        doc_versions: dict[str, int] = {}
        doc_trust_statuses: dict[str, str] = {}
        doc_classifications: dict[str, str] = {}
        for doc_id, version_num, sec_status, classification in rows:
            key = str(doc_id)
            allowed_ids.add(key)
            doc_versions[key] = int(version_num or 1)
            doc_trust_statuses[key] = str(sec_status or "VERIFIED")
            doc_classifications[key] = str(classification or "internal").lower()
        self._last_doc_classifications = doc_classifications

        authorized_chunks = [c for c in chunks if c.document_id in allowed_ids]
        if not authorized_chunks:
            return [], {}, {}, set()

        kept_doc_ids = {str(c.document_id) for c in authorized_chunks if c.document_id}
        open_conflicts = await self._conflicted_document_ids(
            tenant_id=tenant_id, candidate_doc_ids=kept_doc_ids
        )
        return authorized_chunks, doc_versions, doc_trust_statuses, open_conflicts

    async def authorize_cached_documents(
        self,
        *,
        tenant_id: uuid.UUID,
        user_id: uuid.UUID,
        role: Role,
        candidate_doc_ids: list[str] | set[str],
        expected_versions: dict[str, int] | None = None,
        expected_trusts: dict[str, str] | None = None,
        require_non_confidential: bool = False,
    ) -> set[str]:
        """Single live PostgreSQL check verifying permissions, versions, and trust status.

        Fails closed: returns only documents that are still visible to ``user_id``
        under ``role``, not revoked, not quarantined/blocked, match cached
        ``version_number`` / ``security_status``, and satisfy sensitivity rules.
        """
        parsed_ids: list[uuid.UUID] = []
        for raw_id in candidate_doc_ids:
            if not raw_id:
                continue
            try:
                parsed_ids.append(uuid.UUID(str(raw_id)))
            except ValueError:
                continue
        if not parsed_ids:
            return set()

        try:
            query = select(
                Document.id,
                Document.version_number,
                Document.security_status,
                Document.classification,
            ).where(
                Document.tenant_id == tenant_id,
                Document.id.in_(list(set(parsed_ids))),
                DocumentRepository.not_revoked_clause(user_id),
                DocumentRepository.not_blocked_by_kbpde_clause(),
            )
            if not role_at_least(role, Role.ADMIN):
                query = query.where(
                    DocumentRepository.visibility_clause(user_id, role.value)
                )
            rows = (await self.db.execute(query)).all()
        except Exception:  # noqa: BLE001 - fail closed
            logger.exception("Fail-closed cached document verification error")
            return set()

        verified: set[str] = set()
        for doc_id, version_num, sec_status, classification in rows:
            key = str(doc_id)
            ver = int(version_num or 1)
            trust = str(sec_status or "VERIFIED")
            cls_lower = str(classification or "internal").lower()
            if expected_versions is not None and expected_versions.get(key) != ver:
                continue
            if expected_trusts is not None and expected_trusts.get(key) != trust:
                continue
            if cls_lower == "restricted" or trust == "RESTRICTED":
                continue
            if require_non_confidential and cls_lower == "confidential":
                continue
            verified.add(key)
        return verified

    async def filter_authorized_chunks(
        self,
        *,
        tenant_id: uuid.UUID,
        user_id: uuid.UUID,
        role: Role,
        chunks: list[RetrievedChunk],
    ) -> list[RetrievedChunk]:
        """Pre-assembly authorization gate immediately before sending evidence to LLM."""
        if not chunks:
            return []
        allowed = await self.authorized_document_ids(
            tenant_id=tenant_id,
            user_id=user_id,
            role=role,
            candidate_doc_ids=[c.document_id for c in chunks],
        )
        return [c for c in chunks if c.document_id in allowed]

    async def record_message_lineage(
        self,
        *,
        tenant_id: uuid.UUID,
        conversation_id: uuid.UUID,
        message_id: uuid.UUID,
        content: str,
        context: list[RetrievedChunk],
        citations: list[dict[str, Any]],
        cleve_claims: list[Any] | None = None,
        doc_versions: dict[str, int] | None = None,
        doc_trust_statuses: dict[str, str] | None = None,
        regeneration_attempts: int = 0,
        check_existing: bool = False,
    ) -> tuple[
        list[AnswerEvidenceLineage],
        list[AnswerClaim],
        dict[uuid.UUID, list[ClaimEvidenceLink]],
    ]:
        """Persist document/chunk lineage and extracted claim links (single flush)."""
        if check_existing:
            existing_lineage = list(
                (
                    await self.db.execute(
                        select(AnswerEvidenceLineage)
                        .where(
                            AnswerEvidenceLineage.tenant_id == tenant_id,
                            AnswerEvidenceLineage.message_id == message_id,
                        )
                        .order_by(AnswerEvidenceLineage.citation_index.asc())
                    )
                )
                .scalars()
                .all()
            )
            existing_claims = list(
                (
                    await self.db.execute(
                        select(AnswerClaim)
                        .where(
                            AnswerClaim.tenant_id == tenant_id,
                            AnswerClaim.message_id == message_id,
                        )
                        .order_by(AnswerClaim.claim_index.asc())
                    )
                )
                .scalars()
                .all()
            )
            if existing_lineage or existing_claims:
                claim_ids = [claim.id for claim in existing_claims]
                existing_links_map: dict[uuid.UUID, list[ClaimEvidenceLink]] = {
                    cid: [] for cid in claim_ids
                }
                if claim_ids:
                    existing_links = (
                        await self.db.execute(
                            select(ClaimEvidenceLink).where(
                                ClaimEvidenceLink.tenant_id == tenant_id,
                                ClaimEvidenceLink.claim_id.in_(claim_ids),
                            )
                        )
                    ).scalars().all()
                    for link in existing_links:
                        existing_links_map.setdefault(link.claim_id, []).append(link)
                return existing_lineage, existing_claims, existing_links_map

        citation_index_by_chunk: dict[str, int] = {}
        for item in citations:
            cid = str(item.get("chunkId") or "")
            if cid:
                citation_index_by_chunk[cid] = int(item.get("index", 0) or 0)

        lineage_by_citation_index: dict[int, AnswerEvidenceLineage] = {}
        all_lineage_rows: list[AnswerEvidenceLineage] = []
        versions_map = doc_versions or {}
        trust_map = doc_trust_statuses or {}

        for idx, chunk in enumerate(context, start=1):
            doc_uuid: uuid.UUID | None = None
            try:
                doc_uuid = uuid.UUID(str(chunk.document_id))
            except ValueError:
                doc_uuid = None
            chunk_idx = int((chunk.metadata or {}).get("chunk_index", idx - 1) or 0)
            doc_key = str(chunk.document_id)
            row = AnswerEvidenceLineage(
                id=uuid.uuid4(),
                tenant_id=tenant_id,
                conversation_id=conversation_id,
                message_id=message_id,
                document_id=doc_uuid,
                source_document_id=doc_key,
                chunk_id=str(chunk.chunk_id or f"ctx-{idx}"),
                chunk_index=chunk_idx,
                page_number=int(chunk.page_number or 1),
                citation_index=idx if str(chunk.chunk_id) in citation_index_by_chunk else idx,
                relevance_score=float(
                    chunk.rerank_score if chunk.rerank_score is not None else chunk.score
                ),
                evidence_status="ACTIVE",
                document_version=int(versions_map.get(doc_key, 1)),
                evidence_trust_status=str(trust_map.get(doc_key, "VERIFIED")),
            )
            lineage_by_citation_index[idx] = row
            all_lineage_rows.append(row)

        if cleve_claims is not None:
            claim_entries = [
                (
                    int(item.claim_index),
                    str(item.claim_text),
                    list(item.markers or item.supporting_chunk_indices or []),
                    str(item.cleve_status),
                    float(item.verification_score),
                    item.explanation,
                    str(item.evidence_trust_status or "VERIFIED"),
                    item.validated_text,
                )
                for item in cleve_claims
            ]
        else:
            extracted = _extract_claims(content)
            claim_entries = [
                (
                    claim_index,
                    claim_text,
                    markers,
                    "SUPPORTED",
                    1.0,
                    None,
                    "VERIFIED",
                    None,
                )
                for claim_index, (claim_text, markers) in enumerate(extracted, start=1)
            ]

        claim_rows: list[AnswerClaim] = []
        link_rows: list[ClaimEvidenceLink] = []
        links_by_claim: dict[uuid.UUID, list[ClaimEvidenceLink]] = {}
        now = utcnow()
        for (
            claim_index,
            claim_text,
            markers,
            cleve_status,
            verification_score,
            verification_explanation,
            evidence_trust_status,
            validated_text,
        ) in claim_entries:
            rele_status = (
                "UNSUPPORTED"
                if cleve_status in {"CONTRADICTED", "INSUFFICIENT_EVIDENCE"}
                else "VERIFIED"
            )
            claim_id = uuid.uuid4()
            claim = AnswerClaim(
                id=claim_id,
                tenant_id=tenant_id,
                conversation_id=conversation_id,
                message_id=message_id,
                claim_index=claim_index,
                claim_text=claim_text,
                verification_status=rele_status,
                cleve_status=cleve_status,
                verification_score=verification_score,
                verification_explanation=verification_explanation,
                evidence_trust_status=evidence_trust_status,
                regeneration_attempts=regeneration_attempts,
                validated_text=validated_text,
                revalidated_text=None,
                last_revalidated_at=now,
            )
            claim_rows.append(claim)

            linked_rows: list[AnswerEvidenceLineage] = []
            for marker in markers:
                if marker in lineage_by_citation_index:
                    linked_rows.append(lineage_by_citation_index[marker])
            if not linked_rows and all_lineage_rows:
                # If a claim omits an explicit [n] marker, bind it conservatively
                # to the answer's supporting chunks so revocation never leaves it hidden.
                linked_rows = list(all_lineage_rows)

            seen_lineage_ids: set[uuid.UUID] = set()
            per_claim_links: list[ClaimEvidenceLink] = []
            for lin in linked_rows:
                if lin.id in seen_lineage_ids:
                    continue
                seen_lineage_ids.add(lin.id)
                link = ClaimEvidenceLink(
                    id=uuid.uuid4(),
                    tenant_id=tenant_id,
                    claim_id=claim_id,
                    lineage_id=lin.id,
                    document_id=lin.document_id,
                    chunk_id=lin.chunk_id,
                )
                link_rows.append(link)
                per_claim_links.append(link)
            links_by_claim[claim_id] = per_claim_links

        if all_lineage_rows:
            self.db.add_all(all_lineage_rows)
        if claim_rows:
            self.db.add_all(claim_rows)
        if link_rows:
            self.db.add_all(link_rows)
        if all_lineage_rows or claim_rows or link_rows:
            await self.db.flush()
        return all_lineage_rows, claim_rows, links_by_claim

    async def serialize_created_message(
        self,
        *,
        tenant: Tenant,
        user: User,
        role: Role,
        message: Message,
        lineage_rows: list[AnswerEvidenceLineage],
        claim_rows: list[AnswerClaim],
        links_by_claim: dict[uuid.UUID, list[ClaimEvidenceLink]],
        has_conflicts: bool,
        preverified_live: bool = False,
    ) -> ChatMessageOut:
        """Fast post-commit return path reusing freshly persisted lineage rows.

        Performs ONE batched authorization query when supporting docs exist
        (unless ``preverified_live=True`` was just verified pre-commit in the
        same transaction) to fail closed against mid-generation revocations;
        falls back to full ``authorize_messages`` only if access changed.
        """
        candidate_doc_ids = {
            lin.source_document_id for lin in lineage_rows if lin.source_document_id
        }
        for cit in message.citations or []:
            doc_id = str(cit.get("documentId") or "")
            if doc_id:
                candidate_doc_ids.add(doc_id)

        if candidate_doc_ids and not preverified_live:
            allowed_doc_ids = await self.authorized_document_ids(
                tenant_id=tenant.id,
                user_id=user.id,
                role=role,
                candidate_doc_ids=candidate_doc_ids,
            )
            if not candidate_doc_ids.issubset(allowed_doc_ids):
                authorized = await self.authorize_messages(
                    tenant=tenant, user=user, role=role, messages=[message]
                )
                if authorized:
                    return authorized[0]

        out_claims = [
            self._serialize_claim(cl, links_by_claim.get(cl.id, []))
            for cl in claim_rows
        ]
        return ChatMessageOut(
            id=str(message.id),
            role="assistant",
            content=message.content,
            citations=message.citations,
            created_at=message.created_at,
            model=message.model,
            latency_ms=message.latency_ms,
            token_count=message.token_count,
            feedback=message.feedback,  # type: ignore[arg-type]
            revalidation_required=any(
                cl.verification_status == "REVALIDATION_REQUIRED" for cl in claim_rows
            ),
            has_conflicting_evidence=has_conflicts,
            revoked_citation_count=0,
            claims=out_claims or None,
        )

    async def authorize_messages(
        self,
        *,
        tenant: Tenant,
        user: User,
        role: Role,
        messages: list[Message],
    ) -> list[ChatMessageOut]:
        """Enforce CURRENT document access across stored conversation messages."""
        ordered = sorted(messages, key=lambda item: item.created_at)
        assistant_ids = [m.id for m in ordered if m.role == "assistant"]
        if not assistant_ids:
            return [self._serialize_plain(m) for m in ordered]

        lineage_rows = list(
            (
                await self.db.execute(
                    select(AnswerEvidenceLineage).where(
                        AnswerEvidenceLineage.tenant_id == tenant.id,
                        AnswerEvidenceLineage.message_id.in_(assistant_ids),
                    )
                )
            )
            .scalars()
            .all()
        )
        claim_rows = list(
            (
                await self.db.execute(
                    select(AnswerClaim)
                    .where(
                        AnswerClaim.tenant_id == tenant.id,
                        AnswerClaim.message_id.in_(assistant_ids),
                    )
                    .order_by(AnswerClaim.claim_index.asc())
                )
            )
            .scalars()
            .all()
        )
        claim_ids = [c.id for c in claim_rows]
        link_rows: list[ClaimEvidenceLink] = []
        if claim_ids:
            link_rows = list(
                (
                    await self.db.execute(
                        select(ClaimEvidenceLink).where(
                            ClaimEvidenceLink.tenant_id == tenant.id,
                            ClaimEvidenceLink.claim_id.in_(claim_ids),
                        )
                    )
                )
                .scalars()
                .all()
            )

        candidate_doc_ids: set[str] = set()
        for lin in lineage_rows:
            candidate_doc_ids.add(lin.source_document_id)
        for msg in ordered:
            for cit in msg.citations or []:
                doc_id = str(cit.get("documentId") or "")
                if doc_id:
                    candidate_doc_ids.add(doc_id)

        doc_states = await self._authorized_document_states(
            tenant_id=tenant.id,
            user_id=user.id,
            role=role,
            candidate_doc_ids=candidate_doc_ids,
        )
        allowed_doc_ids = set(doc_states)
        conflicted_doc_ids = await self._conflicted_document_ids(
            tenant_id=tenant.id, candidate_doc_ids=allowed_doc_ids
        )

        lineage_by_msg: dict[uuid.UUID, list[AnswerEvidenceLineage]] = {}
        for lin in lineage_rows:
            lineage_by_msg.setdefault(lin.message_id, []).append(lin)

        claims_by_msg: dict[uuid.UUID, list[AnswerClaim]] = {}
        for cl in claim_rows:
            claims_by_msg.setdefault(cl.message_id, []).append(cl)

        links_by_claim: dict[uuid.UUID, list[ClaimEvidenceLink]] = {}
        for lk in link_rows:
            links_by_claim.setdefault(lk.claim_id, []).append(lk)

        results: list[ChatMessageOut] = []
        for msg in ordered:
            if msg.role != "assistant":
                results.append(self._serialize_plain(msg))
                continue

            msg_lineage = lineage_by_msg.get(msg.id, [])
            msg_claims = claims_by_msg.get(msg.id, [])
            raw_citations = list(msg.citations or [])

            revoked_doc_ids = sorted(
                {
                    lin.source_document_id
                    for lin in msg_lineage
                    if lin.source_document_id not in allowed_doc_ids
                }
                | {
                    str(cit.get("documentId") or "")
                    for cit in raw_citations
                    if cit.get("documentId")
                    and str(cit.get("documentId")) not in allowed_doc_ids
                }
            )
            stale_doc_ids = sorted(
                {
                    lin.source_document_id
                    for lin in msg_lineage
                    if lin.source_document_id in doc_states
                    and self._is_lineage_stale(lin, doc_states[lin.source_document_id])
                }
            )
            stale_set = set(stale_doc_ids)
            authorized_citations = [
                cit
                for cit in raw_citations
                if str(cit.get("documentId") or "") in allowed_doc_ids
                and str(cit.get("documentId") or "") not in stale_set
            ]
            revoked_citation_count = len(
                [
                    cit
                    for cit in raw_citations
                    if str(cit.get("documentId") or "") not in allowed_doc_ids
                ]
            )

            if not revoked_doc_ids and not stale_doc_ids:
                out_claims = [
                    self._serialize_claim(
                        cl, links_by_claim.get(cl.id, []), allowed_doc_ids
                    )
                    for cl in msg_claims
                ]
                results.append(
                    ChatMessageOut(
                        id=str(msg.id),
                        role="assistant",
                        content=msg.content,
                        citations=msg.citations,
                        created_at=msg.created_at,
                        model=msg.model,
                        latency_ms=msg.latency_ms,
                        token_count=msg.token_count,
                        feedback=msg.feedback,  # type: ignore[arg-type]
                        revalidation_required=any(
                            cl.verification_status
                            in {"REVALIDATION_REQUIRED", "REVOKED_EVIDENCE"}
                            for cl in msg_claims
                        ),
                        has_conflicting_evidence=any(
                            lin.source_document_id in conflicted_doc_ids
                            for lin in msg_lineage
                        ),
                        revoked_citation_count=0,
                        claims=out_claims or None,
                    )
                )
                continue

            # Supporting evidence was revoked, removed, updated, or trust-downgraded:
            # fail closed on affected/unlinked claims and sanitize citations/text.
            serialized_claims: list[AnswerClaimOut] = []
            safe_parts: list[str] = []
            revalidation_needed = False

            for cl in msg_claims:
                links = links_by_claim.get(cl.id, [])
                linked_docs = [
                    str(lk.document_id) if lk.document_id else "" for lk in links
                ]
                has_revoked_link = (
                    (not linked_docs and bool(revoked_doc_ids))
                    or any(not doc_id or doc_id not in allowed_doc_ids for doc_id in linked_docs)
                )
                has_stale_link = (not has_revoked_link) and (
                    (not linked_docs and bool(stale_doc_ids))
                    or any(doc_id in stale_set for doc_id in linked_docs)
                )
                effective_status = cl.verification_status
                if has_revoked_link:
                    if effective_status not in {"REVOKED_EVIDENCE", "UNSUPPORTED"}:
                        effective_status = "REVALIDATION_REQUIRED"
                    revalidation_needed = True
                    safe_parts.append(
                        "[Claim unavailable because supporting document access was revoked.]"
                        if effective_status == "REVOKED_EVIDENCE"
                        else (
                            "[Claim unavailable: access to supporting evidence was revoked; "
                            "revalidation required.]"
                        )
                    )
                    serialized_claims.append(
                        self._redacted_claim_out(
                            cl,
                            links=links,
                            allowed_doc_ids=allowed_doc_ids,
                            effective_status=effective_status,
                            reason="revoked",
                        )
                    )
                elif has_stale_link:
                    effective_status = "REVALIDATION_REQUIRED"
                    revalidation_needed = True
                    safe_parts.append(
                        "[Claim requires revalidation: supporting document version or "
                        "trust status changed.]"
                    )
                    serialized_claims.append(
                        self._redacted_claim_out(
                            cl,
                            links=links,
                            allowed_doc_ids=allowed_doc_ids,
                            effective_status=effective_status,
                            reason="stale",
                        )
                    )
                else:
                    if effective_status == "REVALIDATION_REQUIRED":
                        revalidation_needed = True
                        safe_parts.append(
                            "[Claim unavailable: access to supporting evidence was revoked; "
                            "revalidation required.]"
                            if revoked_doc_ids
                            else "[Claim requires revalidation: supporting document version or "
                            "trust status changed.]"
                        )
                    elif effective_status == "UNSUPPORTED":
                        safe_parts.append(
                            cl.revalidated_text
                            or (
                                "[Claim unsupported after evidence revocation.]"
                                if revoked_doc_ids
                                else "[Claim unsupported by currently authorized evidence.]"
                            )
                        )
                    elif effective_status == "REVOKED_EVIDENCE":
                        revalidation_needed = True
                        safe_parts.append(
                            "[Claim unavailable because supporting document access was revoked.]"
                        )
                    else:
                        safe_parts.append(cl.revalidated_text or cl.claim_text)
                    serialized_claims.append(
                        self._serialize_claim(cl, links, allowed_doc_ids)
                    )

            if not msg_claims:
                # Fallback if message predates claims table: fail closed without leaking.
                revalidation_needed = True
                safe_content = (
                    "Access to one or more documents supporting this answer has been revoked. "
                    "Please revalidate this response against your currently authorized documents."
                    if revoked_doc_ids
                    else "Supporting document versions or trust status changed since this answer "
                    "was generated. Please revalidate this response."
                )
            else:
                safe_content = " ".join(safe_parts)

            results.append(
                ChatMessageOut(
                    id=str(msg.id),
                    role="assistant",
                    content=safe_content,
                    citations=authorized_citations,
                    created_at=msg.created_at,
                    model=msg.model,
                    latency_ms=msg.latency_ms,
                    token_count=msg.token_count,
                    feedback=msg.feedback,  # type: ignore[arg-type]
                    revalidation_required=revalidation_needed,
                    revoked_citation_count=max(revoked_citation_count, len(revoked_doc_ids)),
                    claims=serialized_claims or None,
                )
            )
        return results

    async def get_message_lineage(
        self,
        *,
        tenant: Tenant,
        user: User,
        role: Role,
        message_id: uuid.UUID,
    ) -> MessageLineageOut:
        resolved = await self.conversation_repo.get_message(tenant.id, message_id)
        if resolved is None:
            raise NotFoundError("MESSAGE_NOT_FOUND")
        message, conversation = resolved
        if conversation.user_id != user.id:
            raise NotFoundError("MESSAGE_NOT_FOUND")

        lineage_rows, claim_rows, links_by_claim = await self._load_message_lineage_data(
            tenant_id=tenant.id, message_id=message.id
        )
        doc_states = await self._authorized_document_states(
            tenant_id=tenant.id,
            user_id=user.id,
            role=role,
            candidate_doc_ids=[lin.source_document_id for lin in lineage_rows],
        )
        allowed_docs = set(doc_states)
        doc_names = await self._document_names(
            tenant_id=tenant.id, doc_ids=allowed_docs
        )

        revoked_docs = sorted(
            {
                lin.source_document_id
                for lin in lineage_rows
                if lin.source_document_id not in allowed_docs
            }
        )
        stale_docs = sorted(
            {
                lin.source_document_id
                for lin in lineage_rows
                if lin.source_document_id in doc_states
                and self._is_lineage_stale(lin, doc_states[lin.source_document_id])
            }
        )
        stale_set = set(stale_docs)
        lineage_out = [
            self._serialize_lineage_row(
                lin,
                authorized=(lin.source_document_id in allowed_docs),
                doc_names=doc_names,
            )
            for lin in lineage_rows
        ]
        claims_out: list[AnswerClaimOut] = []
        revalidation_required = False
        for cl in claim_rows:
            links = links_by_claim.get(cl.id, [])
            linked_docs = [str(lk.document_id) if lk.document_id else "" for lk in links]
            has_revoked = (
                (not linked_docs and bool(revoked_docs))
                or any(not d or d not in allowed_docs for d in linked_docs)
            )
            has_stale = (not has_revoked) and (
                (not linked_docs and bool(stale_docs))
                or any(d in stale_set for d in linked_docs)
            )
            eff_status = cl.verification_status
            if has_revoked:
                if eff_status not in {"REVOKED_EVIDENCE", "UNSUPPORTED"}:
                    eff_status = "REVALIDATION_REQUIRED"
                revalidation_required = True
                claims_out.append(
                    self._redacted_claim_out(
                        cl,
                        links=links,
                        allowed_doc_ids=allowed_docs,
                        effective_status=eff_status,
                        reason="revoked",
                    )
                )
            elif has_stale:
                eff_status = "REVALIDATION_REQUIRED"
                revalidation_required = True
                claims_out.append(
                    self._redacted_claim_out(
                        cl,
                        links=links,
                        allowed_doc_ids=allowed_docs,
                        effective_status=eff_status,
                        reason="stale",
                    )
                )
            else:
                if eff_status in {"REVALIDATION_REQUIRED", "REVOKED_EVIDENCE"}:
                    revalidation_required = True
                claims_out.append(self._serialize_claim(cl, links, allowed_docs))
        conflicted_docs = await self._conflicted_document_ids(
            tenant_id=tenant.id, candidate_doc_ids=allowed_docs
        )
        return MessageLineageOut(
            message_id=str(message.id),
            conversation_id=str(conversation.id),
            revalidation_required=revalidation_required or bool(revoked_docs) or bool(stale_docs),
            has_conflicting_evidence=any(
                lin.source_document_id in conflicted_docs for lin in lineage_rows
            ),
            revoked_document_ids=revoked_docs,
            lineage=lineage_out,
            claims=claims_out,
        )

    async def revalidate_message(
        self,
        *,
        tenant: Tenant,
        user: User,
        role: Role,
        message_id: uuid.UUID,
        ip_address: str | None = None,
        user_agent: str | None = None,
    ) -> MessageRevalidationOut:
        resolved = await self.conversation_repo.get_message(tenant.id, message_id)
        if resolved is None:
            raise NotFoundError("MESSAGE_NOT_FOUND")
        message, conversation = resolved
        if conversation.user_id != user.id:
            raise NotFoundError("MESSAGE_NOT_FOUND")

        lineage_rows, claim_rows, links_by_claim = await self._load_message_lineage_data(
            tenant_id=tenant.id, message_id=message.id
        )
        doc_states = await self._authorized_document_states(
            tenant_id=tenant.id,
            user_id=user.id,
            role=role,
            candidate_doc_ids=[lin.source_document_id for lin in lineage_rows],
        )
        allowed_docs = set(doc_states)
        stale_docs = {
            lin.source_document_id
            for lin in lineage_rows
            if lin.source_document_id in doc_states
            and self._is_lineage_stale(lin, doc_states[lin.source_document_id])
        }

        # Locate originating user question for context.
        prior_question = ""
        for item in sorted(conversation.messages, key=lambda m: m.created_at):
            if item.created_at <= message.created_at and item.role == "user":
                prior_question = item.content

        for lin in lineage_rows:
            if lin.source_document_id not in allowed_docs:
                lin.evidence_status = "REVOKED"
            else:
                lin.evidence_status = "ACTIVE"

        existing_citations = [
            cit
            for cit in (message.citations or [])
            if str(cit.get("documentId") or "") in allowed_docs
            and str(cit.get("documentId") or "") not in stale_docs
        ]
        collection_names: dict[str, str] = {}

        affected_count = 0
        revalidated_count = 0
        unsupported_count = 0
        final_parts: list[str] = []
        new_citations: list[dict[str, Any]] = list(existing_citations)
        seen_chunk_ids = {str(c.get("chunkId") or "") for c in new_citations if c.get("chunkId")}

        for cl in claim_rows:
            links = links_by_claim.get(cl.id, [])
            linked_docs = [str(lk.document_id) if lk.document_id else "" for lk in links]
            claim_revoked = (
                (
                    not linked_docs
                    and any(lin.source_document_id not in allowed_docs for lin in lineage_rows)
                )
                or any(not d or d not in allowed_docs for d in linked_docs)
            )
            claim_stale = (not claim_revoked) and (
                (not linked_docs and bool(stale_docs))
                or any(d in stale_docs for d in linked_docs)
            )
            if (
                not claim_revoked
                and not claim_stale
                and cl.verification_status == "VERIFIED"
            ):
                final_parts.append(cl.revalidated_text or cl.claim_text)
                continue

            affected_count += 1
            excluded_doc_ids = {
                lin.source_document_id
                for lin in lineage_rows
                if lin.source_document_id not in allowed_docs
            }
            alt_chunks = await self._find_alternative_authorized_chunks(
                tenant=tenant,
                user=user,
                role=role,
                conversation=conversation,
                query=(cl.claim_text or prior_question).strip(),
                excluded_doc_ids=excluded_doc_ids,
            )
            if alt_chunks:
                new_text, used_chunks = await self._revalidate_claim_with_chunks(
                    claim_text=cl.claim_text,
                    question=prior_question,
                    chunks=alt_chunks,
                )
            else:
                new_text, used_chunks = None, []

            now = utcnow()
            if new_text and used_chunks:
                cl.verification_status = "VERIFIED"
                cl.revalidated_text = new_text
                cl.last_revalidated_at = now
                revalidated_count += 1
                final_parts.append(new_text)

                if not collection_names:
                    collection_names = await self._collection_names(tenant.id, used_chunks)

                for chunk in used_chunks:
                    doc_uuid: uuid.UUID | None = None
                    try:
                        doc_uuid = uuid.UUID(str(chunk.document_id))
                    except ValueError:
                        doc_uuid = None
                    next_index = len(new_citations) + 1
                    live_state = doc_states.get(str(chunk.document_id), (1, "VERIFIED"))
                    new_lin = AnswerEvidenceLineage(
                        tenant_id=tenant.id,
                        conversation_id=conversation.id,
                        message_id=message.id,
                        document_id=doc_uuid,
                        source_document_id=str(chunk.document_id),
                        chunk_id=str(chunk.chunk_id),
                        chunk_index=int((chunk.metadata or {}).get("chunk_index", 0) or 0),
                        page_number=int(chunk.page_number or 1),
                        citation_index=next_index,
                        relevance_score=float(
                            chunk.rerank_score
                            if chunk.rerank_score is not None
                            else chunk.score
                        ),
                        evidence_status="ACTIVE",
                        document_version=live_state[0],
                        evidence_trust_status=live_state[1],
                    )
                    self.db.add(new_lin)
                    await self.db.flush()
                    self.db.add(
                        ClaimEvidenceLink(
                            tenant_id=tenant.id,
                            claim_id=cl.id,
                            lineage_id=new_lin.id,
                            document_id=doc_uuid,
                            chunk_id=str(chunk.chunk_id),
                        )
                    )
                    if str(chunk.chunk_id) not in seen_chunk_ids:
                        seen_chunk_ids.add(str(chunk.chunk_id))
                        built = build_citations("[1]", [chunk], collection_names)
                        if built:
                            built[0]["index"] = next_index
                            new_citations.append(built[0])
            else:
                cl.verification_status = "UNSUPPORTED"
                cl.cleve_status = "INSUFFICIENT_EVIDENCE"
                cl.validated_text = None
                if claim_revoked:
                    cl.claim_text = "[Redacted: supporting access revoked]"
                cl.revalidated_text = (
                    "Claim unavailable: supporting document access was revoked and "
                    "insufficient authorized alternative evidence exists."
                )
                cl.last_revalidated_at = now
                unsupported_count += 1
                final_parts.append(cl.revalidated_text)

        for lin in lineage_rows:
            if lin.source_document_id in stale_docs:
                lin_ver, lin_trust = doc_states[lin.source_document_id]
                lin.document_version = lin_ver
                lin.evidence_trust_status = lin_trust

        updated_content = (
            " ".join(final_parts)
            if final_parts
            else "No currently authorized evidence remains for this answer."
        )
        message.content = updated_content
        message.citations = new_citations

        await self.audit.log(
            user=user,
            tenant=tenant,
            action="EVIDENCE_REVALIDATED",
            resource_type="conversation",
            resource_id=conversation.id,
            resource_label=conversation.title,
            ip_address=ip_address,
            user_agent=user_agent,
            metadata={
                "message_id": str(message.id),
                "affected_claims": str(affected_count),
                "revalidated_claims": str(revalidated_count),
                "unsupported_claims": str(unsupported_count),
            },
        )
        await self.db.commit()

        # Reload refreshed lineage + claims cleanly.
        lineage_rows, claim_rows, links_by_claim = await self._load_message_lineage_data(
            tenant_id=tenant.id, message_id=message.id
        )
        allowed_after = await self.authorized_document_ids(
            tenant_id=tenant.id,
            user_id=user.id,
            role=role,
            candidate_doc_ids=[lin.source_document_id for lin in lineage_rows],
        )
        doc_names = await self._document_names(tenant_id=tenant.id, doc_ids=allowed_after)
        return MessageRevalidationOut(
            message_id=str(message.id),
            conversation_id=str(conversation.id),
            content=updated_content,
            citations=new_citations,
            revalidation_required=False,
            affected_claims_count=affected_count,
            revalidated_claims_count=revalidated_count,
            unsupported_claims_count=unsupported_count,
            claims=[
                (
                    self._redacted_claim_out(
                        cl,
                        links=links_by_claim.get(cl.id, []),
                        allowed_doc_ids=allowed_after,
                        effective_status=cl.verification_status,
                        reason="revoked",
                    )
                    if cl.verification_status == "UNSUPPORTED"
                    and any(
                        not lk.document_id or str(lk.document_id) not in allowed_after
                        for lk in links_by_claim.get(cl.id, [])
                    )
                    else self._serialize_claim(
                        cl, links_by_claim.get(cl.id, []), allowed_after
                    )
                )
                for cl in claim_rows
            ],
            lineage=[
                self._serialize_lineage_row(
                    lin,
                    authorized=(lin.source_document_id in allowed_after),
                    doc_names=doc_names,
                )
                for lin in lineage_rows
            ],
        )

    async def _find_alternative_authorized_chunks(
        self,
        *,
        tenant: Tenant,
        user: User,
        role: Role,
        conversation: Conversation,
        query: str,
        excluded_doc_ids: set[str],
    ) -> list[RetrievedChunk]:
        if self.settings is None or self.vector_store is None:
            return []
        retriever = get_retriever(
            self.settings, db=self.db, vector_store=self.vector_store
        )
        collection_ids = (
            [str(conversation.collection_id)] if conversation.collection_id else None
        )
        try:
            chunks = await retriever.retrieve(
                query=query[:500] or conversation.title,
                tenant_id=str(tenant.id),
                user_id=str(user.id),
                collection_ids=collection_ids,
                top_k=5,
                role=role,
            )
        except Exception:
            logger.warning("Alternative retrieval failed during claim revalidation", exc_info=True)
            return []
        authorized = await self.filter_authorized_chunks(
            tenant_id=tenant.id, user_id=user.id, role=role, chunks=chunks
        )
        return [c for c in authorized if c.document_id not in excluded_doc_ids]

    async def _revalidate_claim_with_chunks(
        self,
        *,
        claim_text: str,
        question: str,
        chunks: list[RetrievedChunk],
    ) -> tuple[str | None, list[RetrievedChunk]]:
        claim_terms = _meaningful_terms(claim_text)
        min_overlap = 1 if len(claim_terms) <= 2 else 2
        matching_chunks = [
            chunk
            for chunk in chunks
            if len(claim_terms & _meaningful_terms(chunk.text)) >= min_overlap
        ]
        if not matching_chunks:
            return None, []

        bounded = bound_context(matching_chunks, max_chunks=3)
        if self.settings and self.settings.llm_provider:
            try:
                provider = get_llm_provider(self.settings)
                prompt = (
                    f"Revalidate this statement using ONLY the supplied authorized passages. "
                    f"If insufficient, reply exactly 'INSUFFICIENT_EVIDENCE'.\n"
                    f"Question: {question}\nStatement: {claim_text}"
                )
                result = await provider.generate(
                    system=SYSTEM_PROMPT, prompt=prompt, context=bounded, max_tokens=256
                )
                text = (result.content or "").strip()
                if not text or "INSUFFICIENT_EVIDENCE" in text.upper():
                    return None, []
                return text, bounded
            except Exception:
                logger.warning(
                    "LLM revalidation failed; checking extractive grounding",
                    exc_info=True,
                )

        # Deterministic extractive grounding from highest-overlap authorized passage.
        top_chunk = bounded[0]
        snippet = " ".join((top_chunk.text or "").strip().split())
        if len(snippet) > 220:
            snippet = snippet[:217].rstrip() + "..."
        msg_text = (
            f"Based on currently authorized evidence ({top_chunk.filename}): {snippet}"
        )
        return msg_text, [top_chunk]

    async def _load_message_lineage_data(
        self, *, tenant_id: uuid.UUID, message_id: uuid.UUID
    ) -> tuple[
        list[AnswerEvidenceLineage],
        list[AnswerClaim],
        dict[uuid.UUID, list[ClaimEvidenceLink]],
    ]:
        lineage_rows = list(
            (
                await self.db.execute(
                    select(AnswerEvidenceLineage)
                    .where(
                        AnswerEvidenceLineage.tenant_id == tenant_id,
                        AnswerEvidenceLineage.message_id == message_id,
                    )
                    .order_by(AnswerEvidenceLineage.created_at.asc())
                )
            )
            .scalars()
            .all()
        )
        claim_rows = list(
            (
                await self.db.execute(
                    select(AnswerClaim)
                    .where(
                        AnswerClaim.tenant_id == tenant_id,
                        AnswerClaim.message_id == message_id,
                    )
                    .order_by(AnswerClaim.claim_index.asc())
                )
            )
            .scalars()
            .all()
        )
        links_by_claim: dict[uuid.UUID, list[ClaimEvidenceLink]] = {}
        if claim_rows:
            link_rows = (
                await self.db.execute(
                    select(ClaimEvidenceLink).where(
                        ClaimEvidenceLink.tenant_id == tenant_id,
                        ClaimEvidenceLink.claim_id.in_([c.id for c in claim_rows]),
                    )
                )
            ).scalars().all()
            for lk in link_rows:
                links_by_claim.setdefault(lk.claim_id, []).append(lk)
        return lineage_rows, claim_rows, links_by_claim

    async def _conflicted_document_ids(
        self, *, tenant_id: uuid.UUID, candidate_doc_ids: set[str]
    ) -> set[str]:
        uuids: list[uuid.UUID] = []
        for raw_id in candidate_doc_ids:
            try:
                uuids.append(uuid.UUID(raw_id))
            except ValueError:
                continue
        if not uuids:
            return set()
        rows = (
            await self.db.execute(
                select(KnowledgeConflict.doc_a_id, KnowledgeConflict.doc_b_id).where(
                    KnowledgeConflict.tenant_id == tenant_id,
                    KnowledgeConflict.review_status == "OPEN",
                    (KnowledgeConflict.doc_a_id.in_(uuids))
                    | (KnowledgeConflict.doc_b_id.in_(uuids)),
                )
            )
        ).all()
        flagged: set[str] = set()
        for doc_a, doc_b in rows:
            if doc_a and str(doc_a) in candidate_doc_ids:
                flagged.add(str(doc_a))
            if doc_b and str(doc_b) in candidate_doc_ids:
                flagged.add(str(doc_b))
        return flagged

    async def _document_names(
        self, *, tenant_id: uuid.UUID, doc_ids: set[str]
    ) -> dict[str, str]:
        uuids: list[uuid.UUID] = []
        for raw in doc_ids:
            try:
                uuids.append(uuid.UUID(raw))
            except ValueError:
                continue
        if not uuids:
            return {}
        rows = (
            await self.db.execute(
                select(Document.id, Document.name).where(
                    Document.tenant_id == tenant_id, Document.id.in_(uuids)
                )
            )
        ).all()
        return {str(doc_id): name for doc_id, name in rows}

    async def _collection_names(
        self, tenant_id: uuid.UUID, chunks: list[RetrievedChunk]
    ) -> dict[str, str]:
        ids: set[uuid.UUID] = set()
        for chunk in chunks:
            if chunk.collection_id:
                try:
                    ids.add(uuid.UUID(str(chunk.collection_id)))
                except ValueError:
                    continue
        if not ids:
            return {}
        rows = (
            await self.db.execute(
                select(Collection.id, Collection.name).where(
                    Collection.tenant_id == tenant_id, Collection.id.in_(list(ids))
                )
            )
        ).all()
        return {str(cid): name for cid, name in rows}

    @staticmethod
    def _is_lineage_stale(
        lin: AnswerEvidenceLineage, live_state: tuple[int, str]
    ) -> bool:
        live_ver, live_trust = live_state
        lin_ver = int(getattr(lin, "document_version", 1) or 1)
        lin_trust = str(getattr(lin, "evidence_trust_status", "VERIFIED") or "VERIFIED")
        if lin_ver != live_ver:
            return True
        if lin_trust in {"VERIFIED", "APPROVED"} and live_trust not in {"VERIFIED", "APPROVED"}:
            return True
        if live_trust in {
            "QUARANTINED",
            "BLOCKED",
            "POISONED",
            "REJECTED",
            "ANALYSIS_FAILED",
            "DELETING",
            "SUSPICIOUS",
            "RESTRICTED",
        }:
            return True
        return False

    @staticmethod
    def _redacted_claim_out(
        claim: AnswerClaim,
        *,
        links: list[ClaimEvidenceLink],
        allowed_doc_ids: set[str],
        effective_status: str,
        reason: str,
    ) -> AnswerClaimOut:
        is_revoked = reason == "revoked"
        placeholder = (
            "[Redacted: supporting access revoked]"
            if is_revoked
            else "[Stale: supporting evidence changed; revalidation required.]"
        )
        explanation = (
            "Supporting document access was revoked; revalidation required."
            if is_revoked
            else (
                "Supporting document version or trust status changed since generation; "
                "revalidation required."
            )
        )
        return AnswerClaimOut(
            id=str(claim.id),
            claim_index=claim.claim_index,
            claim_text=placeholder,
            verification_status=effective_status,  # type: ignore[arg-type]
            cleve_status="INSUFFICIENT_EVIDENCE",
            verification_score=0.0,
            verification_explanation=explanation,
            evidence_trust_status="REVOKED" if is_revoked else "STALE",
            regeneration_attempts=int(getattr(claim, "regeneration_attempts", 0) or 0),
            validated_text=None,
            revalidated_text=None,
            last_revalidated_at=claim.last_revalidated_at,
            supporting_document_ids=[
                str(lk.document_id)
                for lk in links
                if lk.document_id and str(lk.document_id) in allowed_doc_ids
            ],
            supporting_chunk_ids=[
                lk.chunk_id
                for lk in links
                if lk.document_id and str(lk.document_id) in allowed_doc_ids
            ],
        )

    @staticmethod
    def _serialize_plain(message: Message) -> ChatMessageOut:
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

    @staticmethod
    def _serialize_claim(
        claim: AnswerClaim,
        links: list[ClaimEvidenceLink],
        allowed_docs: set[str] | None = None,
    ) -> AnswerClaimOut:
        doc_ids = [
            str(lk.document_id)
            for lk in links
            if lk.document_id
            and (allowed_docs is None or str(lk.document_id) in allowed_docs)
        ]
        chunk_ids = [
            lk.chunk_id
            for lk in links
            if allowed_docs is None
            or (lk.document_id and str(lk.document_id) in allowed_docs)
        ]
        return AnswerClaimOut(
            id=str(claim.id),
            claim_index=claim.claim_index,
            claim_text=claim.claim_text,
            verification_status=claim.verification_status,  # type: ignore[arg-type]
            cleve_status=claim.cleve_status,  # type: ignore[arg-type]
            verification_score=float(getattr(claim, "verification_score", 1.0) or 0.0),
            verification_explanation=getattr(claim, "verification_explanation", None),
            evidence_trust_status=str(
                getattr(claim, "evidence_trust_status", "VERIFIED") or "VERIFIED"
            ),
            regeneration_attempts=int(
                getattr(claim, "regeneration_attempts", 0) or 0
            ),
            validated_text=getattr(claim, "validated_text", None),
            revalidated_text=claim.revalidated_text,
            last_revalidated_at=claim.last_revalidated_at,
            supporting_document_ids=doc_ids,
            supporting_chunk_ids=chunk_ids,
        )

    @staticmethod
    def _serialize_lineage_row(
        lin: AnswerEvidenceLineage,
        *,
        authorized: bool,
        doc_names: dict[str, str],
    ) -> EvidenceLineageOut:
        ev_status = (
            "DELETED"
            if lin.evidence_status == "DELETED"
            else ("ACTIVE" if authorized else "REVOKED")
        )
        return EvidenceLineageOut(
            id=str(lin.id),
            message_id=str(lin.message_id),
            document_id=str(lin.document_id) if lin.document_id else None,
            source_document_id=lin.source_document_id,
            document_name=(
                doc_names.get(lin.source_document_id)
                if authorized
                else ("[Deleted document]" if ev_status == "DELETED" else "[Revoked document]")
            ),
            chunk_id=lin.chunk_id if authorized else "[redacted]",
            chunk_index=lin.chunk_index,
            page_number=lin.page_number,
            citation_index=lin.citation_index,
            relevance_score=lin.relevance_score,
            evidence_status=ev_status,  # type: ignore[arg-type]
            document_version=int(getattr(lin, "document_version", 1) or 1),
            evidence_trust_status=str(
                getattr(lin, "evidence_trust_status", "VERIFIED") or "VERIFIED"
            ),
            authorized_for_viewer=authorized,
            created_at=lin.created_at,
        )
