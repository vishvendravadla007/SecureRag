"""RELE Transactional Outbox processor and restart-safe background worker.

Synchronizes committed database permission changes with derived subsystems:
- Qdrant: non-destructive ``revoked_user_ids`` payload metadata ACL updates
  (shared document vectors are NEVER deleted when one user is revoked)
- Cache: invalidates affected user/document entries in ``ReleCacheService``
- Evidence Lineage: flags affected user's supporting evidence/claims
- Audit Logs: records processing outcomes and failures cleanly
- Backblaze B2 / file storage: preserved untouched for authorized users

Critical invariant: PostgreSQL holds the authoritative ``REVOKED`` permission
before this processor ever runs, so even if derived synchronization fails and
enters retry state, unauthorized access is blocked immediately.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from contextlib import suppress
from datetime import timedelta
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.models import (
    AnswerClaim,
    AnswerEvidenceLineage,
    AuditLog,
    ClaimEvidenceLink,
    Conversation,
    Document,
    DocumentPermission,
    RevocationEvent,
    utcnow,
)
from app.schemas.rele import RevocationEventOut, RevocationProcessSummaryOut
from app.services.rag.base import VectorStore
from app.services.rele_cache import ReleCacheService

logger = logging.getLogger("securerag.rele.worker")


def serialize_revocation_event(event: RevocationEvent) -> RevocationEventOut:
    return RevocationEventOut(
        id=str(event.id),
        tenant_id=str(event.tenant_id),
        document_id=str(event.document_id),
        affected_user_id=str(event.affected_user_id),
        actor_user_id=str(event.actor_user_id) if event.actor_user_id else None,
        event_type=event.event_type,
        status=event.status,  # type: ignore[arg-type]
        attempts=event.attempts,
        max_attempts=event.max_attempts,
        last_error=event.last_error,
        created_at=event.created_at,
        processed_at=event.processed_at,
        payload=event.payload or {},
    )


class RevocationOutboxProcessor:
    """Idempotent, retry-capable outbox processor for revocation events."""

    def __init__(
        self,
        db: AsyncSession,
        *,
        vector_store: VectorStore | None = None,
        cache: ReleCacheService | None = None,
    ) -> None:
        self.db = db
        self.vector_store = vector_store
        self.cache = cache

    async def process_event(
        self,
        event_id: uuid.UUID,
        *,
        force_retry: bool = False,
    ) -> RevocationEvent | None:
        event = (
            await self.db.execute(
                select(RevocationEvent).where(RevocationEvent.id == event_id)
            )
        ).scalar_one_or_none()
        if event is None:
            return None
        if event.status == "COMPLETED" and not force_retry:
            return event
        if event.attempts >= event.max_attempts and not force_retry:
            return event

        now = utcnow()
        event.status = "PROCESSING"
        event.attempts = int(event.attempts or 0) + 1
        await self.db.flush()

        try:
            revoked_users = await self._current_revoked_user_ids(
                tenant_id=event.tenant_id, document_id=event.document_id
            )
            doc_row = (
                await self.db.execute(
                    select(Document.name).where(
                        Document.tenant_id == event.tenant_id,
                        Document.id == event.document_id,
                    )
                )
            ).scalar_one_or_none()

            qdrant_synced = False
            if self.vector_store is not None:
                await self.vector_store.sync_document_access(
                    tenant_id=str(event.tenant_id),
                    document_id=str(event.document_id),
                    revoked_user_ids=revoked_users,
                )
                qdrant_synced = True

            cache_invalidated = 0
            if self.cache is not None:
                cache_invalidated = await self.cache.invalidate_user_document(
                    tenant_id=str(event.tenant_id),
                    user_id=str(event.affected_user_id),
                    document_id=str(event.document_id),
                )

            lineage_updated = await self._sync_lineage_state(event)

            event.status = "COMPLETED"
            event.processed_at = utcnow()
            event.last_error = None
            event.next_retry_at = None
            event.payload = {
                **(event.payload or {}),
                "qdrant_synced": qdrant_synced,
                "revoked_user_count": len(revoked_users),
                "cache_invalidated": cache_invalidated,
                "lexical_enforced": True,
                "storage_preserved": True,
                "lineage_updated": lineage_updated,
            }

            self.db.add(
                AuditLog(
                    tenant_id=event.tenant_id,
                    user_id=event.actor_user_id,
                    action="REVOCATION_EVENT_PROCESSED",
                    resource_type="document",
                    resource_id=str(event.document_id),
                    resource_label=doc_row or str(event.document_id),
                    status="success",
                    metadata_={
                        "event_id": str(event.id),
                        "event_type": event.event_type,
                        "affected_user_id": str(event.affected_user_id),
                        "attempts": str(event.attempts),
                        "qdrant_synced": str(qdrant_synced),
                    },
                )
            )
            await self.db.commit()
            return event

        except Exception as exc:  # noqa: BLE001 - capture failure cleanly for retry
            logger.warning(
                "RELE outbox sync failed for event %s (attempt %s): %s",
                event.id,
                event.attempts,
                exc,
            )
            error_text = f"{type(exc).__name__}: {exc}"[:1000]
            backoff_seconds = min(300, 2 ** min(event.attempts, 8))
            event.status = "FAILED"
            event.last_error = error_text
            event.next_retry_at = (
                now + timedelta(seconds=backoff_seconds)
                if event.attempts < event.max_attempts
                else None
            )
            event.payload = {
                **(event.payload or {}),
                "last_failed_attempt": event.attempts,
            }
            self.db.add(
                AuditLog(
                    tenant_id=event.tenant_id,
                    user_id=event.actor_user_id,
                    action="REVOCATION_SYNC_FAILED",
                    resource_type="document",
                    resource_id=str(event.document_id),
                    resource_label=str(event.document_id),
                    status="failure",
                    metadata_={
                        "event_id": str(event.id),
                        "event_type": event.event_type,
                        "affected_user_id": str(event.affected_user_id),
                        "attempts": str(event.attempts),
                        "error": error_text[:200],
                    },
                )
            )
            await self.db.commit()
            return event

    async def process_pending_batch(
        self,
        *,
        tenant_id: uuid.UUID | None = None,
        limit: int = 50,
        force_retry: bool = False,
    ) -> RevocationProcessSummaryOut:
        now = utcnow()
        query = select(RevocationEvent.id).where(
            RevocationEvent.status.in_(("PENDING", "FAILED"))
        )
        if tenant_id is not None:
            query = query.where(RevocationEvent.tenant_id == tenant_id)
        if not force_retry:
            query = query.where(
                RevocationEvent.attempts < RevocationEvent.max_attempts,
                (RevocationEvent.next_retry_at.is_(None))
                | (RevocationEvent.next_retry_at <= now),
            )
        query = query.order_by(RevocationEvent.created_at.asc()).limit(limit)
        event_ids = list((await self.db.execute(query)).scalars().all())

        processed_events: list[RevocationEventOut] = []
        completed = 0
        failed = 0
        for eid in event_ids:
            updated = await self.process_event(eid, force_retry=force_retry)
            if updated is None:
                continue
            processed_events.append(serialize_revocation_event(updated))
            if updated.status == "COMPLETED":
                completed += 1
            elif updated.status == "FAILED":
                failed += 1
        return RevocationProcessSummaryOut(
            processed=len(processed_events),
            completed=completed,
            failed=failed,
            events=processed_events,
        )

    async def _current_revoked_user_ids(
        self, *, tenant_id: uuid.UUID, document_id: uuid.UUID
    ) -> list[str]:
        rows = (
            await self.db.execute(
                select(DocumentPermission.user_id).where(
                    DocumentPermission.document_id == document_id,
                    DocumentPermission.user_id.is_not(None),
                    DocumentPermission.status == "REVOKED",
                    (DocumentPermission.tenant_id == tenant_id)
                    | (DocumentPermission.tenant_id.is_(None)),
                )
            )
        ).scalars().all()
        return sorted({str(uid) for uid in rows if uid is not None})

    async def _sync_lineage_state(self, event: RevocationEvent) -> int:
        convo_ids = list(
            (
                await self.db.execute(
                    select(Conversation.id).where(
                        Conversation.tenant_id == event.tenant_id,
                        Conversation.user_id == event.affected_user_id,
                    )
                )
            )
            .scalars()
            .all()
        )
        if not convo_ids:
            return 0

        target_status = "REVOKED" if event.event_type == "ACCESS_REVOKED" else "ACTIVE"
        res = await self.db.execute(
            update(AnswerEvidenceLineage)
            .where(
                AnswerEvidenceLineage.tenant_id == event.tenant_id,
                AnswerEvidenceLineage.conversation_id.in_(convo_ids),
                AnswerEvidenceLineage.document_id == event.document_id,
            )
            .values(evidence_status=target_status)
        )
        if event.event_type == "ACCESS_REVOKED":
            claim_ids = list(
                (
                    await self.db.execute(
                        select(ClaimEvidenceLink.claim_id)
                        .join(
                            AnswerClaim,
                            AnswerClaim.id == ClaimEvidenceLink.claim_id,
                        )
                        .where(
                            ClaimEvidenceLink.tenant_id == event.tenant_id,
                            ClaimEvidenceLink.document_id == event.document_id,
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
        return int(res.rowcount or 0)


async def run_outbox_worker_loop(
    *,
    session_factory: async_sessionmaker[AsyncSession],
    vector_store: VectorStore | None,
    cache: ReleCacheService | None,
    settings: Any = None,
    storage: Any = None,
    poll_interval_seconds: float = 5.0,
) -> None:
    """Periodic outbox recovery worker for RELE revocations & DDVE deletions."""
    from app.services.ddve_service import DeletionCoordinator

    while True:
        try:
            async with session_factory() as db:
                await RevocationOutboxProcessor(
                    db, vector_store=vector_store, cache=cache
                ).process_pending_batch(limit=50)
                await DeletionCoordinator(
                    db,
                    settings=settings,
                    vector_store=vector_store,
                    storage=storage,
                    cache=cache,
                ).process_pending_jobs(limit=25)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Background outbox sweep failed")
        with suppress(asyncio.CancelledError):
            await asyncio.sleep(poll_interval_seconds)
