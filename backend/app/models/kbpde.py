"""Knowledge Base Poisoning Detection and Defense Engine (KBPDE) models."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    Uuid,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, CreatedAtMixin, TimestampMixin, UUIDPk, utcnow


class DocumentProvenance(Base, UUIDPk, CreatedAtMixin):
    """Per-upload cryptographic provenance & version tracking for a document.

    Note: SHA-256 verifies byte integrity relative to prior hashes; it does NOT
    establish semantic truthfulness of the document's claims.
    """

    __tablename__ = "document_provenance"
    __table_args__ = (
        Index("ix_doc_provenance_tenant_hash", "tenant_id", "file_hash"),
        Index(
            "ix_doc_provenance_tenant_doc_ver",
            "tenant_id",
            "document_id",
            "version_number",
        ),
    )

    tenant_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("tenants.id", ondelete="CASCADE"), index=True, nullable=False
    )
    document_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("documents.id", ondelete="CASCADE"), index=True, nullable=False
    )
    file_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    version_number: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    uploader_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    upload_timestamp: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False
    )
    file_name: Mapped[str] = mapped_column(String(400), nullable=False)
    file_size: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)
    source_metadata: Mapped[dict[str, Any]] = mapped_column(
        JSON, default=dict, nullable=False
    )
    integrity_status: Mapped[str] = mapped_column(
        String(32), default="VERIFIED", nullable=False
    )
    duplicate_of_document_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("documents.id", ondelete="SET NULL"), nullable=True
    )
    hash_changed_from_previous: Mapped[bool] = mapped_column(
        Boolean, default=False, nullable=False
    )


class DocumentSecurityAssessment(Base, UUIDPk, TimestampMixin):
    """KBPDE trust, risk score, policy decision, and admin review status."""

    __tablename__ = "kb_security_assessments"
    __table_args__ = (
        Index(
            "ix_kb_assessments_tenant_status",
            "tenant_id",
            "verification_status",
        ),
        Index("ix_kb_assessments_tenant_risk", "tenant_id", "risk_score"),
        Index("ix_kb_assessments_doc_ver", "document_id", "version_number"),
    )

    tenant_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("tenants.id", ondelete="CASCADE"), index=True, nullable=False
    )
    document_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("documents.id", ondelete="CASCADE"), index=True, nullable=False
    )
    provenance_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("document_provenance.id", ondelete="SET NULL"), nullable=True
    )
    version_number: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    trust_score: Mapped[int] = mapped_column(Integer, default=100, nullable=False)
    risk_score: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    risk_level: Mapped[str] = mapped_column(String(16), default="LOW", nullable=False)
    verification_status: Mapped[str] = mapped_column(
        String(24), default="VERIFIED", index=True, nullable=False
    )
    policy_action: Mapped[str] = mapped_column(
        String(16), default="NORMAL", nullable=False
    )
    explanation: Mapped[str] = mapped_column(Text, default="", nullable=False)
    signals_summary: Mapped[dict[str, Any]] = mapped_column(
        JSON, default=dict, nullable=False
    )
    chunk_risks: Mapped[list[dict[str, Any]]] = mapped_column(
        JSON, default=list, nullable=False
    )
    analysis_status: Mapped[str] = mapped_column(
        String(16), default="COMPLETED", nullable=False
    )
    analysis_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    attempts: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    reviewed_by: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    reviewed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    review_note: Mapped[str | None] = mapped_column(Text, nullable=True)


class PoisoningSignal(Base, UUIDPk, CreatedAtMixin):
    """Individual anomaly/poisoning finding attached to a document or chunk."""

    __tablename__ = "kb_poisoning_signals"
    __table_args__ = (
        Index("ix_kb_signals_tenant_doc", "tenant_id", "document_id"),
        Index("ix_kb_signals_tenant_type", "tenant_id", "signal_type"),
    )

    tenant_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("tenants.id", ondelete="CASCADE"), index=True, nullable=False
    )
    document_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("documents.id", ondelete="CASCADE"), index=True, nullable=False
    )
    assessment_id: Mapped[uuid.UUID] = mapped_column(
        Uuid,
        ForeignKey("kb_security_assessments.id", ondelete="CASCADE"),
        index=True,
        nullable=False,
    )
    chunk_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    signal_type: Mapped[str] = mapped_column(String(48), nullable=False)
    severity: Mapped[str] = mapped_column(String(16), nullable=False)
    score_contribution: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    title: Mapped[str] = mapped_column(String(240), nullable=False)
    description: Mapped[str] = mapped_column(Text, default="", nullable=False)
    related_document_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("documents.id", ondelete="SET NULL"), nullable=True
    )
    evidence: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    status: Mapped[str] = mapped_column(String(24), default="OPEN", nullable=False)


class KnowledgeConflict(Base, UUIDPk, TimestampMixin):
    """Detected factual/policy conflict between two knowledge base documents."""

    __tablename__ = "kb_conflicts"
    __table_args__ = (
        Index("ix_kb_conflicts_tenant_status", "tenant_id", "review_status"),
        Index("ix_kb_conflicts_tenant_topic", "tenant_id", "topic_key"),
    )

    tenant_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("tenants.id", ondelete="CASCADE"), index=True, nullable=False
    )
    topic_key: Mapped[str] = mapped_column(String(180), nullable=False)
    claim_topic: Mapped[str] = mapped_column(String(300), nullable=False)
    doc_a_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("documents.id", ondelete="SET NULL"), nullable=True
    )
    doc_b_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("documents.id", ondelete="SET NULL"), nullable=True
    )
    chunk_a_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    chunk_b_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    statement_a: Mapped[str] = mapped_column(Text, nullable=False)
    statement_b: Mapped[str] = mapped_column(Text, nullable=False)
    value_a: Mapped[str | None] = mapped_column(String(120), nullable=True)
    value_b: Mapped[str | None] = mapped_column(String(120), nullable=True)
    context_metadata: Mapped[dict[str, Any]] = mapped_column(
        JSON, default=dict, nullable=False
    )
    is_legitimate_scoped_difference: Mapped[bool] = mapped_column(
        Boolean, default=False, nullable=False
    )
    severity: Mapped[str] = mapped_column(String(16), default="MEDIUM", nullable=False)
    review_status: Mapped[str] = mapped_column(
        String(24), default="OPEN", index=True, nullable=False
    )
    resolution_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    resolved_by: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    resolved_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
