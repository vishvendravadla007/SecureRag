# SecureRAG — Multi-Layer Security Upgrade Report (KBPDE, CLEVE, DDVE, CTILD)

## Architecture Overview

SecureRAG now enforces defense-in-depth across four tightly integrated engines unified around PostgreSQL as authoritative truth:

1. **KBPDE (Knowledge Base Poisoning Detection & Defense Engine)**
   - Pre-index ingestion hook (`DocumentService._run_ingestion` -> `KbpdeService.analyze_during_ingestion`) computes SHA-256 checksums, tracks `DocumentProvenance` version history, detects exact duplicates, near-duplicates (lexical Jaccard + deterministic 128-dim character-trigram TF cosine similarity in `kbpde_analyzer.py`), prompt-injection / authority-spoofing patterns, chunk stuffing, and scope-aware numerical conflicts.
   - Heuristic risk scores (0..100) and trust statuses quarantine/restrict untrusted uploads fail-closed before they reach Qdrant, FTS5/GIN lexical indexes, or RAG prompts.

2. **CLEVE (Claim-Level Evidence Verification Engine)**
   - Integrated directly into `ChatService._generate_answer`, `ReleLineageService.record_message_lineage`, and `POST /chat/messages/{message_id}/verify-claims`.
   - Extracts atomic claims preserving `[n]` citations, validates numeric/unit agreement, polarity alignment, factual term coverage, and `KnowledgeConflict` overlap against authorized retrieved chunks (`SUPPORTED`, `CONTRADICTED`, `PARTIALLY_SUPPORTED`, `INSUFFICIENT_EVIDENCE`, `CONFLICTING_EVIDENCE`, `NOT_VERIFIABLE`).
   - Retrieval similarity scores alone never grant `SUPPORTED`.
   - Enforces a single-pass bounded correction (`cleve_max_regenerations = 1`) for contradicted claims to eliminate infinite regeneration loops, and qualifies residual unresolved statements cleanly.
   - Integrates with RELE revocations and DDVE deletions so revoked/deleted evidence invalidates dependent claims immediately.

3. **DDVE (Distributed Data Deletion Verification Engine)**
   - Coordinated by `DeletionCoordinator` (`ddve_service.py`) and persisted in `deletion_jobs` (`0006_cleve_ddve_ctild`).
   - Immediately blocks access by setting `Document.security_status = "DELETING"`, invalidating `ReleCacheService`, and tombstoning `AnswerEvidenceLineage` / dependent `AnswerClaim` records BEFORE deleting external stores.
   - Executes idempotent purges across Qdrant (`VectorStore.delete_document`), Lexical/FTS5 (`SqlLexicalIndex.delete_document`), Object Storage (`LocalStorage` / `S3Storage`), RELE cache, and PostgreSQL (`Document` cascade), followed by independent verification probes (`count_document_vectors`, `count_document`, `verify_deleted`, `count_document_entries`).
   - Generates canonical `DeletionVerificationReport` signed with `report_sha256` and explicitly records honest storage-media limitations (e.g., S3/Backblaze B2 object versioning / lifecycle windows and OS physical block sanitization).
   - Recovers interrupted or `PARTIALLY_COMPLETED` jobs via `run_outbox_worker_loop` and `POST /security/deletions/jobs/{job_id}/retry`.

4. **CTILD (Cross-Tenant Information Leakage Detection & Prevention Engine)**
   - Enforces server-derived `tenant_id` scoping across SQLAlchemy repositories, `SqlLexicalIndex`, `ReleCacheService`, and `QdrantVectorStore.search` (runtime post-filter payload assertion dropping any mismatched `tenant_id`).
   - Captures foreign-tenant header denials (`TENANT_HEADER_DENIED`) and foreign UUID probes (`FOREIGN_RESOURCE_PROBE`) passively inside exception handlers (`core/exceptions.py`) without altering generic 403/404 responses (no existence oracle leakage).
   - Escalates sliding-window probing (`>= ctild_alert_threshold`) to `REPEATED_ENUMERATION_ALERT` (`CRITICAL`).
   - Enforces strict separation between tenant-scoped monitoring (external principals masked) and platform-admin global visibility (`platform_admin_emails` allowlist), plus live `POST /security/isolation/self-check`.

## PostgreSQL Row-Level Security (RLS) Guidance for Production Neon

SQLite (local dev/tests) does not support PostgreSQL RLS; therefore application-layer repository/vector/lexical fencing remains always-on across all dialects. For Neon PostgreSQL deployments requiring DB-level defense-in-depth, administrators can additionally enable `ENABLE ROW LEVEL SECURITY` using `current_setting('app.current_tenant_id', true)::uuid` on tenant-scoped tables (`documents`, `document_chunks`, `conversations`, `deletion_jobs`, `tenant_isolation_events`) alongside `SET LOCAL app.current_tenant_id` per transaction.

## Database Migration

- **Revision `0006` (`0006_cleve_ddve_ctild.py`):**
  - Alters `answer_evidence_lineage` (`document_version`, `evidence_trust_status`)
  - Alters `answer_claims` (`cleve_status`, `verification_score`, `verification_explanation`, `evidence_trust_status`, `regeneration_attempts`, `validated_text`, indexed `cleve_status`)
  - Creates `deletion_jobs` and `tenant_isolation_events` with composite tenant/status/timestamp indexes.
