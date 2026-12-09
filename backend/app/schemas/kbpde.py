"""Schemas for Knowledge Base Poisoning Detection and Defense Engine (KBPDE)."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import Field

from app.schemas.common import APIModel, UTCDateTime

RiskLevelLiteral = Literal["LOW", "MEDIUM", "HIGH", "CRITICAL"]
SecurityStatusLiteral = Literal[
    "VERIFIED",
    "MONITORED",
    "RESTRICTED",
    "QUARANTINED",
    "APPROVED",
    "REJECTED",
    "FALSE_POSITIVE",
    "ANALYSIS_FAILED",
]
IntegrityStatusLiteral = Literal[
    "VERIFIED",
    "EXACT_DUPLICATE",
    "MODIFIED_VERSION",
    "METADATA_ANOMALY",
    "HASH_MISMATCH",
]
ConflictReviewLiteral = Literal[
    "OPEN",
    "RESOLVED",
    "DISMISSED_HISTORICAL",
    "SUPERSEDED",
]
AdminReviewActionLiteral = Literal[
    "approve",
    "quarantine",
    "reject",
    "false_positive",
]


class DocumentProvenanceOut(APIModel):
    id: str
    document_id: str
    file_hash: str
    version_number: int
    uploader_id: str | None = None
    uploader_name: str | None = None
    upload_timestamp: UTCDateTime
    file_name: str
    file_size: int
    source_metadata: dict[str, Any] = {}
    integrity_status: IntegrityStatusLiteral
    duplicate_of_document_id: str | None = None
    hash_changed_from_previous: bool = False


class PoisoningSignalOut(APIModel):
    id: str
    document_id: str
    assessment_id: str
    chunk_id: str | None = None
    signal_type: str
    severity: RiskLevelLiteral
    score_contribution: int
    title: str
    description: str
    related_document_id: str | None = None
    related_document_name: str | None = None
    evidence: dict[str, Any] = {}
    status: str = "OPEN"
    created_at: UTCDateTime


class KnowledgeConflictOut(APIModel):
    id: str
    topic_key: str
    claim_topic: str
    doc_a_id: str | None = None
    doc_a_name: str | None = None
    doc_b_id: str | None = None
    doc_b_name: str | None = None
    chunk_a_id: str | None = None
    chunk_b_id: str | None = None
    statement_a: str
    statement_b: str
    value_a: str | None = None
    value_b: str | None = None
    context_metadata: dict[str, Any] = {}
    is_legitimate_scoped_difference: bool = False
    severity: RiskLevelLiteral
    review_status: ConflictReviewLiteral
    resolution_note: str | None = None
    resolved_by: str | None = None
    resolved_at: UTCDateTime | None = None
    created_at: UTCDateTime


class SecurityAssessmentSummaryOut(APIModel):
    id: str
    document_id: str
    document_name: str
    uploader_name: str = ""
    uploaded_at: UTCDateTime
    version_number: int
    file_hash: str | None = None
    integrity_status: str = "VERIFIED"
    trust_score: int
    risk_score: int
    risk_level: RiskLevelLiteral
    verification_status: SecurityStatusLiteral
    policy_action: str
    explanation: str
    signal_count: int = 0
    flagged_chunk_count: int = 0
    conflict_count: int = 0
    analysis_status: str = "COMPLETED"
    analysis_error: str | None = None
    reviewed_by_name: str | None = None
    reviewed_at: UTCDateTime | None = None
    review_note: str | None = None


class DocumentSecurityDetailOut(APIModel):
    assessment: SecurityAssessmentSummaryOut
    provenance_history: list[DocumentProvenanceOut] = []
    signals: list[PoisoningSignalOut] = []
    conflicts: list[KnowledgeConflictOut] = []
    chunk_risks: list[dict[str, Any]] = []


class KbSecurityOverviewOut(APIModel):
    total_documents_analyzed: int = 0
    verified_documents: int = 0
    suspicious_documents: int = 0
    quarantined_documents: int = 0
    duplicate_documents: int = 0
    conflicting_claims: int = 0
    high_risk_chunks: int = 0
    pending_reviews: int = 0
    assessments: list[SecurityAssessmentSummaryOut] = []
    recent_alerts: list[PoisoningSignalOut] = []
    open_conflicts: list[KnowledgeConflictOut] = []


class AdminDocumentReviewIn(APIModel):
    action: AdminReviewActionLiteral
    note: str | None = Field(default=None, max_length=1000)


class ConflictResolveIn(APIModel):
    review_status: Literal["RESOLVED", "DISMISSED_HISTORICAL", "SUPERSEDED"]
    resolution_note: str | None = Field(default=None, max_length=1000)
