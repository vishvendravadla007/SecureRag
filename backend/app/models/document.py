"""Collection, document and document permission models."""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import (
    JSON,
    BigInteger,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    Uuid,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, TimestampMixin, UUIDPk, utcnow


class Collection(Base, UUIDPk, TimestampMixin):
    __tablename__ = "collections"

    tenant_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("tenants.id", ondelete="CASCADE"), index=True, nullable=False
    )
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[str] = mapped_column(Text, default="", nullable=False)
    visibility: Mapped[str] = mapped_column(String(16), default="everyone", nullable=False)
    color: Mapped[str] = mapped_column(String(16), default="#6366f1", nullable=False)
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )


class Document(Base, UUIDPk, TimestampMixin):
    __tablename__ = "documents"
    __table_args__ = (
        Index("ix_documents_tenant_collection", "tenant_id", "collection_id"),
        Index("ix_documents_tenant_status", "tenant_id", "status"),
        Index("ix_documents_tenant_sha256", "tenant_id", "content_sha256"),
        Index("ix_documents_tenant_sec_status", "tenant_id", "security_status"),
    )

    tenant_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("tenants.id", ondelete="CASCADE"), index=True, nullable=False
    )
    collection_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("collections.id", ondelete="SET NULL"), nullable=True
    )
    name: Mapped[str] = mapped_column(String(400), nullable=False)
    file_name: Mapped[str] = mapped_column(String(400), nullable=False)
    file_type: Mapped[str] = mapped_column(String(16), default="txt", nullable=False)
    file_size: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)
    storage_path: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    status: Mapped[str] = mapped_column(
        String(16), default="processing", index=True, nullable=False
    )
    classification: Mapped[str] = mapped_column(String(16), default="internal", nullable=False)
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    # RAG placeholders — filled by the ingestion pipeline later
    page_count: Mapped[int] = mapped_column(default=0, nullable=False)
    chunk_count: Mapped[int] = mapped_column(default=0, nullable=False)
    tags: Mapped[list[str]] = mapped_column(JSON, default=list, nullable=False)
    # KBPDE integrity & security summary (authoritative in PostgreSQL)
    content_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    version_number: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    trust_score: Mapped[int] = mapped_column(Integer, default=100, nullable=False)
    risk_score: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    security_status: Mapped[str] = mapped_column(
        String(24), default="VERIFIED", index=True, nullable=False
    )


class DocumentPermission(Base, UUIDPk, TimestampMixin):
    """Explicit access grants and user-level revocations for a document.

    * ``user_id`` set + ``status == "ACTIVE"``  → user may access the document
    * ``user_id`` set + ``status == "REVOKED"`` → user access is explicitly revoked
      (overrides role/org-wide/creator visibility; fail-closed)
    * ``role`` set + ``status == "ACTIVE"``     → members with this role may access
    * both NULL + ``status == "ACTIVE"``        → everyone in the tenant may access
    """

    __tablename__ = "document_permissions"
    __table_args__ = (
        UniqueConstraint("document_id", "user_id", "role", name="uq_document_permission"),
        Index(
            "ix_document_permissions_doc_user_status",
            "document_id",
            "user_id",
            "status",
        ),
        Index(
            "ix_document_permissions_tenant_doc_user_status",
            "tenant_id",
            "document_id",
            "user_id",
            "status",
        ),
    )

    tenant_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("tenants.id", ondelete="CASCADE"), index=True, nullable=True
    )
    document_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("documents.id", ondelete="CASCADE"), index=True, nullable=False
    )
    user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="CASCADE"), nullable=True
    )
    role: Mapped[str | None] = mapped_column(String(16), nullable=True)
    permission_level: Mapped[str] = mapped_column(
        String(16), default="READ", nullable=False
    )
    status: Mapped[str] = mapped_column(
        String(16), default="ACTIVE", index=True, nullable=False
    )
    granted_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False
    )
    granted_by: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    revoked_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    revoked_by: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    revocation_reason: Mapped[str | None] = mapped_column(Text, nullable=True)


class DocumentChunk(Base, UUIDPk, TimestampMixin):
    """One indexed text chunk — canonical storage for lexical retrieval.

    Deliberately stores ONLY retrieval payload fields: no ``created_by``,
    ``access`` or ``classification`` hints. Authorization always comes from
    the CURRENT ``documents`` / ``document_permissions`` rows, never from
    what was true at ingest time. ``tenant_id`` is persisted and indexed so
    every lexical query can be scoped server-side.
    """

    __tablename__ = "document_chunks"
    __table_args__ = (
        Index("ix_document_chunks_tenant_document", "tenant_id", "document_id"),
        Index("ix_document_chunks_tenant_collection", "tenant_id", "collection_id"),
    )

    tenant_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("tenants.id", ondelete="CASCADE"), index=True, nullable=False
    )
    document_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("documents.id", ondelete="CASCADE"), nullable=False
    )
    collection_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("collections.id", ondelete="SET NULL"), nullable=True
    )
    chunk_id: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    chunk_index: Mapped[int] = mapped_column(nullable=False)
    page: Mapped[int] = mapped_column(default=1, nullable=False)
    filename: Mapped[str] = mapped_column(String(400), nullable=False)
    text: Mapped[str] = mapped_column(Text, nullable=False)
