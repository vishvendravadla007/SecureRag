"""DDVE and CTILD security persistence models.

- ``DeletionJob``: Distributed Data Deletion Verification Engine (DDVE) job
  state machine, retry tracking, and SHA-256 checksummed verification report.
- ``TenantIsolationEvent``: Cross-Tenant Information Leakage Detection (CTILD)
  runtime anomaly and enumeration telemetry log.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    JSON,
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


class DeletionJob(Base, UUIDPk, TimestampMixin):
    """Stateful distributed deletion + verification job for a purged document."""

    __tablename__ = "deletion_jobs"
    __table_args__ = (
        Index("ix_deletion_jobs_tenant_status_created", "tenant_id", "status", "created_at"),
        Index("ix_deletion_jobs_tenant_source_doc", "tenant_id", "source_document_id"),
    )

    tenant_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("tenants.id", ondelete="CASCADE"), index=True, nullable=False
    )
    document_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("documents.id", ondelete="SET NULL"), index=True, nullable=True
    )
    source_document_id: Mapped[str] = mapped_column(String(64), nullable=False)
    document_name: Mapped[str] = mapped_column(String(400), nullable=False)
    requested_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    status: Mapped[str] = mapped_column(
        String(32), default="REQUESTED", index=True, nullable=False
    )
    attempts: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    max_attempts: Mapped[int] = mapped_column(Integer, default=5, nullable=False)
    next_retry_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    requested_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False
    )
    completed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    verified_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    target_summary: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    component_states: Mapped[dict[str, Any]] = mapped_column(
        JSON, default=dict, nullable=False
    )
    verification_report: Mapped[dict[str, Any]] = mapped_column(
        JSON, default=dict, nullable=False
    )
    report_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)


class TenantIsolationEvent(Base, UUIDPk, CreatedAtMixin):
    """Cross-tenant probe, isolation assertion, or enumeration alert record."""

    __tablename__ = "tenant_isolation_events"
    __table_args__ = (
        Index(
            "ix_isolation_events_tenant_created",
            "tenant_id",
            "created_at",
        ),
        Index(
            "ix_isolation_events_user_created",
            "user_id",
            "created_at",
        ),
    )

    tenant_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("tenants.id", ondelete="SET NULL"), index=True, nullable=True
    )
    target_tenant_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, index=True, nullable=True)
    user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("users.id", ondelete="SET NULL"), index=True, nullable=True
    )
    user_email: Mapped[str | None] = mapped_column(String(320), nullable=True)
    event_type: Mapped[str] = mapped_column(String(64), index=True, nullable=False)
    severity: Mapped[str] = mapped_column(String(16), index=True, nullable=False)
    resource_type: Mapped[str | None] = mapped_column(String(32), nullable=True)
    resource_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    endpoint: Mapped[str | None] = mapped_column(String(255), nullable=True)
    ip_address: Mapped[str | None] = mapped_column(String(64), nullable=True)
    blocked: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    alert_triggered: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    details: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
