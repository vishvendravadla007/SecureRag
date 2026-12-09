"""Schemas for Claim-Level Evidence Verification Engine (CLEVE)."""

from __future__ import annotations

from typing import Any

from app.schemas.common import APIModel, UTCDateTime
from app.schemas.rele import AnswerClaimOut, ClaimVerificationStatusLiteral, CleveStatusLiteral


class CleveClaimVerificationOut(APIModel):
    id: str
    message_id: str
    claim_index: int
    claim_text: str
    cleve_status: CleveStatusLiteral
    verification_status: ClaimVerificationStatusLiteral
    verification_score: float = 0.0
    verification_explanation: str | None = None
    evidence_trust_status: str = "VERIFIED"
    regeneration_attempts: int = 0
    validated_text: str | None = None
    supporting_document_ids: list[str] = []
    supporting_chunk_ids: list[str] = []
    created_at: UTCDateTime


class CleveMessageVerifyOut(APIModel):
    message_id: str
    conversation_id: str
    content: str
    citations: list[dict[str, Any]] = []
    overall_status: CleveStatusLiteral
    regeneration_attempts: int = 0
    revalidation_required: bool = False
    has_conflicting_evidence: bool = False
    supported_count: int = 0
    flagged_count: int = 0
    claims: list[AnswerClaimOut] = []


class CleveOverviewOut(APIModel):
    total_claims: int = 0
    supported_claims: int = 0
    partially_supported_claims: int = 0
    insufficient_claims: int = 0
    contradicted_claims: int = 0
    conflicting_claims: int = 0
    not_verifiable_claims: int = 0
    recent_claims: list[CleveClaimVerificationOut] = []
