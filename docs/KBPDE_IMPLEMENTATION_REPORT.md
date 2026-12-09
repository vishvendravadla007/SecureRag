# Knowledge Base Poisoning Detection and Defense Engine (KBPDE) Implementation Report

## 1. Architecture Summary

KBPDE is integrated directly into SecureRAG's FastAPI ingestion, hybrid retrieval, RELE authorization, audit logging, PostgreSQL/Alembic schema, and Next.js 15 administration workspace.

### Core Design Invariants
1. **PostgreSQL Authoritative Truth:** `documents.security_status`, `document_provenance`, `kb_security_assessments`, `kb_poisoning_signals`, and `kb_conflicts` live inside the tenant-isolated primary database. Vector/lexical stores never override quarantine or RELE revocation decisions.
2. **Evidence Preservation:** Quarantined or rejected uploads retain their raw bytes in `LocalStorage` / `S3Storage` (Backblaze B2 compatible) and their SHA-256 provenance/signal records for forensic investigation — suspicious documents are never auto-deleted.
3. **Zero Regression on Authorization & Tenancy:** KBPDE runs strictly inside verified tenant scope; low risk (`risk_score = 0`) never overrides RELE user revocations or RBAC (`ADMIN+` required for review/quarantine/conflict resolution).
4. **Zero Mandatory Paid External Dependencies:** Uses SHA-256 hashing, token Jaccard similarity, statistical chunk repetition analysis, regex/rule signatures for prompt injection & authority spoofing, and scope-aware quantitative claim comparison.

---

## 2. Database Schema & Migration (`0005_kbpde_poisoning_defense.py`)

- **Extended `documents`** (`backend/app/models/document.py`): `content_sha256`, `version_number`, `trust_score`, `risk_score`, `security_status` + composite indexes `ix_documents_tenant_sha256` and `ix_documents_tenant_sec_status`.
- **`document_provenance`** (`backend/app/models/kbpde.py`): `file_hash`, `version_number`, `uploader_id`, `upload_timestamp`, `file_name`, `file_size`, `source_metadata`, `integrity_status` (`VERIFIED | EXACT_DUPLICATE | MODIFIED_VERSION | METADATA_ANOMALY | HASH_MISMATCH`), `duplicate_of_document_id`, `hash_changed_from_previous`.
- **`kb_security_assessments`**: `trust_score` (0–100), `risk_score` (0–100), `risk_level` (`LOW | MEDIUM | HIGH | CRITICAL`), `verification_status`, `policy_action`, `explanation`, `signals_summary`, `chunk_risks`, `analysis_status`, `analysis_error`, `reviewed_by`, `reviewed_at`, `review_note`.
- **`kb_poisoning_signals`**: Per-signal findings (`EXACT_DUPLICATE`, `NEAR_DUPLICATE`, `VERSION_DRIFT`, `CONTRADICTORY_CLAIM`, `CRITICAL_VALUE_SHIFT`, `SUSPICIOUS_REPETITION`, `AUTHORITY_SPOOFING`, `PROMPT_INJECTION_PATTERN`, `SOURCE_VELOCITY_ANOMALY`, `METADATA_MISMATCH`).
- **`kb_conflicts`**: Cross-document claim conflict records with `topic_key`, `claim_topic`, doc/chunk IDs, conflicting statements/values, `context_metadata`, `is_legitimate_scoped_difference`, `severity`, `review_status` (`OPEN | RESOLVED | DISMISSED_HISTORICAL | SUPERSEDED`).

---

## 3. Poisoning-Aware Ingestion, Retrieval Firewall & Conflict Handling

1. **Ingestion (`DocumentService._run_ingestion` -> `IngestionPipeline.ingest(..., pre_index_hook=...)`):**
   - Computes raw SHA-256, checks duplicate/version history, extracts claims & chunk signals, scores heuristic risk against configurable thresholds (`KBPDE_MEDIUM_RISK_THRESHOLD=20`, `KBPDE_HIGH_RISK_THRESHOLD=50`, `KBPDE_CRITICAL_RISK_THRESHOLD=80` in `Settings`).
   - If `policy_action == "QUARANTINE"` (or analyzer errors fail-closed -> `ANALYSIS_FAILED`), vector/lexical indexing is skipped/removed while stored bytes and KBPDE forensic records remain intact.
2. **Retrieval Firewall (`TenantScopedRetriever`, `DocumentRepository`, `ReleLineageService`, `SearchService`):**
   - `DocumentRepository.not_blocked_by_kbpde_clause()` excludes `QUARANTINED`, `REJECTED`, and `ANALYSIS_FAILED` documents unconditionally from vector, lexical, hybrid retrieval, and LLM context assembly across all roles.
   - `RESTRICTED` documents are de-prioritized below `VERIFIED` documents during reranking.
   - Open claim conflicts (`OPEN` in `kb_conflicts`) set `has_conflicting_evidence=True` on chat answers and message lineage responses.

---

## 4. Administrator Security Dashboard & APIs

- **Backend Routes (`/api/v1/security/kb/*` — `ADMIN+` via `require_permission("view_audit_logs")`):**
  - `GET /overview`, `GET /documents/{document_id}`, `POST /documents/{document_id}/review`, `POST /documents/{document_id}/rescan`, `GET /conflicts`, `POST /conflicts/{conflict_id}/resolve`.
- **Frontend UI (`/app/kb-security`):** KPI metrics cards, filterable assessments ledger, conflicting claims comparison & resolution tab, recent alerts list, slide-over document investigation drawer (`Approve`, `Quarantine`, `Reject`, `Mark False Positive`, `Rescan`, version provenance diff), Document Detail integrity badge, and Chat disputed-evidence warning banner.

---

## 5. Known Limitations & Operational Notes

- Cross-document corpus comparison currently inspects up to the latest 200 tenant `document_chunks` per upload/rescan to bound synchronous ingestion latency.
- Optional ML classifier extension is left cleanly behind the modular `kbpde_analyzer.py` boundary; current detection combines SHA-256, Jaccard/lexical overlap, claim extraction, statistical repetition, upload velocity, and rule patterns with zero external API dependencies.
- When deploying to production PostgreSQL (Neon), run `alembic upgrade head` in `backend` so migrations `0004` (RELE) and `0005` (KBPDE) are applied before starting updated backend workers.
