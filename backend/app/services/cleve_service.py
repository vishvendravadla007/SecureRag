"""Claim-Level Evidence Verification Engine (CLEVE).

Verifies each factual claim in generated answers against authorized retrieved
chunks before final presentation:
- Claim extraction preserving `[n]` citation markers
- Numerical, polarity, entity/coverage entailment + conflict inspection
  (vector/retrieval score alone is NEVER treated as claim support)
- Single bounded answer correction/regeneration pass (max_regenerations = 1)
- Claim-level persistence integrated with RELE's ``AnswerClaim`` and
  ``ClaimEvidenceLink`` tables so revocation and verification stay unified.
"""

from __future__ import annotations

import logging
import re
import uuid
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.exceptions import AppError, AuthorizationError, NotFoundError
from app.core.permissions import Role, has_permission
from app.models import (
    AnswerClaim,
    AnswerEvidenceLineage,
    ClaimEvidenceLink,
    Document,
    DocumentChunk,
    KnowledgeConflict,
    Tenant,
    User,
    utcnow,
)
from app.repositories import UserRepository
from app.repositories.chat import ConversationRepository
from app.schemas.cleve import (
    CleveClaimVerificationOut,
    CleveMessageVerifyOut,
    CleveOverviewOut,
)
from app.schemas.rele import AnswerClaimOut
from app.services.audit_service import AuditService
from app.services.kbpde_analyzer import extract_claims_and_values
from app.services.rag.answer import SYSTEM_PROMPT, bound_context, build_citations
from app.services.rag.base import RetrievedChunk

logger = logging.getLogger("securerag.cleve")

_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+|\n+")
_CITATION_MARKER_RE = re.compile(r"\[(\d+)\]")
_WORD_RE = re.compile(r"[a-z0-9]{2,}")
_NUMBER_RE = re.compile(r"(?<!\[)\b\d+(?:[.,]\d+)?%?(?!\])")
_NEGATION_RE = re.compile(
    r"\b(not|never|no|cannot|can't|prohibited|forbidden|disallowed|exempt|without)\b",
    re.IGNORECASE,
)
_AFFIRMATION_RE = re.compile(
    r"\b(must|required|mandatory|allowed|permitted|always|enabled|enforced)\b",
    re.IGNORECASE,
)
_META_ONLY_RE = re.compile(
    r"^(sorry|i could not find|no authorized documents|insufficient evidence|"
    r"please note|note that|access to one or more documents)",
    re.IGNORECASE,
)

_STOPWORDS = frozenset(
    {
        "the",
        "and",
        "for",
        "with",
        "that",
        "this",
        "from",
        "into",
        "your",
        "about",
        "what",
        "when",
        "where",
        "which",
        "whose",
        "have",
        "has",
        "had",
        "will",
        "would",
        "should",
        "could",
        "are",
        "was",
        "were",
        "been",
        "being",
        "per",
        "under",
        "according",
        "document",
        "policy",
        "states",
        "stated",
        "shows",
        "indicates",
    }
)

_TRUST_RANK = {
    "VERIFIED": 0,
    "UNDER_REVIEW": 1,
    "FLAGGED": 2,
    "QUARANTINED": 3,
    "REJECTED": 4,
    "DELETING": 5,
}


def _terms(text: str) -> set[str]:
    return {t for t in _WORD_RE.findall((text or "").lower()) if t not in _STOPWORDS}


def _numbers(text: str) -> set[str]:
    cleaned = _CITATION_MARKER_RE.sub(" ", text or "")
    return {m.group(0).rstrip(".,") for m in _NUMBER_RE.finditer(cleaned)}


def extract_claims_with_markers(text: str) -> list[tuple[str, list[int]]]:
    """Split an assistant answer into ordered atomic claims and citation markers."""
    claims: list[tuple[str, list[int]]] = []
    for raw in _SENTENCE_SPLIT_RE.split((text or "").strip()):
        sentence = raw.strip()
        if not sentence:
            continue
        if len(sentence) < 4 and not any(ch.isalnum() for ch in sentence):
            continue
        markers = [int(m.group(1)) for m in _CITATION_MARKER_RE.finditer(sentence)]
        claims.append((sentence, markers))
    return claims


@dataclass
class ClaimVerificationResult:
    claim_index: int
    claim_text: str
    markers: list[int]
    cleve_status: str
    verification_score: float
    explanation: str
    evidence_trust_status: str
    supporting_chunk_indices: list[int] = field(default_factory=list)
    validated_text: str | None = None


@dataclass
class ValidatedAnswerResult:
    content: str
    citations: list[dict[str, Any]]
    claims: list[ClaimVerificationResult]
    regeneration_attempts: int
    has_conflicting_evidence: bool
    doc_versions: dict[str, int]
    doc_trust_statuses: dict[str, str]


def worst_trust_status(statuses: list[str]) -> str:
    if not statuses:
        return "VERIFIED"
    return max(statuses, key=lambda s: _TRUST_RANK.get(str(s).upper(), 1))


_CATALOG_CUE_RE = re.compile(
    r"\b(documents?|files?|collections?|ready|processing|failed|uploaded|indexed|"
    r"pages?|status|authorized|workspace)\b",
    re.IGNORECASE,
)
_CATALOG_TOTAL_RE = re.compile(
    r"Total authorized documents:\s*(\d+)(?:\s*\(([^)]*)\))?",
    re.IGNORECASE,
)
_CATALOG_STATUS_COUNT_RE = re.compile(r"([a-z_]+)\s*:\s*(\d+)", re.IGNORECASE)
_CATALOG_LINE_RE = re.compile(
    r"^-\s+(.+?)\s+\(type=([^,]+),\s*status=([^,]+),\s*pages=(\d+),\s*collection=([^)]+)\)$",
    re.MULTILINE,
)
_CLAIM_STATUS_COUNT_RE = re.compile(
    r"\b(\d+)\s+(?:authorized\s+|total\s+)?(documents?|docs?|files?|ready|processing|failed)\b",
    re.IGNORECASE,
)


def _matches_authorized_catalog(
    claim_text: str,
    claim_terms: set[str],
    claim_nums: set[str],
    catalog_context: str,
    *,
    require_exact: bool = False,
) -> bool:
    """Return True only when a metadata claim is strictly supported by the catalog.

    Guards against loose bag-of-numbers matching: explicit status/document
    counts (e.g. ``"4 ready"``, ``"7 documents"``) must match parsed catalog
    totals rather than unrelated numbers embedded in filenames like ``unit 3.pdf``.
    """
    if not catalog_context or not catalog_context.strip():
        return False
    if not _CATALOG_CUE_RE.search(claim_text or ""):
        return False

    total_match = _CATALOG_TOTAL_RE.search(catalog_context)
    total_count: int | None = int(total_match.group(1)) if total_match else None
    status_counts: dict[str, int] = {}
    if total_match and total_match.group(2):
        for key, val in _CATALOG_STATUS_COUNT_RE.findall(total_match.group(2)):
            status_counts[key.lower()] = int(val)

    structured_terms: set[str] = set()
    allowed_nums: set[str] = set()
    if total_count is not None:
        allowed_nums.add(str(total_count))
    for k, v in status_counts.items():
        structured_terms.add(k)
        allowed_nums.add(str(v))
    for name, ftype, status, pages, col_name in _CATALOG_LINE_RE.findall(catalog_context):
        structured_terms |= _terms(name)
        structured_terms |= _terms(ftype)
        structured_terms.add(status.strip().lower())
        structured_terms |= _terms(col_name)
        # Only add page counts verbatim when claim explicitly mentions page(s).
        if re.search(r"\bpages?\b", claim_text or "", re.IGNORECASE):
            allowed_nums.add(pages)
        # Allow numbers that actually appear inside a filename only when named.
        name_lower = name.lower()
        if name_lower in (claim_text or "").lower():
            allowed_nums |= _numbers(name)

    for num_str, label in _CLAIM_STATUS_COUNT_RE.findall(claim_text or ""):
        label_l = label.lower()
        num_val = int(num_str)
        if label_l in {"document", "documents", "doc", "docs", "file", "files"}:
            if total_count is not None and num_val != total_count:
                # Allow subset counts only when equal to a known status count.
                if num_val not in status_counts.values():
                    return False
        elif label_l in status_counts:
            if num_val != status_counts[label_l]:
                return False
        elif status_counts:
            return False

    meta_terms = frozenset(
        {
            "total",
            "collection",
            "collections",
            "ready",
            "processing",
            "failed",
            "indexed",
            "page",
            "pages",
            "file",
            "files",
            "doc",
            "docs",
            "document",
            "documents",
            "docx",
            "pdf",
            "txt",
            "csv",
            "json",
            "md",
            "markdown",
            "type",
            "types",
            "status",
            "currently",
            "present",
            "count",
            "listed",
            "uploaded",
            "available",
            "workspace",
            "authorized",
            "include",
            "includes",
            "including",
            "named",
            "called",
            "has",
            "have",
            "there",
            "you",
            "in",
            "on",
            "at",
            "of",
            "to",
            "by",
            "as",
            "an",
            "is",
            "no",
        }
    )
    allowed_terms = structured_terms | meta_terms
    if claim_nums and not claim_nums.issubset(allowed_nums):
        return False
    if not claim_terms:
        return bool(claim_nums)
    non_meta = claim_terms - meta_terms
    if non_meta and not (non_meta & structured_terms):
        return False
    if not non_meta and not claim_nums:
        return False
    if require_exact:
        return claim_terms.issubset(allowed_terms)
    coverage = len(claim_terms & allowed_terms) / len(claim_terms)
    return coverage >= 0.85


def verify_claim_against_chunks(
    *,
    claim_index: int,
    claim_text: str,
    markers: list[int],
    chunks: list[RetrievedChunk],
    support_threshold: float = 0.65,
    open_conflict_doc_ids: set[str] | None = None,
    doc_trust_statuses: dict[str, str] | None = None,
    catalog_context: str = "",
) -> ClaimVerificationResult:
    """Verify one factual claim against authorized retrieved chunks.

    IMPORTANT: vector/BM25 retrieval rank or score is NEVER sufficient to mark
    a claim ``SUPPORTED`` — lexical/factual entailment, numerical agreement, and
    absence of contradiction are all required.
    """
    stripped_no_markers = _CITATION_MARKER_RE.sub("", claim_text).strip()
    if not stripped_no_markers or _META_ONLY_RE.match(stripped_no_markers):
        return ClaimVerificationResult(
            claim_index=claim_index,
            claim_text=claim_text,
            markers=markers,
            cleve_status="NOT_VERIFIABLE",
            verification_score=0.5,
            explanation="Meta-statement or disclaimer contains no empirical policy claim.",
            evidence_trust_status="VERIFIED",
        )

    claim_terms = _terms(stripped_no_markers)
    claim_nums = _numbers(stripped_no_markers)
    if not claim_terms and not claim_nums:
        return ClaimVerificationResult(
            claim_index=claim_index,
            claim_text=claim_text,
            markers=markers,
            cleve_status="NOT_VERIFIABLE",
            verification_score=0.5,
            explanation="Statement contains no verifiable entities or quantities.",
            evidence_trust_status="VERIFIED",
        )

    if not chunks:
        if not markers and _matches_authorized_catalog(
            stripped_no_markers, claim_terms, claim_nums, catalog_context
        ):
            return ClaimVerificationResult(
                claim_index=claim_index,
                claim_text=claim_text,
                markers=[],
                cleve_status="SUPPORTED",
                verification_score=0.9,
                explanation="Verified against authorized workspace document catalog metadata.",
                evidence_trust_status="VERIFIED",
            )
        return ClaimVerificationResult(
            claim_index=claim_index,
            claim_text=claim_text,
            markers=markers,
            cleve_status="INSUFFICIENT_EVIDENCE",
            verification_score=0.0,
            explanation="No authorized evidence chunks were retrieved to verify this claim.",
            evidence_trust_status="VERIFIED",
        )

    # Pure uncited workspace metadata claims (e.g. "There are 7 documents in your
    # collection.") are authoritative against the live DB catalog — noisy body
    # chunks sharing filler words like "there"/"in" must never mark them CONTRADICTED.
    if (
        not markers
        and catalog_context
        and _matches_authorized_catalog(
            stripped_no_markers,
            claim_terms,
            claim_nums,
            catalog_context,
            require_exact=True,
        )
    ):
        return ClaimVerificationResult(
            claim_index=claim_index,
            claim_text=claim_text,
            markers=[],
            cleve_status="SUPPORTED",
            verification_score=0.9,
            explanation="Verified against authorized workspace document catalog metadata.",
            evidence_trust_status="VERIFIED",
        )

    # Check if retrieved chunks contradict each other on the claim's quantitative topic
    claim_quant = extract_claims_and_values(chunk_id="claim", text=stripped_no_markers)
    context_quant_by_topic: dict[str, set[str]] = {}
    for ch in chunks:
        for q in extract_claims_and_values(chunk_id=ch.chunk_id or "ctx", text=ch.text):
            context_quant_by_topic.setdefault(q.topic_key, set()).add(q.normalized_value)

    prioritized_indices: list[int] = [
        i for i in markers if 1 <= i <= len(chunks)
    ] or list(range(1, len(chunks) + 1))

    def _best_matching_sentence(chunk_text: str) -> tuple[str, float]:
        """Return the sentence inside ``chunk_text`` with highest overlap to ``claim_terms``."""
        sentences = [s.strip() for s in _SENTENCE_SPLIT_RE.split(chunk_text or "") if s.strip()]
        if len(sentences) <= 1:
            t_set = _terms(chunk_text)
            return chunk_text, len(claim_terms & t_set) / max(1, len(claim_terms))
        best_s = chunk_text
        best_s_cov = -1.0
        for sent in sentences:
            s_terms = _terms(sent)
            s_cov = len(claim_terms & s_terms) / max(1, len(claim_terms))
            if s_cov > best_s_cov:
                best_s_cov = s_cov
                best_s = sent
        return best_s, max(0.0, best_s_cov)

    scored_matches: list[tuple[int, float, set[str], bool, str]] = []
    for idx in range(1, len(chunks) + 1):
        chunk = chunks[idx - 1]
        chunk_terms = _terms(chunk.text)
        chunk_nums = _numbers(chunk.text)
        overlap = claim_terms & chunk_terms
        coverage = len(overlap) / max(1, len(claim_terms))
        best_sent, best_sent_cov = _best_matching_sentence(chunk.text)
        # Prefer sentence-level polarity and numbers when a single sentence
        # closely matches the claim so adjacent conditional clauses (e.g.
        # "No note for 1-2 days" vs "Mandatory note for 3+ days") do not
        # falsely contradict one another inside the same chunk.
        eval_text = best_sent if best_sent_cov >= 0.35 else chunk.text
        eval_nums = _numbers(eval_text) if best_sent_cov >= 0.35 else chunk_nums
        num_mismatch = False
        if claim_nums and not claim_nums.issubset(eval_nums):
            num_mismatch = True

        # Check polarity clash when topic overlap is meaningful
        polarity_clash = False
        if coverage >= 0.35:
            c_neg = bool(_NEGATION_RE.search(stripped_no_markers))
            e_neg = bool(_NEGATION_RE.search(eval_text))
            c_aff = bool(_AFFIRMATION_RE.search(stripped_no_markers))
            e_aff = bool(_AFFIRMATION_RE.search(eval_text))
            if (c_neg and not e_neg and e_aff) or (c_aff and not c_neg and e_neg):
                polarity_clash = True

        # Heuristic conflict signal: explicit number conflict on shared topic
        numeric_contradiction = False
        if coverage >= 0.4 and claim_nums and eval_nums and not claim_nums.issubset(eval_nums):
            numeric_contradiction = True

        scored_matches.append(
            (
                idx,
                coverage,
                overlap,
                polarity_clash or numeric_contradiction or num_mismatch,
                eval_text,
            )
        )

    # Best cited or overall matching chunk
    cited_matches = [m for m in scored_matches if m[0] in prioritized_indices]
    best_idx, best_cov, _, _, _ = max(
        cited_matches or scored_matches, key=lambda item: item[1]
    )
    supporting_indices = [
        idx for idx, cov, _, _, _ in scored_matches if cov >= max(0.25, support_threshold * 0.65)
    ]
    if not supporting_indices and best_cov > 0.15:
        supporting_indices = [best_idx]

    trust_map = doc_trust_statuses or {}
    supporting_trusts = [
        trust_map.get(chunks[i - 1].document_id, "VERIFIED")
        for i in supporting_indices
    ]
    agg_trust = worst_trust_status(supporting_trusts)

    # 1. Multi-source conflict detection (open KBPDE conflict or chunk disagreement)
    supporting_doc_ids = {chunks[i - 1].document_id for i in supporting_indices}
    has_open_conflict = bool(
        open_conflict_doc_ids and (supporting_doc_ids & open_conflict_doc_ids)
    )
    topic_disagreement = any(
        len(context_quant_by_topic.get(cq.topic_key, set())) > 1 for cq in claim_quant
    )
    # Compare numbers across top-matching chunks at the same topic specificity
    # so a partial neighbor (e.g. annual leave missing "sick") never triggers a
    # fake disagreement against an exact match (sick leave).
    max_cov_overall = max((cov for _, cov, _, _, _ in scored_matches), default=0.0)
    peer_threshold = max(0.6, max_cov_overall - 0.05) if max_cov_overall >= 0.85 else 0.45
    high_overlap_evals = [
        eval_text
        for _, cov, _, _, eval_text in scored_matches
        if cov >= peer_threshold
    ]
    if len(high_overlap_evals) >= 2:
        chunk_num_sets = {
            frozenset(_numbers(et)) for et in high_overlap_evals if _numbers(et)
        }
        if len(chunk_num_sets) > 1:
            topic_disagreement = True
    if topic_disagreement or (
        has_open_conflict and len(supporting_doc_ids) >= 1 and best_cov >= 0.3
    ):
        return ClaimVerificationResult(
            claim_index=claim_index,
            claim_text=claim_text,
            markers=markers,
            cleve_status="CONFLICTING_EVIDENCE",
            verification_score=round(min(0.6, best_cov), 3),
            explanation=(
                "Authorized documents contain conflicting statements or values for this topic."
            ),
            evidence_trust_status=agg_trust,
            supporting_chunk_indices=supporting_indices or [best_idx],
        )

    # 2. Direct contradiction check (opposite polarity or conflicting numeric value).
    # Scope to cited chunk(s) when markers are given and to peers matching the
    # same topic specificity so a less-specific neighbor (e.g. annual leave missing
    # "sick") never contradicts a verbatim match from the cited source.
    contradiction_candidates = cited_matches or scored_matches
    min_contra_cov = max(0.4, peer_threshold) if not markers else 0.4
    for idx, cov, _, mismatch, eval_text in contradiction_candidates:
        if cov >= min_contra_cov and mismatch:
            chunk = chunks[idx - 1]
            c_neg = bool(_NEGATION_RE.search(stripped_no_markers))
            e_neg = bool(_NEGATION_RE.search(eval_text))
            e_aff = bool(_AFFIRMATION_RE.search(eval_text))
            c_aff = bool(_AFFIRMATION_RE.search(stripped_no_markers))
            e_nums = _numbers(eval_text)
            if (c_neg != e_neg and (e_aff or c_aff)) or (
                claim_nums and e_nums and not claim_nums.issubset(e_nums)
            ):
                return ClaimVerificationResult(
                    claim_index=claim_index,
                    claim_text=claim_text,
                    markers=markers,
                    cleve_status="CONTRADICTED",
                    verification_score=round(max(0.05, 1.0 - cov), 3),
                    explanation=(
                        f"Claim numbers or policy polarity conflict with retrieved evidence "
                        f"in '{chunk.filename or chunk.document_id}'."
                    ),
                    evidence_trust_status=agg_trust,
                    supporting_chunk_indices=[idx],
                )

    # 3. Entailment check (must clear lexical coverage AND verify all numbers present)
    best_chunk = chunks[best_idx - 1]
    best_chunk_nums = _numbers(best_chunk.text)
    nums_grounded = claim_nums.issubset(best_chunk_nums) if claim_nums else True
    if best_cov >= support_threshold and nums_grounded:
        return ClaimVerificationResult(
            claim_index=claim_index,
            claim_text=claim_text,
            markers=markers or supporting_indices[:2],
            cleve_status="SUPPORTED",
            verification_score=round(min(1.0, max(best_cov, 0.72)), 3),
            explanation=(
                f"Verified against '{best_chunk.filename or best_chunk.document_id}' "
                f"(term coverage {best_cov:.2f}; heuristic entailment score, "
                "not calibrated probability)."
            ),
            evidence_trust_status=agg_trust,
            supporting_chunk_indices=supporting_indices or [best_idx],
        )

    if best_cov >= 0.22:
        reason = (
            "Numeric value(s) in claim were not found verbatim in supporting passage."
            if not nums_grounded
            else f"Only partial factual overlap ({best_cov:.2f}) found in retrieved evidence."
        )
        return ClaimVerificationResult(
            claim_index=claim_index,
            claim_text=claim_text,
            markers=markers or [best_idx],
            cleve_status="PARTIALLY_SUPPORTED",
            verification_score=round(best_cov, 3),
            explanation=reason,
            evidence_trust_status=agg_trust,
            supporting_chunk_indices=supporting_indices or [best_idx],
        )

    if not markers and best_cov < 0.4 and _matches_authorized_catalog(
        stripped_no_markers, claim_terms, claim_nums, catalog_context
    ):
        return ClaimVerificationResult(
            claim_index=claim_index,
            claim_text=claim_text,
            markers=[],
            cleve_status="SUPPORTED",
            verification_score=0.9,
            explanation="Verified against authorized workspace document catalog metadata.",
            evidence_trust_status="VERIFIED",
        )

    return ClaimVerificationResult(
        claim_index=claim_index,
        claim_text=claim_text,
        markers=markers,
        cleve_status="INSUFFICIENT_EVIDENCE",
        verification_score=round(best_cov, 3),
        explanation=(
            "Claim could not be grounded in retrieved authorized passages "
            f"(max term coverage {best_cov:.2f})."
        ),
        evidence_trust_status=agg_trust,
        supporting_chunk_indices=[],
    )


def summarize_overall_cleve_status(claims: list[ClaimVerificationResult]) -> str:
    statuses = [c.cleve_status for c in claims]
    if not statuses:
        return "NOT_VERIFIABLE"
    if "CONTRADICTED" in statuses:
        return "CONTRADICTED"
    if "CONFLICTING_EVIDENCE" in statuses:
        return "CONFLICTING_EVIDENCE"
    if "INSUFFICIENT_EVIDENCE" in statuses:
        return "PARTIALLY_SUPPORTED" if "SUPPORTED" in statuses else "INSUFFICIENT_EVIDENCE"
    if "PARTIALLY_SUPPORTED" in statuses:
        return "PARTIALLY_SUPPORTED"
    if all(s == "NOT_VERIFIABLE" for s in statuses):
        return "NOT_VERIFIABLE"
    return "SUPPORTED"


class CleveService:
    """Real-time claim verification + bounded correction service."""

    def __init__(self, db: AsyncSession, *, settings: Settings | None = None) -> None:
        self.db = db
        self.settings = settings or Settings(_env_file=None)
        self.audit = AuditService(db)

    async def load_document_verification_context(
        self, *, tenant_id: uuid.UUID, chunks: list[RetrievedChunk]
    ) -> tuple[dict[str, int], dict[str, str], set[str]]:
        """Load authoritative doc versions, KBPDE trust statuses, and open conflicts."""
        doc_uuids: list[uuid.UUID] = []
        doc_id_strs: set[str] = set()
        for chunk in chunks:
            doc_id_strs.add(str(chunk.document_id))
            try:
                doc_uuids.append(uuid.UUID(str(chunk.document_id)))
            except ValueError:
                continue

        doc_versions: dict[str, int] = {}
        doc_trust_statuses: dict[str, str] = {}
        open_conflict_docs: set[str] = set()
        if not doc_uuids:
            return doc_versions, doc_trust_statuses, open_conflict_docs

        rows = (
            await self.db.execute(
                select(
                    Document.id, Document.version_number, Document.security_status
                ).where(Document.tenant_id == tenant_id, Document.id.in_(doc_uuids))
            )
        ).all()
        for doc_id, version_num, sec_status in rows:
            key = str(doc_id)
            doc_versions[key] = int(version_num or 1)
            doc_trust_statuses[key] = str(sec_status or "VERIFIED")

        conflicts = (
            await self.db.execute(
                select(KnowledgeConflict.doc_a_id, KnowledgeConflict.doc_b_id).where(
                    KnowledgeConflict.tenant_id == tenant_id,
                    KnowledgeConflict.review_status == "OPEN",
                    (KnowledgeConflict.doc_a_id.in_(doc_uuids))
                    | (KnowledgeConflict.doc_b_id.in_(doc_uuids)),
                )
            )
        ).all()
        for doc_a, doc_b in conflicts:
            if doc_a and str(doc_a) in doc_id_strs:
                open_conflict_docs.add(str(doc_a))
            if doc_b and str(doc_b) in doc_id_strs:
                open_conflict_docs.add(str(doc_b))

        return doc_versions, doc_trust_statuses, open_conflict_docs

    async def validate_generated_answer(
        self,
        *,
        tenant_id: uuid.UUID,
        question: str,
        draft_content: str,
        context: list[RetrievedChunk],
        collection_names: dict[str, str],
        provider: Any | None = None,
        max_tokens: int = 1024,
        preloaded_context: tuple[dict[str, int], dict[str, str], set[str]] | None = None,
        catalog_context: str = "",
    ) -> ValidatedAnswerResult:
        """Verify draft claims against authorized chunks; allow at most 1 regeneration."""
        if preloaded_context is not None:
            doc_versions, doc_trust_statuses, open_conflict_docs = preloaded_context
        else:
            doc_versions, doc_trust_statuses, open_conflict_docs = (
                await self.load_document_verification_context(
                    tenant_id=tenant_id, chunks=context
                )
            )
        support_threshold = float(getattr(self.settings, "cleve_support_threshold", 0.65))
        max_regen = int(getattr(self.settings, "cleve_max_regenerations", 1))
        cleve_enabled = bool(getattr(self.settings, "cleve_enabled", True))

        content = (draft_content or "").strip()
        claims_out = self._evaluate_text(
            text=content,
            chunks=context,
            support_threshold=support_threshold,
            open_conflict_docs=open_conflict_docs,
            doc_trust_statuses=doc_trust_statuses,
            catalog_context=catalog_context,
        )

        regen_attempts = 0
        if cleve_enabled and max_regen > 0 and context:
            failing = [
                c
                for c in claims_out
                if c.cleve_status in {"CONTRADICTED", "INSUFFICIENT_EVIDENCE"}
            ]
            if failing:
                regen_attempts = 1
                revised_text = None
                if provider is not None:
                    revised_text = await self._regenerate_once(
                        provider=provider,
                        question=question,
                        failing_claims=failing,
                        context=context,
                        max_tokens=max_tokens,
                    )
                if revised_text:
                    revised_claims = self._evaluate_text(
                        text=revised_text,
                        chunks=context,
                        support_threshold=support_threshold,
                        open_conflict_docs=open_conflict_docs,
                        doc_trust_statuses=doc_trust_statuses,
                        catalog_context=catalog_context,
                    )
                    # Only replace draft if regeneration reduced severe failures; never loop.
                    severe_before = sum(
                        1
                        for c in claims_out
                        if c.cleve_status in {"CONTRADICTED", "INSUFFICIENT_EVIDENCE"}
                    )
                    severe_after = sum(
                        1
                        for c in revised_claims
                        if c.cleve_status in {"CONTRADICTED", "INSUFFICIENT_EVIDENCE"}
                    )
                    if severe_after <= severe_before:
                        content = revised_text
                        claims_out = revised_claims

                # Final non-looping qualification pass: never present contradicted/unverified
                # claims as unqualified fact if regeneration could not resolve them.
                still_bad = [
                    c
                    for c in claims_out
                    if c.cleve_status in {"CONTRADICTED", "INSUFFICIENT_EVIDENCE"}
                ]
                if still_bad:
                    qualified_parts: list[str] = []
                    for c in claims_out:
                        if c.cleve_status == "CONTRADICTED":
                            note = (
                                "[Unverified — contradicted by authorized documents; "
                                f"excluded: {c.explanation}]"
                            )
                            c.validated_text = note
                            qualified_parts.append(note)
                        elif c.cleve_status == "INSUFFICIENT_EVIDENCE":
                            note = (
                                f"{c.claim_text} "
                                "[Note: insufficient evidence in authorized sources]"
                            )
                            c.validated_text = note
                            qualified_parts.append(note)
                        else:
                            qualified_parts.append(c.claim_text)
                    content = " ".join(qualified_parts).strip()

        citations = build_citations(content, context, collection_names)
        has_conflict = bool(open_conflict_docs) or any(
            c.cleve_status == "CONFLICTING_EVIDENCE" for c in claims_out
        )
        return ValidatedAnswerResult(
            content=content,
            citations=citations,
            claims=claims_out,
            regeneration_attempts=regen_attempts,
            has_conflicting_evidence=has_conflict,
            doc_versions=doc_versions,
            doc_trust_statuses=doc_trust_statuses,
        )

    def _evaluate_text(
        self,
        *,
        text: str,
        chunks: list[RetrievedChunk],
        support_threshold: float,
        open_conflict_docs: set[str],
        doc_trust_statuses: dict[str, str],
        catalog_context: str = "",
    ) -> list[ClaimVerificationResult]:
        extracted = extract_claims_with_markers(text)
        return [
            verify_claim_against_chunks(
                claim_index=idx,
                claim_text=claim_text,
                markers=markers,
                chunks=chunks,
                support_threshold=support_threshold,
                open_conflict_doc_ids=open_conflict_docs,
                doc_trust_statuses=doc_trust_statuses,
                catalog_context=catalog_context,
            )
            for idx, (claim_text, markers) in enumerate(extracted, start=1)
        ]

    async def _regenerate_once(
        self,
        *,
        provider: Any,
        question: str,
        failing_claims: list[ClaimVerificationResult],
        context: list[RetrievedChunk],
        max_tokens: int,
    ) -> str | None:
        issues = "\n".join(
            f"- Claim {c.claim_index} ({c.cleve_status}): {c.claim_text} | Reason: {c.explanation}"
            for c in failing_claims[:5]
        )
        correction_prompt = (
            f"Question: {question}\n\n"
            "Rewrite the answer using ONLY facts explicitly supported by the authorized "
            "context chunks with [n] citations. Remove or explicitly qualify any statement "
            "flagged below:\n"
            f"{issues}"
        )
        try:
            bounded = bound_context(context, max_chunks=5)
            result = await provider.generate(
                system=SYSTEM_PROMPT,
                prompt=correction_prompt,
                context=bounded,
                max_tokens=max_tokens,
            )
            revised = (result.content or "").strip()
            return revised or None
        except Exception:  # noqa: BLE001 - deterministic fallback handles failures
            logger.debug("CLEVE single regeneration pass skipped", exc_info=True)
            return None

    async def verify_stored_message(
        self,
        *,
        tenant: Tenant,
        user: User,
        role: Role,
        message_id: uuid.UUID,
        ip_address: str | None = None,
        user_agent: str | None = None,
    ) -> CleveMessageVerifyOut:
        """Re-verify an existing assistant message against current authorized evidence."""
        from app.services.rele_service import ReleLineageService

        resolved = await ConversationRepository(self.db).get_message(tenant.id, message_id)
        if resolved is None:
            raise NotFoundError("MESSAGE_NOT_FOUND")
        message, conversation = resolved
        if conversation.user_id != user.id:
            raise NotFoundError("MESSAGE_NOT_FOUND")

        lineage_rows = list(
            (
                await self.db.execute(
                    select(AnswerEvidenceLineage)
                    .where(
                        AnswerEvidenceLineage.tenant_id == tenant.id,
                        AnswerEvidenceLineage.message_id == message.id,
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
                        AnswerClaim.tenant_id == tenant.id,
                        AnswerClaim.message_id == message.id,
                    )
                    .order_by(AnswerClaim.claim_index.asc())
                )
            )
            .scalars()
            .all()
        )
        rele_svc = ReleLineageService(self.db, settings=self.settings)
        doc_states = await rele_svc._authorized_document_states(
            tenant_id=tenant.id,
            user_id=user.id,
            role=role,
            candidate_doc_ids=[lin.source_document_id for lin in lineage_rows],
        )
        allowed_docs = set(doc_states)
        revoked_docs = {
            lin.source_document_id
            for lin in lineage_rows
            if lin.source_document_id not in allowed_docs
        }
        stale_docs = {
            lin.source_document_id
            for lin in lineage_rows
            if lin.source_document_id in doc_states
            and rele_svc._is_lineage_stale(lin, doc_states[lin.source_document_id])
        }
        authorized_chunk_ids = [
            lin.chunk_id
            for lin in lineage_rows
            if lin.source_document_id in allowed_docs and lin.evidence_status == "ACTIVE"
        ]
        chunk_rows: dict[str, DocumentChunk] = {}
        if authorized_chunk_ids:
            for ch in (
                await self.db.execute(
                    select(DocumentChunk).where(
                        DocumentChunk.tenant_id == tenant.id,
                        DocumentChunk.chunk_id.in_(authorized_chunk_ids),
                    )
                )
            ).scalars():
                chunk_rows[ch.chunk_id] = ch

        chunks: list[RetrievedChunk] = []
        for lin in lineage_rows:
            if lin.source_document_id not in allowed_docs:
                continue
            ch = chunk_rows.get(lin.chunk_id)
            if ch is None:
                continue
            chunks.append(
                RetrievedChunk(
                    text=ch.text,
                    score=float(lin.relevance_score or 0.0),
                    document_id=str(ch.document_id),
                    collection_id=str(ch.collection_id) if ch.collection_id else None,
                    page_number=int(ch.page or 1),
                    chunk_id=ch.chunk_id,
                    filename=ch.filename,
                )
            )

        doc_versions, doc_trust_statuses, open_conflict_docs = (
            await self.load_document_verification_context(
                tenant_id=tenant.id, chunks=chunks
            )
        )
        support_threshold = float(getattr(self.settings, "cleve_support_threshold", 0.65))

        results: list[ClaimVerificationResult] = []
        serialized_claims: list[AnswerClaimOut] = []
        links_by_claim: dict[uuid.UUID, list[ClaimEvidenceLink]] = {}
        if claim_rows:
            for lk in (
                await self.db.execute(
                    select(ClaimEvidenceLink).where(
                        ClaimEvidenceLink.tenant_id == tenant.id,
                        ClaimEvidenceLink.claim_id.in_([c.id for c in claim_rows]),
                    )
                )
            ).scalars():
                links_by_claim.setdefault(lk.claim_id, []).append(lk)

        for cl in claim_rows:
            links = links_by_claim.get(cl.id, [])
            linked_docs = [str(lk.document_id) if lk.document_id else "" for lk in links]
            has_revoked = (
                (not linked_docs and bool(revoked_docs))
                or any(not d or d not in allowed_docs for d in linked_docs)
            )
            has_stale = (not has_revoked) and (
                (not linked_docs and bool(stale_docs))
                or any(d in stale_docs for d in linked_docs)
            )
            markers = [int(m.group(1)) for m in _CITATION_MARKER_RE.finditer(cl.claim_text)]
            if has_revoked:
                res = ClaimVerificationResult(
                    claim_index=cl.claim_index,
                    claim_text="[Redacted: supporting access revoked]",
                    markers=markers,
                    cleve_status="INSUFFICIENT_EVIDENCE",
                    verification_score=0.0,
                    explanation="Supporting evidence document access was revoked or deleted.",
                    evidence_trust_status="REVOKED",
                )
                cl.verification_status = "REVALIDATION_REQUIRED"
            else:
                res = verify_claim_against_chunks(
                    claim_index=cl.claim_index,
                    claim_text=cl.revalidated_text or cl.claim_text,
                    markers=markers,
                    chunks=chunks,
                    support_threshold=support_threshold,
                    open_conflict_doc_ids=open_conflict_docs,
                    doc_trust_statuses=doc_trust_statuses,
                )
                if has_stale and res.cleve_status != "SUPPORTED":
                    cl.verification_status = "REVALIDATION_REQUIRED"
            cl.cleve_status = res.cleve_status
            cl.verification_score = res.verification_score
            cl.verification_explanation = res.explanation
            cl.evidence_trust_status = res.evidence_trust_status
            cl.last_revalidated_at = utcnow()
            results.append(res)
            if has_revoked:
                serialized_claims.append(
                    rele_svc._redacted_claim_out(
                        cl,
                        links=links,
                        allowed_doc_ids=allowed_docs,
                        effective_status=cl.verification_status,
                        reason="revoked",
                    )
                )
            elif has_stale and res.cleve_status != "SUPPORTED":
                serialized_claims.append(
                    rele_svc._redacted_claim_out(
                        cl,
                        links=links,
                        allowed_doc_ids=allowed_docs,
                        effective_status="REVALIDATION_REQUIRED",
                        reason="stale",
                    )
                )
            else:
                serialized_claims.append(
                    AnswerClaimOut(
                        id=str(cl.id),
                        claim_index=cl.claim_index,
                        claim_text=cl.claim_text,
                        verification_status=cl.verification_status,  # type: ignore[arg-type]
                        cleve_status=cl.cleve_status,  # type: ignore[arg-type]
                        verification_score=cl.verification_score,
                        verification_explanation=cl.verification_explanation,
                        evidence_trust_status=cl.evidence_trust_status,
                        regeneration_attempts=cl.regeneration_attempts,
                        validated_text=cl.validated_text,
                        revalidated_text=cl.revalidated_text,
                        last_revalidated_at=cl.last_revalidated_at,
                        supporting_document_ids=[
                            d for d in linked_docs if d and d in allowed_docs
                        ],
                        supporting_chunk_ids=[
                            lk.chunk_id
                            for lk in links
                            if lk.document_id and str(lk.document_id) in allowed_docs
                        ],
                    )
                )

        await self.audit.log(
            user=user,
            tenant=tenant,
            action="CLEVE_MESSAGE_VERIFIED",
            resource_type="message",
            resource_id=message.id,
            resource_label=conversation.title,
            ip_address=ip_address,
            user_agent=user_agent,
            metadata={"claim_count": str(len(claim_rows))},
        )
        await self.db.commit()

        overall = summarize_overall_cleve_status(results)
        supported_count = sum(1 for r in results if r.cleve_status == "SUPPORTED")
        flagged_count = sum(
            1
            for r in results
            if r.cleve_status in {
                "CONTRADICTED",
                "CONFLICTING_EVIDENCE",
                "INSUFFICIENT_EVIDENCE",
                "PARTIALLY_SUPPORTED",
            }
        )
        safe_view = (
            await rele_svc.authorize_messages(
                tenant=tenant, user=user, role=role, messages=[message]
            )
        )[0]
        return CleveMessageVerifyOut(
            message_id=str(message.id),
            conversation_id=str(conversation.id),
            content=safe_view.content,
            citations=safe_view.citations or [],
            overall_status=overall,  # type: ignore[arg-type]
            regeneration_attempts=max((c.regeneration_attempts for c in claim_rows), default=0),
            revalidation_required=bool(
                safe_view.revalidation_required
                or any(
                    c.verification_status in {"REVALIDATION_REQUIRED", "REVOKED_EVIDENCE"}
                    for c in claim_rows
                )
            ),
            has_conflicting_evidence=any(
                c.cleve_status == "CONFLICTING_EVIDENCE" for c in claim_rows
            ),
            supported_count=supported_count,
            flagged_count=flagged_count,
            claims=serialized_claims,
        )

    @staticmethod
    def _classify_overview_claim(
        *,
        db_cleve_status: str,
        db_verif_status: str,
        entries: list[tuple[ClaimEvidenceLink, AnswerEvidenceLineage | None]],
        doc_states: dict[str, tuple[int, str]],
        conflicted_docs: set[str],
        rele_svc: Any,
    ) -> tuple[str, str, str, bool, str | None, list[str], list[str]]:
        """Evaluate live authorization, version/trust parity, and redaction policy.

        Returns ``(cleve_status, verif_status, trust_status, redact, redaction_reason,
        valid_doc_ids, valid_chunk_ids)``.
        """
        if not entries:
            verif = (
                "REVALIDATION_REQUIRED"
                if db_verif_status == "REVALIDATION_REQUIRED"
                else "UNSUPPORTED"
            )
            return ("NOT_VERIFIABLE", verif, "UNVERIFIED", True, "unlinked", [], [])

        has_deleted = False
        has_revoked = False
        has_outdated = False
        valid_doc_ids: list[str] = []
        valid_chunk_ids: list[str] = []

        for lk, lin in entries:
            if lk.document_id is None:
                has_deleted = True
                continue
            doc_id = str(lk.document_id)
            if lin is not None and lin.evidence_status == "DELETED":
                has_deleted = True
                continue
            if doc_id not in doc_states or (
                lin is not None and lin.evidence_status == "REVOKED"
            ):
                has_revoked = True
                continue
            if lin is not None and rele_svc._is_lineage_stale(lin, doc_states[doc_id]):
                has_outdated = True
                continue
            valid_doc_ids.append(doc_id)
            valid_chunk_ids.append(lk.chunk_id)

        if has_revoked or has_deleted:
            verif = (
                "UNSUPPORTED"
                if db_verif_status == "UNSUPPORTED"
                else "REVOKED_EVIDENCE"
            )
            trust = "DELETED" if has_deleted and not has_revoked else "REVOKED"
            reason = "deleted" if has_deleted and not has_revoked else "revoked"
            return (
                "INSUFFICIENT_EVIDENCE",
                verif,
                trust,
                True,
                reason,
                valid_doc_ids,
                valid_chunk_ids,
            )

        if has_outdated:
            return (
                "INSUFFICIENT_EVIDENCE",
                "REVALIDATION_REQUIRED",
                "OUTDATED",
                True,
                "outdated",
                valid_doc_ids,
                valid_chunk_ids,
            )

        if any(doc_id in conflicted_docs for doc_id in valid_doc_ids) or (
            db_cleve_status == "CONFLICTING_EVIDENCE"
        ):
            verif = (
                "REVALIDATION_REQUIRED"
                if any(doc_id in conflicted_docs for doc_id in valid_doc_ids)
                else db_verif_status
            )
            return (
                "CONFLICTING_EVIDENCE",
                verif,
                "CONFLICTED",
                False,
                None,
                valid_doc_ids,
                valid_chunk_ids,
            )

        return (
            db_cleve_status,
            db_verif_status,
            "VERIFIED",
            False,
            None,
            valid_doc_ids,
            valid_chunk_ids,
        )

    async def overview(
        self,
        *,
        tenant_id: uuid.UUID,
        user_id: uuid.UUID | None = None,
        role: Role | None = None,
        limit: int = 50,
    ) -> CleveOverviewOut:
        """Administrative security audit view over tenant CLEVE claims (fail-closed)."""
        from app.services.rele_service import ReleLineageService

        if user_id is None or role is None:
            raise AuthorizationError(
                "AUTHORIZATION_CHECK_FAILED",
                "Authenticated principal and role are required for claims overview.",
            )

        try:
            membership = await UserRepository(self.db).membership(user_id, tenant_id)
        except Exception as exc:  # noqa: BLE001 - fail closed
            logger.exception("Fail-closed membership lookup error in CLEVE overview")
            raise AppError(
                "AUTHORIZATION_CHECK_FAILED",
                "Could not verify tenant access permissions.",
                status_code=503,
            ) from exc

        if membership is None:
            raise AuthorizationError(
                "TENANT_ACCESS_DENIED",
                "You are not a member of the requested organization.",
            )
        live_role = membership.role
        if not has_permission(live_role, "view_audit_logs"):
            raise AuthorizationError(
                "INSUFFICIENT_ROLE",
                "This action requires the 'view_audit_logs' permission.",
            )

        all_claims = list(
            (
                await self.db.execute(
                    select(
                        AnswerClaim.id,
                        AnswerClaim.cleve_status,
                        AnswerClaim.verification_status,
                    ).where(AnswerClaim.tenant_id == tenant_id)
                )
            ).all()
        )
        recent_claims_rows = list(
            (
                await self.db.execute(
                    select(AnswerClaim)
                    .where(AnswerClaim.tenant_id == tenant_id)
                    .order_by(AnswerClaim.created_at.desc())
                    .limit(limit)
                )
            )
            .scalars()
            .all()
        )

        link_entries_by_claim: dict[
            uuid.UUID, list[tuple[ClaimEvidenceLink, AnswerEvidenceLineage | None]]
        ] = {}
        candidate_doc_ids: set[str] = set()
        if all_claims:
            joined_rows = (
                await self.db.execute(
                    select(ClaimEvidenceLink, AnswerEvidenceLineage)
                    .outerjoin(
                        AnswerEvidenceLineage,
                        ClaimEvidenceLink.lineage_id == AnswerEvidenceLineage.id,
                    )
                    .where(ClaimEvidenceLink.tenant_id == tenant_id)
                )
            ).all()
            for lk, lin in joined_rows:
                link_entries_by_claim.setdefault(lk.claim_id, []).append((lk, lin))
                if lk.document_id:
                    candidate_doc_ids.add(str(lk.document_id))
                elif lin is not None and lin.source_document_id:
                    candidate_doc_ids.add(str(lin.source_document_id))

        rele_svc = ReleLineageService(self.db, settings=self.settings)
        doc_states = await rele_svc._authorized_document_states(
            tenant_id=tenant_id,
            user_id=user_id,
            role=live_role,
            candidate_doc_ids=candidate_doc_ids,
        )
        conflicted_docs = await rele_svc._conflicted_document_ids(
            tenant_id=tenant_id, candidate_doc_ids=set(doc_states)
        )

        counts: dict[str, int] = {}
        classifications: dict[
            uuid.UUID, tuple[str, str, str, bool, str | None, list[str], list[str]]
        ] = {}
        for claim_id, db_cleve, db_verif in all_claims:
            classified = self._classify_overview_claim(
                db_cleve_status=str(db_cleve),
                db_verif_status=str(db_verif),
                entries=link_entries_by_claim.get(claim_id, []),
                doc_states=doc_states,
                conflicted_docs=conflicted_docs,
                rele_svc=rele_svc,
            )
            classifications[claim_id] = classified
            eff_cleve = classified[0]
            counts[eff_cleve] = counts.get(eff_cleve, 0) + 1

        _redaction_messages = {
            "revoked": (
                "[Redacted: supporting evidence revoked or unavailable]",
                "Supporting document access was revoked or blocked; claim content redacted.",
            ),
            "deleted": (
                "[Redacted: supporting source document deleted]",
                "Supporting document was deleted; claim content redacted.",
            ),
            "outdated": (
                "[Redacted: supporting evidence outdated or downgraded; revalidation required]",
                "Supporting document version or trust status changed; revalidation required.",
            ),
            "unlinked": (
                "[Redacted: supporting evidence unverified (no evidence links)]",
                "Claim has no verifiable evidence links; content withheld fail-closed.",
            ),
        }

        recent_out: list[CleveClaimVerificationOut] = []
        for cl in recent_claims_rows:
            (
                eff_cleve,
                eff_verif,
                eff_trust,
                redact,
                reason,
                valid_docs,
                valid_chunks,
            ) = classifications[cl.id]
            if redact:
                claim_text, explanation = _redaction_messages[reason or "revoked"]
                validated_text = None
                score = 0.0
            else:
                claim_text = cl.claim_text
                explanation = cl.verification_explanation
                validated_text = cl.validated_text
                score = cl.verification_score
                if eff_trust == "VERIFIED":
                    eff_trust = cl.evidence_trust_status

            recent_out.append(
                CleveClaimVerificationOut(
                    id=str(cl.id),
                    message_id=str(cl.message_id),
                    claim_index=cl.claim_index,
                    claim_text=claim_text,
                    cleve_status=eff_cleve,  # type: ignore[arg-type]
                    verification_status=eff_verif,  # type: ignore[arg-type]
                    verification_score=score,
                    verification_explanation=explanation,
                    evidence_trust_status=eff_trust,
                    regeneration_attempts=cl.regeneration_attempts,
                    validated_text=validated_text,
                    supporting_document_ids=valid_docs,
                    supporting_chunk_ids=valid_chunks,
                    created_at=cl.created_at,
                )
            )
        return CleveOverviewOut(
            total_claims=len(all_claims),
            supported_claims=counts.get("SUPPORTED", 0),
            partially_supported_claims=counts.get("PARTIALLY_SUPPORTED", 0),
            insufficient_claims=counts.get("INSUFFICIENT_EVIDENCE", 0),
            contradicted_claims=counts.get("CONTRADICTED", 0),
            conflicting_claims=counts.get("CONFLICTING_EVIDENCE", 0),
            not_verifiable_claims=counts.get("NOT_VERIFIABLE", 0),
            recent_claims=recent_out,
        )
