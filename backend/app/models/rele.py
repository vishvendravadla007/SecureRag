"""Revocable Evidence Lineage Engine (RELE) persistence models.

Includes:
- ``RevocationEvent``: Transactional Outbox events committed atomically with
  permission updates for asynchronous/retryable synchronization with Qdrant,
  lexical indexes, caches, and audit logs.
- ``AnswerEvidenceLineage``: Document/chunk provenance linking generated AI
  answers back to supporting documents and chunks inside a tenant.
- ``AnswerClaim`` & ``ClaimEvidenceLink``: Claim-level provenance and
  revalidation status tracking so revoked evidence never remains trusted or
  served unvalidated across conversation history.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    JSON,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    Uuid,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, CreatedAtMixin, TimestampMixin, UUIDPk, utcnow


class RevocationEvent(Base, UUIDPk, CreatedAtMixin):
    """Transactional Outbox event for document access grant/revocation sync."""

    __tablename__ = "revocation_events"
    __table_args__ = (
        Index(
            "ix_revocation_events_tenant_status_created",
            "tenant_id",
            "status",
            "created_at",
        ),
        Index(
            "ix_revocation_events_doc_user_created",
            "document_id",
            "affected_user_id",
            "created_at",
        ),
    )

    tenant_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("tenants.id", ondelete="CASCADE"), index=True, nullable=False
    )
    document_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("documents.id", ondelete="CASCADE"), index=True, nullable=False
    )
    affected_user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="CASCADE"), index=True, nullable=False
    )
    actor_user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    event_type: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(
        String(16), default="PENDING", index=True, nullable=False
    )
    attempts: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    max_attempts: Mapped[int] = mapped_column(Integer, default=5, nullable=False)
    next_retry_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    processed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    payload: Mapped[dict[str, Any]] = mapped_column(
        JSON, default=dict, nullable=False
    )


class AnswerEvidenceLineage(Base, UUIDPk, CreatedAtMixin):
    """Chunk-level evidence reference linking an assistant answer to a document."""

    __tablename__ = "answer_evidence_lineage"
    __table_args__ = (
        Index(
            "ix_lineage_tenant_message_doc",
            "tenant_id",
            "message_id",
            "document_id",
        ),
        Index("ix_lineage_tenant_doc", "tenant_id", "document_id"),
    )

    tenant_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("tenants.id", ondelete="CASCADE"), index=True, nullable=False
    )
    conversation_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("conversations.id", ondelete="CASCADE"), index=True, nullable=False
    )
    message_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("messages.id", ondelete="CASCADE"), index=True, nullable=False
    )
    document_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("documents.id", ondelete="SET NULL"), nullable=True
    )
    # Preserved UUID string in case the source Document row is later deleted.
    source_document_id: Mapped[str] = mapped_column(String(64), nullable=False)
    chunk_id: Mapped[str] = mapped_column(String(64), index=True, nullable=False)
    chunk_index: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    page_number: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    citation_index: Mapped[int | None] = mapped_column(Integer, nullable=True)
    relevance_score: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    evidence_status: Mapped[str] = mapped_column(
        String(24), default="ACTIVE", nullable=False
    )
    document_version: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    evidence_trust_status: Mapped[str] = mapped_column(
        String(24), default="VERIFIED", nullable=False
    )


class AnswerClaim(Base, UUIDPk, TimestampMixin):
    """Individual factual claim extracted from an assistant response."""

    __tablename__ = "answer_claims"
    __table_args__ = (
        Index(
            "ix_answer_claims_tenant_message",
            "tenant_id",
            "message_id",
            "claim_index",
        ),
    )

    tenant_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("tenants.id", ondelete="CASCADE"), index=True, nullable=False
    )
    conversation_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("conversations.id", ondelete="CASCADE"), index=True, nullable=False
    )
    message_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("messages.id", ondelete="CASCADE"), index=True, nullable=False
    )
    claim_index: Mapped[int] = mapped_column(Integer, nullable=False)
    claim_text: Mapped[str] = mapped_column(Text, nullable=False)
    verification_status: Mapped[str] = mapped_column(
        String(32), default="VERIFIED", index=True, nullable=False
    )
    cleve_status: Mapped[str] = mapped_column(
        String(32), default="SUPPORTED", index=True, nullable=False
    )
    verification_score: Mapped[float] = mapped_column(Float, default=1.0, nullable=False)
    verification_explanation: Mapped[str | None] = mapped_column(Text, nullable=True)
    evidence_trust_status: Mapped[str] = mapped_column(
        String(24), default="VERIFIED", nullable=False
    )
    regeneration_attempts: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    validated_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    revalidated_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    last_revalidated_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=True
    )


class ClaimEvidenceLink(Base, UUIDPk):
    """Mapping between an ``AnswerClaim`` and its supporting ``AnswerEvidenceLineage``."""

    __tablename__ = "claim_evidence_links"
    __table_args__ = (
        Index("ix_claim_evidence_claim", "claim_id"),
        Index("ix_claim_evidence_doc", "tenant_id", "document_id"),
    )

    tenant_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("tenants.id", ondelete="CASCADE"), index=True, nullable=False
    )
    claim_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("answer_claims.id", ondelete="CASCADE"), nullable=False
    )
    lineage_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("answer_evidence_lineage.id", ondelete="CASCADE"), nullable=False
    )
    document_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("documents.id", ondelete="SET NULL"), nullable=True
    )
    chunk_id: Mapped[str] = mapped_column(String(64), nullable=False)
