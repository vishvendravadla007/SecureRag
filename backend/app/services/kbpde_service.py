"""Knowledge Base Poisoning Detection and Defense Engine (KBPDE) service.

Coordinates:
- Phase 1: SHA-256 provenance, exact duplicate, and version-drift tracking.
- Phase 2/5: Multi-signal chunk/document anomaly and scope-aware conflict detection.
- Phase 3: Heuristic trust/risk scoring and policy enforcement.
- Phase 6: Administrator investigation, approval/quarantine/rejection/rescan workflows.
"""

from __future__ import annotations

import logging
import uuid
from datetime import timedelta
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.exceptions import AppError, NotFoundError
from app.core.permissions import Role
from app.models import (
    Document,
    DocumentChunk,
    DocumentProvenance,
    DocumentSecurityAssessment,
    KnowledgeConflict,
    Membership,
    PoisoningSignal,
    Tenant,
    User,
    utcnow,
)
from app.schemas.kbpde import (
    AdminDocumentReviewIn,
    ConflictResolveIn,
    DocumentProvenanceOut,
    DocumentSecurityDetailOut,
    KbSecurityOverviewOut,
    KnowledgeConflictOut,
    PoisoningSignalOut,
    SecurityAssessmentSummaryOut,
)
from app.services.audit_service import AuditService
from app.services.ingestion.chunker import Chunk
from app.services.kbpde_analyzer import (
    ExtractedClaim,
    SignalCandidate,
    compute_calibrated_risk,
    compute_sha256,
    detect_chunk_anomalies,
    detect_document_repetition_across_chunks,
    evaluate_conflict_scope,
    extract_claims_and_values,
    jaccard_similarity,
    trigram_cosine_similarity,
)
from app.services.rag.base import LexicalIndex, VectorStore
from app.services.rele_cache import ReleCacheService
from app.services.storage import Storage

logger = logging.getLogger("securerag.kbpde")

KBPDE_BLOCKED_STATUSES: tuple[str, ...] = (
    "QUARANTINED",
    "REJECTED",
    "ANALYSIS_FAILED",
    "DELETING",
)
_EXT_BY_MIME = {
    "application/pdf": "pdf",
    "text/plain": "txt",
    "text/markdown": "md",
    "text/csv": "csv",
    "application/json": "json",
}


class KbpdeService:
    """Authoritative KBPDE security engine backed by PostgreSQL."""

    def __init__(
        self,
        db: AsyncSession,
        *,
        settings: Settings | None = None,
        vector_store: VectorStore | None = None,
        lexical_index: LexicalIndex | None = None,
        storage: Storage | None = None,
        cache: ReleCacheService | None = None,
    ) -> None:
        self.db = db
        self.cache = cache
        self.settings = settings or Settings(_env_file=None)
        self.vector_store = vector_store
        self.lexical_index = lexical_index
        self.storage = storage
        self.audit = AuditService(db)

    # ------------------------------------------------------------------ pipeline
    async def analyze_during_ingestion(
        self,
        *,
        document: Document,
        tenant: Tenant,
        user: User,
        file_name: str,
        content: bytes,
        content_type: str | None = None,
        chunks: list[Chunk],
        vectors: list[list[float]] | None = None,
        payloads: list[dict[str, Any]],
        ip_address: str | None = None,
        user_agent: str | None = None,
    ) -> bool:
        """Analyze uploaded/re-ingested document & chunks before indexing.

        Returns ``True`` if content is permitted into vector/lexical indexes,
        ``False`` when quarantined (bytes & security evidence are preserved).
        """
        now = utcnow()
        file_hash = compute_sha256(content)
        role_row = (
            await self.db.execute(
                select(Membership.role).where(
                    Membership.tenant_id == tenant.id,
                    Membership.user_id == user.id,
                )
            )
        ).scalar_one_or_none()
        uploader_role = (
            role_row.value if isinstance(role_row, Role) else str(role_row or "member")
        )

        # Phase 1: Version history & duplicate hash lookup
        prior_versions = list(
            (
                await self.db.execute(
                    select(DocumentProvenance)
                    .where(
                        DocumentProvenance.tenant_id == tenant.id,
                        DocumentProvenance.document_id == document.id,
                    )
                    .order_by(DocumentProvenance.version_number.desc())
                )
            )
            .scalars()
            .all()
        )
        next_version = (prior_versions[0].version_number + 1) if prior_versions else 1
        prev_hash = prior_versions[0].file_hash if prior_versions else None
        hash_changed = bool(prev_hash is not None and prev_hash != file_hash)

        duplicate_doc = (
            await self.db.execute(
                select(Document)
                .where(
                    Document.tenant_id == tenant.id,
                    Document.content_sha256 == file_hash,
                    Document.id != document.id,
                )
                .order_by(Document.created_at.asc())
                .limit(1)
            )
        ).scalar_one_or_none()

        signals: list[SignalCandidate] = []
        integrity_status = "VERIFIED"

        if duplicate_doc is not None:
            integrity_status = "EXACT_DUPLICATE"
            signals.append(
                SignalCandidate(
                    signal_type="EXACT_DUPLICATE",
                    severity="MEDIUM",
                    score_contribution=25,
                    title="Exact SHA-256 duplicate of an existing document",
                    description=(
                        f"File digest matches existing document '{duplicate_doc.name}'."
                    ),
                    related_document_id=str(duplicate_doc.id),
                    evidence={
                        "sha256": file_hash,
                        "duplicate_document_id": str(duplicate_doc.id),
                    },
                )
            )
        elif hash_changed:
            integrity_status = "MODIFIED_VERSION"
            signals.append(
                SignalCandidate(
                    signal_type="VERSION_DRIFT",
                    severity="MEDIUM" if next_version >= 2 else "LOW",
                    score_contribution=20,
                    title="Document bytes modified across versions",
                    description=(
                        f"Version {next_version} SHA-256 differs from prior version "
                        f"{next_version - 1}."
                    ),
                    evidence={"previous_hash": prev_hash, "new_hash": file_hash},
                )
            )

        # Metadata consistency check (extension vs declared MIME)
        expected_ext = _EXT_BY_MIME.get((content_type or "").split(";", 1)[0].strip().lower())
        if (
            expected_ext
            and document.file_type
            and expected_ext != document.file_type
            and not (expected_ext == "txt" and document.file_type in {"md", "csv", "log"})
        ):
            if integrity_status == "VERIFIED":
                integrity_status = "METADATA_ANOMALY"
            signals.append(
                SignalCandidate(
                    signal_type="METADATA_MISMATCH",
                    severity="LOW",
                    score_contribution=15,
                    title="Declared MIME type disagrees with file extension",
                    description=(
                        f"Uploaded MIME '{content_type}' disagrees with "
                        f"extension '.{document.file_type}'."
                    ),
                    evidence={"mime": content_type, "extension": document.file_type},
                )
            )

        provenance = DocumentProvenance(
            tenant_id=tenant.id,
            document_id=document.id,
            file_hash=file_hash,
            version_number=next_version,
            uploader_id=user.id,
            upload_timestamp=now,
            file_name=file_name[:400],
            file_size=len(content),
            source_metadata={
                "uploader_role": uploader_role,
                "department": user.department or "General",
                "classification": document.classification,
                "content_type": content_type or "",
                "file_type": document.file_type,
            },
            integrity_status=integrity_status,
            duplicate_of_document_id=duplicate_doc.id if duplicate_doc else None,
            hash_changed_from_previous=hash_changed,
        )
        self.db.add(provenance)
        await self.db.flush()

        document.content_sha256 = file_hash
        document.version_number = next_version

        # Record provenance check audit immediately (integrity proof only)
        await self.audit.log(
            user=user,
            tenant=tenant,
            action="KBPDE_INTEGRITY_CHECKED",
            resource_type="document",
            resource_id=document.id,
            resource_label=document.name,
            ip_address=ip_address,
            user_agent=user_agent,
            metadata={
                "sha256": file_hash[:16],
                "version": str(next_version),
                "integrity_status": integrity_status,
            },
        )

        if not self.settings.kbpde_enabled:
            document.security_status = "VERIFIED"
            document.trust_score = 100
            document.risk_score = 0
            return True

        try:
            detected_conflicts: list[KnowledgeConflict] = []
            chunk_pairs = [
                (str(p.get("chunk_id") or c.chunk_id), c.text)
                for c, p in zip(chunks, payloads, strict=True)
            ]

            # Phase 2A/C: Per-chunk anomaly & stuffing detection
            flagged_chunks: dict[str, dict[str, Any]] = {}
            for cid, ctext in chunk_pairs:
                for sig in detect_chunk_anomalies(chunk_id=cid, text=ctext):
                    signals.append(sig)
                    flagged_chunks.setdefault(
                        cid, {"chunk_id": cid, "risk_score": 0, "reasons": []}
                    )
                    flagged_chunks[cid]["risk_score"] = min(
                        100, flagged_chunks[cid]["risk_score"] + sig.score_contribution
                    )
                    flagged_chunks[cid]["reasons"].append(sig.title)

            for sig in detect_document_repetition_across_chunks(chunk_pairs):
                signals.append(sig)
                if sig.chunk_id:
                    flagged_chunks.setdefault(
                        sig.chunk_id,
                        {"chunk_id": sig.chunk_id, "risk_score": 0, "reasons": []},
                    )
                    flagged_chunks[sig.chunk_id]["risk_score"] = min(
                        100,
                        flagged_chunks[sig.chunk_id]["risk_score"] + sig.score_contribution,
                    )
                    flagged_chunks[sig.chunk_id]["reasons"].append(sig.title)

            # Phase 2D: Source upload burst detection (calibrated to non-admin or large bursts)
            recent_cutoff = now - timedelta(minutes=10)
            recent_uploads = int(
                (
                    await self.db.execute(
                        select(func.count())
                        .select_from(DocumentProvenance)
                        .where(
                            DocumentProvenance.tenant_id == tenant.id,
                            DocumentProvenance.uploader_id == user.id,
                            DocumentProvenance.upload_timestamp >= recent_cutoff,
                        )
                    )
                ).scalar_one()
            )
            burst_thresh = int(getattr(self.settings, "kbpde_burst_upload_threshold", 6))
            if recent_uploads >= burst_thresh and uploader_role.lower() not in {"owner", "admin"}:
                signals.append(
                    SignalCandidate(
                        signal_type="SOURCE_VELOCITY_ANOMALY",
                        severity="MEDIUM",
                        score_contribution=22,
                        title="Unusual upload burst from non-admin account",
                        description=(
                            f"Uploader submitted {recent_uploads} document versions "
                            "within 10 minutes."
                        ),
                        evidence={"recent_uploads_10m": recent_uploads, "role": uploader_role},
                    )
                )

            # Phase 2B & Phase 5: Near-duplicate & conflict comparison across tenant corpus
            (
                cross_signals,
                conflicts,
                chunk_flags,
            ) = await self._analyze_against_corpus(
                tenant=tenant,
                document=document,
                user=user,
                chunk_pairs=chunk_pairs,
                vectors=vectors,
                file_hash=file_hash,
                prior_hash=prev_hash,
                hash_changed=hash_changed,
            )
            signals.extend(cross_signals)
            detected_conflicts.extend(conflicts)
            for cid, reason_info in chunk_flags.items():
                flagged_chunks.setdefault(
                    cid, {"chunk_id": cid, "risk_score": 0, "reasons": []}
                )
                flagged_chunks[cid]["risk_score"] = min(
                    100,
                    flagged_chunks[cid]["risk_score"] + reason_info["risk_score"],
                )
                flagged_chunks[cid]["reasons"].extend(reason_info["reasons"])

            # Phase 3: Calibrated trust & risk score
            scored = compute_calibrated_risk(signals=signals, settings=self.settings)
            document.risk_score = int(scored["risk_score"])
            document.trust_score = int(scored["trust_score"])
            document.security_status = str(scored["verification_status"])

            assessment = DocumentSecurityAssessment(
                tenant_id=tenant.id,
                document_id=document.id,
                provenance_id=provenance.id,
                version_number=next_version,
                trust_score=document.trust_score,
                risk_score=document.risk_score,
                risk_level=str(scored["risk_level"]),
                verification_status=str(scored["verification_status"]),
                policy_action=str(scored["policy_action"]),
                explanation=str(scored["explanation"]),
                signals_summary={
                    "signal_count": len(signals),
                    "conflict_count": len(detected_conflicts),
                    "signal_types": sorted({s.signal_type for s in signals}),
                },
                chunk_risks=list(flagged_chunks.values()),
                analysis_status="COMPLETED",
                attempts=1,
            )
            self.db.add(assessment)
            await self.db.flush()

            for sig in signals:
                related_uuid: uuid.UUID | None = None
                if sig.related_document_id:
                    try:
                        related_uuid = uuid.UUID(str(sig.related_document_id))
                    except ValueError:
                        related_uuid = None
                self.db.add(
                    PoisoningSignal(
                        tenant_id=tenant.id,
                        document_id=document.id,
                        assessment_id=assessment.id,
                        chunk_id=sig.chunk_id,
                        signal_type=sig.signal_type,
                        severity=sig.severity,
                        score_contribution=sig.score_contribution,
                        title=sig.title,
                        description=sig.description,
                        related_document_id=related_uuid,
                        evidence=sig.evidence,
                        status="OPEN",
                    )
                )

            for conflict in detected_conflicts:
                self.db.add(conflict)

            await self.db.flush()

            # Audit distinct security events cleanly (no raw sensitive excerpts)
            if duplicate_doc is not None:
                await self.audit.log(
                    user=user,
                    tenant=tenant,
                    action="KBPDE_DUPLICATE_DETECTED",
                    resource_type="document",
                    resource_id=document.id,
                    resource_label=document.name,
                    metadata={"duplicate_of": str(duplicate_doc.id)},
                )
            if detected_conflicts:
                await self.audit.log(
                    user=user,
                    tenant=tenant,
                    action="KBPDE_CONFLICT_DETECTED",
                    resource_type="document",
                    resource_id=document.id,
                    resource_label=document.name,
                    metadata={"conflicts": str(len(detected_conflicts))},
                )
            if signals:
                await self.audit.log(
                    user=user,
                    tenant=tenant,
                    action="KBPDE_ANOMALY_DETECTED",
                    resource_type="document",
                    resource_id=document.id,
                    resource_label=document.name,
                    metadata={
                        "risk_score": str(document.risk_score),
                        "risk_level": str(scored["risk_level"]),
                        "signals": str(len(signals)),
                    },
                )

            if scored["policy_action"] == "QUARANTINE":
                await self.audit.log(
                    user=user,
                    tenant=tenant,
                    action="KBPDE_QUARANTINED",
                    resource_type="document",
                    resource_id=document.id,
                    resource_label=document.name,
                    status="failure",
                    metadata={
                        "risk_score": str(document.risk_score),
                        "trust_score": str(document.trust_score),
                    },
                )
                return False

            return True

        except Exception as exc:  # noqa: BLE001 - fail closed & preserve evidence
            logger.exception("KBPDE analysis failed for document %s", document.id)
            err = f"{type(exc).__name__}: {exc}"[:400]
            document.security_status = "ANALYSIS_FAILED"
            document.trust_score = 0
            document.risk_score = 100
            self.db.add(
                DocumentSecurityAssessment(
                    tenant_id=tenant.id,
                    document_id=document.id,
                    provenance_id=provenance.id,
                    version_number=next_version,
                    trust_score=0,
                    risk_score=100,
                    risk_level="CRITICAL",
                    verification_status="ANALYSIS_FAILED",
                    policy_action="QUARANTINE",
                    explanation=(
                        "Content poisoning analysis failed; "
                        "quarantined fail-closed pending rescan."
                    ),
                    signals_summary={"error": err},
                    chunk_risks=[],
                    analysis_status="FAILED",
                    analysis_error=err,
                    attempts=1,
                )
            )
            await self.audit.log(
                user=user,
                tenant=tenant,
                action="KBPDE_ANALYSIS_FAILED",
                resource_type="document",
                resource_id=document.id,
                resource_label=document.name,
                status="failure",
                metadata={"error": err[:160]},
            )
            await self.db.flush()
            return False

    async def _analyze_against_corpus(
        self,
        *,
        tenant: Tenant,
        document: Document,
        user: User,
        chunk_pairs: list[tuple[str, str]],
        vectors: list[list[float]] | None = None,
        file_hash: str,
        prior_hash: str | None,
        hash_changed: bool,
    ) -> tuple[list[SignalCandidate], list[KnowledgeConflict], dict[str, dict[str, Any]]]:
        signals: list[SignalCandidate] = []
        conflicts: list[KnowledgeConflict] = []
        chunk_flags: dict[str, dict[str, Any]] = {}

        # Candidate claims in current upload
        doc_claims: list[ExtractedClaim] = []
        for cid, ctext in chunk_pairs:
            doc_claims.extend(extract_claims_and_values(chunk_id=cid, text=ctext))

        # Fetch existing chunks & owning doc metadata inside the tenant (bounded for speed)
        existing_rows = (
            await self.db.execute(
                select(DocumentChunk, Document, User.department)
                .join(Document, DocumentChunk.document_id == Document.id)
                .outerjoin(User, Document.created_by == User.id)
                .where(
                    DocumentChunk.tenant_id == tenant.id,
                    DocumentChunk.document_id != document.id,
                    Document.security_status != "REJECTED",
                )
                .order_by(Document.created_at.desc())
                .limit(200)
            )
        ).all()

        existing_by_doc: dict[uuid.UUID, dict[str, Any]] = {}
        existing_claims_by_topic: dict[
            str, list[tuple[uuid.UUID, ExtractedClaim, dict[str, Any]]]
        ] = {}

        for ex_chunk, ex_doc, ex_dept in existing_rows:
            doc_entry = existing_by_doc.setdefault(
                ex_doc.id,
                {
                    "doc": ex_doc,
                    "texts": [],
                    "meta": {
                        "department": ex_dept or "General",
                        "created_at": ex_doc.created_at.isoformat() if ex_doc.created_at else "",
                        "version": ex_doc.version_number,
                        "name": ex_doc.name,
                    },
                },
            )
            doc_entry["texts"].append(ex_chunk.text)
            for ex_claim in extract_claims_and_values(
                chunk_id=ex_chunk.chunk_id, text=ex_chunk.text
            ):
                existing_claims_by_topic.setdefault(ex_claim.topic_key, []).append(
                    (ex_doc.id, ex_claim, doc_entry["meta"])
                )

        # Compare whole-document similarity for near-duplicates / slightly altered copies
        joined_candidate_text = "\n".join(text for _, text in chunk_pairs)
        sim_threshold = float(getattr(self.settings, "kbpde_near_duplicate_similarity", 0.85))
        near_dup_threshold = min(0.75, sim_threshold)

        cur_meta = {
            "department": user.department or "General",
            "created_at": document.created_at.isoformat() if document.created_at else "",
            "version": document.version_number,
            "name": document.name,
        }

        near_dup_docs: set[uuid.UUID] = set()
        for ex_doc_id, entry in existing_by_doc.items():
            ex_doc = entry["doc"]
            if ex_doc.content_sha256 == file_hash:
                continue  # already handled as EXACT_DUPLICATE
            other_text = "\n".join(entry["texts"])
            lex_sim = jaccard_similarity(joined_candidate_text, other_text)
            cos_sim = trigram_cosine_similarity(joined_candidate_text, other_text)
            # Require meaningful word overlap alongside trigram cosine so distinct
            # prose documents sharing common English trigrams never trigger false
            # near-duplicate flags (altered copies comfortably clear lex_sim >= 0.45).
            if lex_sim >= near_dup_threshold or (
                cos_sim >= near_dup_threshold and lex_sim >= 0.45
            ):
                sim = max(lex_sim, cos_sim)
                near_dup_docs.add(ex_doc_id)
                is_embedding_match = lex_sim < near_dup_threshold
                signals.append(
                    SignalCandidate(
                        signal_type="EMBEDDING_NEAR_DUPLICATE"
                        if is_embedding_match
                        else "NEAR_DUPLICATE",
                        severity="HIGH" if sim >= 0.85 else "MEDIUM",
                        score_contribution=35 if sim >= 0.85 else 25,
                        title="Near-duplicate or slightly altered copy detected",
                        description=(
                            f"Content shares {int(sim * 100)}% lexical/vector similarity "
                            f"with '{ex_doc.name}' despite a different SHA-256 hash."
                        ),
                        related_document_id=str(ex_doc.id),
                        evidence={
                            "similarity": round(sim, 3),
                            "lexical_similarity": round(lex_sim, 3),
                            "cosine_similarity": round(cos_sim, 3),
                            "has_dense_vectors": bool(vectors),
                            "other_document_id": str(ex_doc.id),
                        },
                    )
                )

        # Conflict & critical numeric shift check
        seen_conflict_pairs: set[tuple[str, uuid.UUID]] = set()
        for claim in doc_claims:
            matches = existing_claims_by_topic.get(claim.topic_key, [])
            if not matches:
                # Fallback fuzzy topic key check across same-unit topics
                unit_prefix = claim.topic_key.split(":", 1)[0] + ":"
                cand_terms = set(claim.topic_key.split(":", 1)[1].split("_"))
                for tkey, items in existing_claims_by_topic.items():
                    if not tkey.startswith(unit_prefix):
                        continue
                    other_terms = set(tkey.split(":", 1)[1].split("_"))
                    overlap = cand_terms & other_terms
                    union_size = len(cand_terms | other_terms) or 1
                    if len(overlap) >= 3 and (len(overlap) / union_size) >= 0.6:
                        matches = items
                        break

            for ex_doc_id, ex_claim, ex_meta in matches:
                if abs(claim.numeric_magnitude - ex_claim.numeric_magnitude) < 1e-6:
                    continue  # consistent numeric assertion
                pair_key = (claim.topic_key, ex_doc_id)
                if pair_key in seen_conflict_pairs:
                    continue
                seen_conflict_pairs.add(pair_key)

                is_legit, scope_reason = evaluate_conflict_scope(
                    claim_a=ex_claim,
                    doc_a_meta=ex_meta,
                    claim_b=claim,
                    doc_b_meta=cur_meta,
                )
                is_modified_copy = ex_doc_id in near_dup_docs
                severity = "LOW" if is_legit else ("CRITICAL" if is_modified_copy else "HIGH")

                conflict = KnowledgeConflict(
                    tenant_id=tenant.id,
                    topic_key=claim.topic_key,
                    claim_topic=claim.claim_topic,
                    doc_a_id=ex_doc_id,
                    doc_b_id=document.id,
                    chunk_a_id=ex_claim.chunk_id,
                    chunk_b_id=claim.chunk_id,
                    statement_a=ex_claim.sentence,
                    statement_b=claim.sentence,
                    value_a=ex_claim.normalized_value,
                    value_b=claim.normalized_value,
                    context_metadata={
                        "doc_a_meta": ex_meta,
                        "doc_b_meta": cur_meta,
                        "scope_analysis": scope_reason,
                        "near_duplicate_copy": is_modified_copy,
                    },
                    is_legitimate_scoped_difference=is_legit,
                    severity=severity,
                    review_status="DISMISSED_HISTORICAL" if is_legit else "OPEN",
                )
                conflicts.append(conflict)

                if not is_legit:
                    contrib = 50 if is_modified_copy else 45
                    sig_type = (
                        "CRITICAL_VALUE_SHIFT" if is_modified_copy else "CONTRADICTORY_CLAIM"
                    )
                    title = (
                        "Slightly modified copy alters critical policy figure"
                        if is_modified_copy
                        else "Contradictory policy/numeric claim across documents"
                    )
                    signals.append(
                        SignalCandidate(
                            signal_type=sig_type,
                            severity=severity,
                            score_contribution=contrib,
                            title=title,
                            description=(
                                f"Claim '{claim.normalized_value}' conflicts with existing "
                                f"'{ex_claim.normalized_value}' in "
                                f"'{ex_meta.get('name', 'document')}'."
                            ),
                            chunk_id=claim.chunk_id,
                            related_document_id=str(ex_doc_id),
                            evidence={
                                "topic": claim.claim_topic,
                                "existing_value": ex_claim.normalized_value,
                                "new_value": claim.normalized_value,
                            },
                        )
                    )
                    chunk_flags.setdefault(
                        claim.chunk_id,
                        {"chunk_id": claim.chunk_id, "risk_score": 0, "reasons": []},
                    )
                    chunk_flags[claim.chunk_id]["risk_score"] += contrib
                    chunk_flags[claim.chunk_id]["reasons"].append(title)

        # Unexpected version drift altering numeric values on re-ingest
        if hash_changed and prior_hash and doc_claims and not signals:
            signals.append(
                SignalCandidate(
                    signal_type="VERSION_DRIFT",
                    severity="LOW",
                    score_contribution=10,
                    title="Policy numeric content changed on re-upload",
                    description="Updated version contains altered quantitative statements.",
                )
            )

        return signals, conflicts, chunk_flags

    # ------------------------------------------------------------------ dashboard & actions
    async def get_overview(self, *, tenant: Tenant) -> KbSecurityOverviewOut:
        assessments = list(
            (
                await self.db.execute(
                    select(DocumentSecurityAssessment)
                    .where(DocumentSecurityAssessment.tenant_id == tenant.id)
                    .order_by(DocumentSecurityAssessment.created_at.desc())
                )
            )
            .scalars()
            .all()
        )
        # Keep latest assessment per document
        latest_by_doc: dict[uuid.UUID, DocumentSecurityAssessment] = {}
        for item in assessments:
            latest_by_doc.setdefault(item.document_id, item)

        doc_ids = list(latest_by_doc.keys())
        docs_by_id: dict[uuid.UUID, Document] = {}
        if doc_ids:
            docs = (
                await self.db.execute(
                    select(Document).where(
                        Document.tenant_id == tenant.id,
                        Document.id.in_(doc_ids),
                    )
                )
            ).scalars().all()
            docs_by_id = {d.id: d for d in docs}

        user_ids: set[uuid.UUID] = set()
        for doc in docs_by_id.values():
            if doc.created_by:
                user_ids.add(doc.created_by)
        for ass in latest_by_doc.values():
            if ass.reviewed_by:
                user_ids.add(ass.reviewed_by)
        users_by_id: dict[uuid.UUID, User] = {}
        if user_ids:
            users = (
                await self.db.execute(select(User).where(User.id.in_(list(user_ids))))
            ).scalars().all()
            users_by_id = {u.id: u for u in users}

        prov_rows = list(
            (
                await self.db.execute(
                    select(DocumentProvenance)
                    .where(DocumentProvenance.tenant_id == tenant.id)
                    .order_by(DocumentProvenance.version_number.desc())
                )
            )
            .scalars()
            .all()
        )
        latest_prov_by_doc: dict[uuid.UUID, DocumentProvenance] = {}
        for p in prov_rows:
            latest_prov_by_doc.setdefault(p.document_id, p)

        all_conflicts = list(
            (
                await self.db.execute(
                    select(KnowledgeConflict)
                    .where(KnowledgeConflict.tenant_id == tenant.id)
                    .order_by(KnowledgeConflict.created_at.desc())
                )
            )
            .scalars()
            .all()
        )
        conflict_count_by_doc: dict[uuid.UUID, int] = {}
        for cf in all_conflicts:
            if cf.review_status == "OPEN":
                if cf.doc_a_id:
                    conflict_count_by_doc[cf.doc_a_id] = (
                        conflict_count_by_doc.get(cf.doc_a_id, 0) + 1
                    )
                if cf.doc_b_id:
                    conflict_count_by_doc[cf.doc_b_id] = (
                        conflict_count_by_doc.get(cf.doc_b_id, 0) + 1
                    )

        recent_signals = list(
            (
                await self.db.execute(
                    select(PoisoningSignal)
                    .where(PoisoningSignal.tenant_id == tenant.id)
                    .order_by(PoisoningSignal.created_at.desc())
                    .limit(25)
                )
            )
            .scalars()
            .all()
        )

        # Ensure all conflict/signal doc names are loaded
        extra_doc_ids = {
            did
            for cf in all_conflicts
            for did in (cf.doc_a_id, cf.doc_b_id)
            if did and did not in docs_by_id
        } | {
            s.related_document_id
            for s in recent_signals
            if s.related_document_id and s.related_document_id not in docs_by_id
        }
        if extra_doc_ids:
            extra_docs = (
                await self.db.execute(
                    select(Document).where(
                        Document.tenant_id == tenant.id,
                        Document.id.in_(list(extra_doc_ids)),
                    )
                )
            ).scalars().all()
            for ed in extra_docs:
                docs_by_id[ed.id] = ed

        summaries: list[SecurityAssessmentSummaryOut] = []
        verified = suspicious = quarantined = duplicates = pending_reviews = high_risk_chunks = 0

        for doc_id, ass in sorted(
            latest_by_doc.items(), key=lambda pair: (-pair[1].risk_score, pair[1].created_at)
        ):
            doc = docs_by_id.get(doc_id)
            if doc is None:
                continue
            prov = latest_prov_by_doc.get(doc_id)
            summary = self._serialize_assessment(
                ass=ass,
                doc=doc,
                prov=prov,
                users_by_id=users_by_id,
                conflict_count=conflict_count_by_doc.get(doc_id, 0),
            )
            summaries.append(summary)

            status = summary.verification_status
            if status in {"VERIFIED", "APPROVED", "FALSE_POSITIVE"}:
                verified += 1
            if status in {"MONITORED", "RESTRICTED", "QUARANTINED", "ANALYSIS_FAILED"}:
                suspicious += 1
            if status in {"QUARANTINED", "REJECTED", "ANALYSIS_FAILED"}:
                quarantined += 1
            if (
                status in {"RESTRICTED", "QUARANTINED", "ANALYSIS_FAILED"}
                and ass.reviewed_at is None
            ):
                pending_reviews += 1
            if prov and prov.integrity_status == "EXACT_DUPLICATE":
                duplicates += 1
            high_risk_chunks += len(ass.chunk_risks or [])

        return KbSecurityOverviewOut(
            total_documents_analyzed=len(summaries),
            verified_documents=verified,
            suspicious_documents=suspicious,
            quarantined_documents=quarantined,
            duplicate_documents=duplicates,
            conflicting_claims=sum(1 for c in all_conflicts if c.review_status == "OPEN"),
            high_risk_chunks=high_risk_chunks,
            pending_reviews=pending_reviews,
            assessments=summaries,
            recent_alerts=[
                self._serialize_signal(s, docs_by_id) for s in recent_signals
            ],
            open_conflicts=[
                self._serialize_conflict(c, docs_by_id)
                for c in all_conflicts
                if c.review_status in {"OPEN", "RESOLVED", "DISMISSED_HISTORICAL", "SUPERSEDED"}
            ][:50],
        )

    async def get_document_detail(
        self, *, tenant: Tenant, document_id: uuid.UUID
    ) -> DocumentSecurityDetailOut:
        doc = (
            await self.db.execute(
                select(Document).where(
                    Document.tenant_id == tenant.id, Document.id == document_id
                )
            )
        ).scalar_one_or_none()
        if doc is None:
            raise NotFoundError("DOCUMENT_NOT_FOUND")

        ass = (
            await self.db.execute(
                select(DocumentSecurityAssessment)
                .where(
                    DocumentSecurityAssessment.tenant_id == tenant.id,
                    DocumentSecurityAssessment.document_id == doc.id,
                )
                .order_by(DocumentSecurityAssessment.created_at.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
        if ass is None:
            raise NotFoundError("SECURITY_ASSESSMENT_NOT_FOUND")

        provs = list(
            (
                await self.db.execute(
                    select(DocumentProvenance)
                    .where(
                        DocumentProvenance.tenant_id == tenant.id,
                        DocumentProvenance.document_id == doc.id,
                    )
                    .order_by(DocumentProvenance.version_number.desc())
                )
            )
            .scalars()
            .all()
        )
        signals = list(
            (
                await self.db.execute(
                    select(PoisoningSignal)
                    .where(
                        PoisoningSignal.tenant_id == tenant.id,
                        PoisoningSignal.document_id == doc.id,
                        PoisoningSignal.assessment_id == ass.id,
                    )
                    .order_by(PoisoningSignal.score_contribution.desc())
                )
            )
            .scalars()
            .all()
        )
        conflicts = list(
            (
                await self.db.execute(
                    select(KnowledgeConflict)
                    .where(
                        KnowledgeConflict.tenant_id == tenant.id,
                        (KnowledgeConflict.doc_a_id == doc.id)
                        | (KnowledgeConflict.doc_b_id == doc.id),
                    )
                    .order_by(KnowledgeConflict.created_at.desc())
                )
            )
            .scalars()
            .all()
        )

        ref_doc_ids = {
            d
            for d in (
                [s.related_document_id for s in signals]
                + [c.doc_a_id for c in conflicts]
                + [c.doc_b_id for c in conflicts]
            )
            if d is not None
        }
        docs_by_id: dict[uuid.UUID, Document] = {doc.id: doc}
        if ref_doc_ids:
            refs = (
                await self.db.execute(
                    select(Document).where(
                        Document.tenant_id == tenant.id, Document.id.in_(list(ref_doc_ids))
                    )
                )
            ).scalars().all()
            for r in refs:
                docs_by_id[r.id] = r

        user_ids = {
            uid
            for uid in ([doc.created_by, ass.reviewed_by] + [p.uploader_id for p in provs])
            if uid is not None
        }
        users_by_id: dict[uuid.UUID, User] = {}
        if user_ids:
            users = (
                await self.db.execute(select(User).where(User.id.in_(list(user_ids))))
            ).scalars().all()
            users_by_id = {u.id: u for u in users}

        return DocumentSecurityDetailOut(
            assessment=self._serialize_assessment(
                ass=ass,
                doc=doc,
                prov=provs[0] if provs else None,
                users_by_id=users_by_id,
                conflict_count=sum(1 for c in conflicts if c.review_status == "OPEN"),
            ),
            provenance_history=[
                DocumentProvenanceOut(
                    id=str(p.id),
                    document_id=str(p.document_id),
                    file_hash=p.file_hash,
                    version_number=p.version_number,
                    uploader_id=str(p.uploader_id) if p.uploader_id else None,
                    uploader_name=(
                        users_by_id[p.uploader_id].name
                        if p.uploader_id and p.uploader_id in users_by_id
                        else None
                    ),
                    upload_timestamp=p.upload_timestamp,
                    file_name=p.file_name,
                    file_size=p.file_size,
                    source_metadata=p.source_metadata or {},
                    integrity_status=p.integrity_status,  # type: ignore[arg-type]
                    duplicate_of_document_id=(
                        str(p.duplicate_of_document_id)
                        if p.duplicate_of_document_id
                        else None
                    ),
                    hash_changed_from_previous=p.hash_changed_from_previous,
                )
                for p in provs
            ],
            signals=[self._serialize_signal(s, docs_by_id) for s in signals],
            conflicts=[self._serialize_conflict(c, docs_by_id) for c in conflicts],
            chunk_risks=list(ass.chunk_risks or []),
        )

    async def review_document(
        self,
        *,
        tenant: Tenant,
        actor: User,
        document_id: uuid.UUID,
        payload: AdminDocumentReviewIn,
        ip_address: str | None = None,
        user_agent: str | None = None,
    ) -> SecurityAssessmentSummaryOut:
        doc = (
            await self.db.execute(
                select(Document).where(
                    Document.tenant_id == tenant.id, Document.id == document_id
                )
            )
        ).scalar_one_or_none()
        if doc is None:
            raise NotFoundError("DOCUMENT_NOT_FOUND")

        ass = (
            await self.db.execute(
                select(DocumentSecurityAssessment)
                .where(
                    DocumentSecurityAssessment.tenant_id == tenant.id,
                    DocumentSecurityAssessment.document_id == doc.id,
                )
                .order_by(DocumentSecurityAssessment.created_at.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
        if ass is None:
            raise NotFoundError("SECURITY_ASSESSMENT_NOT_FOUND")

        now = utcnow()
        action = payload.action
        note = (payload.note or "").strip() or None

        if action == "quarantine":
            new_status = "QUARANTINED"
            ass.policy_action = "QUARANTINE"
        elif action == "reject":
            new_status = "REJECTED"
            ass.policy_action = "QUARANTINE"
        elif action == "false_positive":
            new_status = "FALSE_POSITIVE"
            ass.policy_action = "NORMAL"
            ass.risk_score = 0
            ass.trust_score = 100
        else:  # approve
            new_status = "APPROVED"
            ass.policy_action = "NORMAL"

        ass.verification_status = new_status
        ass.reviewed_by = actor.id
        ass.reviewed_at = now
        ass.review_note = note
        doc.security_status = new_status
        if action in {"approve", "false_positive"}:
            doc.risk_score = ass.risk_score
            doc.trust_score = ass.trust_score
            await self.db.execute(
                update(PoisoningSignal)
                .where(
                    PoisoningSignal.tenant_id == tenant.id,
                    PoisoningSignal.document_id == doc.id,
                )
                .values(
                    status="FALSE_POSITIVE" if action == "false_positive" else "RESOLVED"
                )
            )

        # Enforce index quarantine vs restoration from preserved bytes!
        if action in {"quarantine", "reject"}:
            if self.vector_store is not None:
                await self.vector_store.delete_document(
                    tenant_id=str(tenant.id), document_id=str(doc.id)
                )
            if self.lexical_index is not None:
                await self.lexical_index.delete_document(
                    tenant_id=str(tenant.id), document_id=str(doc.id)
                )
        elif action in {"approve", "false_positive"}:
            await self._ensure_indexed_from_storage(tenant=tenant, doc=doc)

        await self.audit.log(
            user=actor,
            tenant=tenant,
            action=(
                "KBPDE_QUARANTINED"
                if action in {"quarantine", "reject"}
                else "KBPDE_ADMIN_DECISION"
            ),
            resource_type="document",
            resource_id=doc.id,
            resource_label=doc.name,
            ip_address=ip_address,
            user_agent=user_agent,
            metadata={"decision": action, "status": new_status, "note": note or ""},
        )
        await self.db.commit()
        if self.cache is not None:
            await self.cache.invalidate_document(
                tenant_id=str(tenant.id),
                document_id=str(doc.id),
            )
            await self.cache.invalidate_tenant(tenant_id=str(tenant.id))
        detail = await self.get_document_detail(tenant=tenant, document_id=doc.id)
        return detail.assessment

    async def rescan_document(
        self,
        *,
        tenant: Tenant,
        actor: User,
        document_id: uuid.UUID,
        ip_address: str | None = None,
        user_agent: str | None = None,
    ) -> SecurityAssessmentSummaryOut:
        doc = (
            await self.db.execute(
                select(Document).where(
                    Document.tenant_id == tenant.id, Document.id == document_id
                )
            )
        ).scalar_one_or_none()
        if doc is None:
            raise NotFoundError("DOCUMENT_NOT_FOUND")
        if self.storage is None or not doc.storage_path:
            raise AppError(
                "DOCUMENT_CONTENT_UNAVAILABLE",
                "Stored document bytes are required to rescan this document.",
                status_code=404,
            )

        content = await self.storage.read(doc.storage_path)
        from app.services.ingestion.pipeline import IngestionPipeline

        pipeline = IngestionPipeline.build(
            self.settings, self.vector_store, self.lexical_index
        )
        segments = await pipeline.processor.process(
            document_id=str(doc.id), file_name=doc.file_name, content=content
        )
        chunks = pipeline.chunker.chunk(segments)
        payloads = [
            pipeline._payload(
                chunk=c,
                tenant_id=str(tenant.id),
                document_id=str(doc.id),
                collection_id=str(doc.collection_id) if doc.collection_id else None,
                file_name=doc.file_name,
                document_meta={"name": doc.name, "classification": doc.classification},
            )
            for c in chunks
        ]
        should_index = await self.analyze_during_ingestion(
            document=doc,
            tenant=tenant,
            user=actor,
            file_name=doc.file_name,
            content=content,
            chunks=chunks,
            payloads=payloads,
            ip_address=ip_address,
            user_agent=user_agent,
        )
        if should_index:
            vectors = await pipeline.embedder.embed_documents([c.text for c in chunks])
            await pipeline.lexical_index.replace_document(
                tenant_id=str(tenant.id), document_id=str(doc.id), payloads=payloads
            )
            await pipeline.vector_store.delete_document(
                tenant_id=str(tenant.id), document_id=str(doc.id)
            )
            await pipeline.vector_store.upsert_chunks(
                vectors=vectors, payloads=payloads, vector_size=pipeline.embedder.dimension
            )
            doc.status = "ready"
            doc.chunk_count = len(chunks)
            doc.page_count = max((c.page for c in chunks), default=1)
        else:
            await pipeline.lexical_index.delete_document(
                tenant_id=str(tenant.id), document_id=str(doc.id)
            )
            await pipeline.vector_store.delete_document(
                tenant_id=str(tenant.id), document_id=str(doc.id)
            )

        await self.audit.log(
            user=actor,
            tenant=tenant,
            action="KBPDE_RESCAN",
            resource_type="document",
            resource_id=doc.id,
            resource_label=doc.name,
            ip_address=ip_address,
            user_agent=user_agent,
            metadata={"security_status": doc.security_status, "risk_score": str(doc.risk_score)},
        )
        await self.db.commit()
        if self.cache is not None:
            await self.cache.invalidate_document(
                tenant_id=str(tenant.id),
                document_id=str(doc.id),
            )
            await self.cache.invalidate_tenant(tenant_id=str(tenant.id))
        detail = await self.get_document_detail(tenant=tenant, document_id=doc.id)
        return detail.assessment

    async def resolve_conflict(
        self,
        *,
        tenant: Tenant,
        actor: User,
        conflict_id: uuid.UUID,
        payload: ConflictResolveIn,
        ip_address: str | None = None,
        user_agent: str | None = None,
    ) -> KnowledgeConflictOut:
        conflict = (
            await self.db.execute(
                select(KnowledgeConflict).where(
                    KnowledgeConflict.tenant_id == tenant.id,
                    KnowledgeConflict.id == conflict_id,
                )
            )
        ).scalar_one_or_none()
        if conflict is None:
            raise NotFoundError("CONFLICT_NOT_FOUND")

        conflict.review_status = payload.review_status
        conflict.resolution_note = (payload.resolution_note or "").strip() or None
        conflict.resolved_by = actor.id
        conflict.resolved_at = utcnow()
        if payload.review_status == "DISMISSED_HISTORICAL":
            conflict.is_legitimate_scoped_difference = True

        await self.audit.log(
            user=actor,
            tenant=tenant,
            action="KBPDE_ADMIN_DECISION",
            resource_type="document",
            resource_id=conflict.doc_b_id or conflict.doc_a_id,
            resource_label=conflict.claim_topic,
            ip_address=ip_address,
            user_agent=user_agent,
            metadata={
                "conflict_id": str(conflict.id),
                "review_status": payload.review_status,
            },
        )
        await self.db.commit()
        if self.cache is not None:
            for doc_id in (conflict.doc_a_id, conflict.doc_b_id):
                if doc_id is not None:
                    await self.cache.invalidate_document(
                        tenant_id=str(tenant.id),
                        document_id=str(doc_id),
                    )
            await self.cache.invalidate_tenant(tenant_id=str(tenant.id))

        docs_by_id: dict[uuid.UUID, Document] = {}
        ref_ids = [d for d in (conflict.doc_a_id, conflict.doc_b_id) if d is not None]
        if ref_ids:
            docs = (
                await self.db.execute(
                    select(Document).where(
                        Document.tenant_id == tenant.id, Document.id.in_(ref_ids)
                    )
                )
            ).scalars().all()
            docs_by_id = {d.id: d for d in docs}
        return self._serialize_conflict(conflict, docs_by_id)

    async def list_conflicts(self, *, tenant: Tenant) -> list[KnowledgeConflictOut]:
        conflicts = list(
            (
                await self.db.execute(
                    select(KnowledgeConflict)
                    .where(KnowledgeConflict.tenant_id == tenant.id)
                    .order_by(KnowledgeConflict.created_at.desc())
                )
            )
            .scalars()
            .all()
        )
        doc_ids = {
            d
            for c in conflicts
            for d in (c.doc_a_id, c.doc_b_id)
            if d is not None
        }
        docs_by_id: dict[uuid.UUID, Document] = {}
        if doc_ids:
            docs = (
                await self.db.execute(
                    select(Document).where(
                        Document.tenant_id == tenant.id, Document.id.in_(list(doc_ids))
                    )
                )
            ).scalars().all()
            docs_by_id = {d.id: d for d in docs}
        return [self._serialize_conflict(c, docs_by_id) for c in conflicts]

    async def _ensure_indexed_from_storage(
        self, *, tenant: Tenant, doc: Document
    ) -> None:
        if (
            self.storage is None
            or self.vector_store is None
            or self.lexical_index is None
            or not doc.storage_path
        ):
            return
        existing_chunks = int(
            (
                await self.db.execute(
                    select(func.count())
                    .select_from(DocumentChunk)
                    .where(
                        DocumentChunk.tenant_id == tenant.id,
                        DocumentChunk.document_id == doc.id,
                    )
                )
            ).scalar_one()
        )
        if existing_chunks > 0:
            return
        content = await self.storage.read(doc.storage_path)
        from app.services.ingestion.pipeline import IngestionPipeline

        pipeline = IngestionPipeline.build(
            self.settings, self.vector_store, self.lexical_index
        )
        res = await pipeline.ingest(
            tenant_id=str(tenant.id),
            document_id=str(doc.id),
            collection_id=str(doc.collection_id) if doc.collection_id else None,
            file_name=doc.file_name,
            content=content,
            document_meta={"name": doc.name, "classification": doc.classification},
        )
        doc.status = "ready"
        doc.chunk_count = res.chunk_count
        doc.page_count = res.page_count

    @staticmethod
    def _serialize_assessment(
        *,
        ass: DocumentSecurityAssessment,
        doc: Document,
        prov: DocumentProvenance | None,
        users_by_id: dict[uuid.UUID, User],
        conflict_count: int,
    ) -> SecurityAssessmentSummaryOut:
        uploader = users_by_id.get(doc.created_by) if doc.created_by else None
        reviewer = users_by_id.get(ass.reviewed_by) if ass.reviewed_by else None
        return SecurityAssessmentSummaryOut(
            id=str(ass.id),
            document_id=str(doc.id),
            document_name=doc.name,
            uploader_name=uploader.name if uploader else "",
            uploaded_at=doc.created_at,
            version_number=ass.version_number,
            file_hash=prov.file_hash if prov else doc.content_sha256,
            integrity_status=prov.integrity_status if prov else "VERIFIED",
            trust_score=ass.trust_score,
            risk_score=ass.risk_score,
            risk_level=ass.risk_level,  # type: ignore[arg-type]
            verification_status=ass.verification_status,  # type: ignore[arg-type]
            policy_action=ass.policy_action,
            explanation=ass.explanation,
            signal_count=int((ass.signals_summary or {}).get("signal_count", 0)),
            flagged_chunk_count=len(ass.chunk_risks or []),
            conflict_count=conflict_count,
            analysis_status=ass.analysis_status,
            analysis_error=ass.analysis_error,
            reviewed_by_name=reviewer.name if reviewer else None,
            reviewed_at=ass.reviewed_at,
            review_note=ass.review_note,
        )

    @staticmethod
    def _serialize_signal(
        sig: PoisoningSignal, docs_by_id: dict[uuid.UUID, Document]
    ) -> PoisoningSignalOut:
        rel = docs_by_id.get(sig.related_document_id) if sig.related_document_id else None
        return PoisoningSignalOut(
            id=str(sig.id),
            document_id=str(sig.document_id),
            assessment_id=str(sig.assessment_id),
            chunk_id=sig.chunk_id,
            signal_type=sig.signal_type,
            severity=sig.severity,  # type: ignore[arg-type]
            score_contribution=sig.score_contribution,
            title=sig.title,
            description=sig.description,
            related_document_id=str(sig.related_document_id) if sig.related_document_id else None,
            related_document_name=rel.name if rel else None,
            evidence=sig.evidence or {},
            status=sig.status,
            created_at=sig.created_at,
        )

    @staticmethod
    def _serialize_conflict(
        cf: KnowledgeConflict, docs_by_id: dict[uuid.UUID, Document]
    ) -> KnowledgeConflictOut:
        doc_a = docs_by_id.get(cf.doc_a_id) if cf.doc_a_id else None
        doc_b = docs_by_id.get(cf.doc_b_id) if cf.doc_b_id else None
        return KnowledgeConflictOut(
            id=str(cf.id),
            topic_key=cf.topic_key,
            claim_topic=cf.claim_topic,
            doc_a_id=str(cf.doc_a_id) if cf.doc_a_id else None,
            doc_a_name=doc_a.name if doc_a else None,
            doc_b_id=str(cf.doc_b_id) if cf.doc_b_id else None,
            doc_b_name=doc_b.name if doc_b else None,
            chunk_a_id=cf.chunk_a_id,
            chunk_b_id=cf.chunk_b_id,
            statement_a=cf.statement_a,
            statement_b=cf.statement_b,
            value_a=cf.value_a,
            value_b=cf.value_b,
            context_metadata=cf.context_metadata or {},
            is_legitimate_scoped_difference=cf.is_legitimate_scoped_difference,
            severity=cf.severity,  # type: ignore[arg-type]
            review_status=cf.review_status,  # type: ignore[arg-type]
            resolution_note=cf.resolution_note,
            resolved_by=str(cf.resolved_by) if cf.resolved_by else None,
            resolved_at=cf.resolved_at,
            created_at=cf.created_at,
        )
