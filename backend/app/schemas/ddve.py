"""Schemas for Distributed Data Deletion Verification Engine (DDVE)."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import Field

from app.schemas.common import APIModel, UTCDateTime

DeletionStatusLiteral = Literal[
    "REQUESTED",
    "IN_PROGRESS",
    "PARTIALLY_COMPLETED",
    "VERIFICATION_PENDING",
    "VERIFIED_DELETED",
    "FAILED",
]


class ComponentDeletionStateOut(APIModel):
    component: str
    deletion_status: Literal["PENDING", "DELETED", "FAILED", "SKIPPED_UNCONFIGURED"]
    verification_status: Literal[
        "PENDING", "VERIFIED_ABSENT", "RESIDUAL_FOUND", "ERROR", "SKIPPED_UNCONFIGURED"
    ]
    residual_count: int = 0
    error: str | None = None
    note: str | None = None


class DeletionVerificationReportOut(APIModel):
    job_id: str
    tenant_id: str
    document_id: str
    document_name: str
    status: DeletionStatusLiteral
    verified_deleted: bool = False
    postgres_absent: bool = False
    qdrant_absent: bool = False
    lexical_absent: bool = False
    storage_absent: bool = False
    cache_absent: bool = False
    lineage_marked_deleted: bool = False
    checked_at: UTCDateTime | None = None
    components: dict[str, ComponentDeletionStateOut] = {}
    limitations: list[str] = []
    report_sha256: str | None = None
    checksum_valid: bool | None = None


class DeletionJobOut(APIModel):
    id: str
    tenant_id: str
    document_id: str | None = None
    source_document_id: str
    document_name: str
    requested_by_user_id: str | None = None
    requested_by_name: str | None = None
    status: DeletionStatusLiteral
    attempts: int = 0
    max_attempts: int = 5
    next_retry_at: UTCDateTime | None = None
    requested_at: UTCDateTime
    completed_at: UTCDateTime | None = None
    verified_at: UTCDateTime | None = None
    target_summary: dict[str, Any] = {}
    component_states: dict[str, Any] = {}
    verification_report: dict[str, Any] = {}
    report_sha256: str | None = None
    checksum_valid: bool | None = None
    last_error: str | None = None


class DeletionOverviewOut(APIModel):
    total_jobs: int = 0
    verified_deleted: int = 0
    pending_or_in_progress: int = 0
    partially_completed: int = 0
    failed: int = 0
    jobs: list[DeletionJobOut] = []


class DeletionRetrySummaryOut(APIModel):
    processed: int = 0
    verified_deleted: int = 0
    partially_completed: int = 0
    failed: int = 0
    jobs: list[DeletionJobOut] = Field(default_factory=list)
