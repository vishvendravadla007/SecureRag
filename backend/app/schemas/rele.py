"""Schemas for Revocable Evidence Lineage Engine (RELE)."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import Field

from app.schemas.common import APIModel, UTCDateTime

PermissionLevelLiteral = Literal["READ", "WRITE", "ADMIN"]
PermissionStatusLiteral = Literal["ACTIVE", "REVOKED"]
EvidenceStatusLiteral = Literal["ACTIVE", "REVOKED", "DELETED"]
RevocationEventStatusLiteral = Literal["PENDING", "PROCESSING", "COMPLETED", "FAILED"]
ClaimVerificationStatusLiteral = Literal[
    "VERIFIED",
    "REVALIDATION_REQUIRED",
    "UNSUPPORTED",
    "REVOKED_EVIDENCE",
]
CleveStatusLiteral = Literal[
    "SUPPORTED",
    "CONTRADICTED",
    "PARTIALLY_SUPPORTED",
    "INSUFFICIENT_EVIDENCE",
    "CONFLICTING_EVIDENCE",
    "NOT_VERIFIABLE",
]


class RevokeAccessIn(APIModel):
    user_id: str = Field(min_length=1, max_length=64)
    reason: str | None = Field(default=None, max_length=1000)


class GrantAccessIn(APIModel):
    user_id: str = Field(min_length=1, max_length=64)
    permission_level: PermissionLevelLiteral = "READ"


class RevocationEventOut(APIModel):
    id: str
    tenant_id: str
    document_id: str
    affected_user_id: str
    actor_user_id: str | None = None
    event_type: str
    status: RevocationEventStatusLiteral
    attempts: int
    max_attempts: int
    last_error: str | None = None
    created_at: UTCDateTime
    processed_at: UTCDateTime | None = None
    payload: dict[str, Any] = {}


class RevokeAccessOut(APIModel):
    document_id: str
    user_id: str
    permission_status: PermissionStatusLiteral
    idempotent: bool = False
    revoked_at: UTCDateTime | None = None
    revoked_by: str | None = None
    reason: str | None = None
    event: RevocationEventOut


class GrantAccessOut(APIModel):
    document_id: str
    user_id: str
    permission_level: PermissionLevelLiteral
    permission_status: PermissionStatusLiteral
    granted_at: UTCDateTime
    event: RevocationEventOut


class DocumentAccessEntryOut(APIModel):
    id: str
    user_id: str | None = None
    user_name: str | None = None
    user_email: str | None = None
    role: str | None = None
    permission_level: PermissionLevelLiteral = "READ"
    status: PermissionStatusLiteral = "ACTIVE"
    granted_at: UTCDateTime
    revoked_at: UTCDateTime | None = None
    revoked_by: str | None = None
    revoked_by_name: str | None = None
    revocation_reason: str | None = None
    latest_sync_status: RevocationEventStatusLiteral | None = None


class DocumentRevocationsOut(APIModel):
    document_id: str
    entries: list[DocumentAccessEntryOut] = []
    events: list[RevocationEventOut] = []


class RevocationProcessSummaryOut(APIModel):
    processed: int = 0
    completed: int = 0
    failed: int = 0
    events: list[RevocationEventOut] = []


class EvidenceLineageOut(APIModel):
    id: str
    message_id: str
    document_id: str | None = None
    source_document_id: str
    document_name: str | None = None
    chunk_id: str
    chunk_index: int
    page_number: int
    citation_index: int | None = None
    relevance_score: float = 0.0
    evidence_status: EvidenceStatusLiteral = "ACTIVE"
    document_version: int = 1
    evidence_trust_status: str = "VERIFIED"
    authorized_for_viewer: bool = True
    created_at: UTCDateTime


class AnswerClaimOut(APIModel):
    id: str
    claim_index: int
    claim_text: str
    verification_status: ClaimVerificationStatusLiteral
    cleve_status: CleveStatusLiteral = "SUPPORTED"
    verification_score: float = 1.0
    verification_explanation: str | None = None
    evidence_trust_status: str = "VERIFIED"
    regeneration_attempts: int = 0
    validated_text: str | None = None
    revalidated_text: str | None = None
    last_revalidated_at: UTCDateTime | None = None
    supporting_document_ids: list[str] = []
    supporting_chunk_ids: list[str] = []


class MessageLineageOut(APIModel):
    message_id: str
    conversation_id: str
    revalidation_required: bool = False
    has_conflicting_evidence: bool = False
    revoked_document_ids: list[str] = []
    lineage: list[EvidenceLineageOut] = []
    claims: list[AnswerClaimOut] = []


class MessageRevalidationOut(APIModel):
    message_id: str
    conversation_id: str
    content: str
    citations: list[dict[str, Any]] = []
    revalidation_required: bool = False
    affected_claims_count: int = 0
    revalidated_claims_count: int = 0
    unsupported_claims_count: int = 0
    claims: list[AnswerClaimOut] = []
    lineage: list[EvidenceLineageOut] = []
