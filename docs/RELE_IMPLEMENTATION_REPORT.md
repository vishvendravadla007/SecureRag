# Revocable Evidence Lineage Engine (RELE) Implementation Report

## 1. Architecture Summary & Security Invariants

SecureRAG now embeds the **Revocable Evidence Lineage Engine (RELE)** across the full retrieval, storage, synchronization, conversation history, claim verification, and Next.js dashboard layers without duplicating core RBAC or tenant tables.

### Key Architectural Principles
1. **Single Authoritative Source of Truth (PostgreSQL):** Every document access decision evaluates `documents` + `document_permissions` in PostgreSQL via `DocumentRepository.visibility_clause`, `DocumentRepository.not_revoked_clause`, `DocumentService._can_view`, `TenantScopedRetriever._visible_document_ids`, and `ReleLineageService.authorized_document_ids`.
2. **Fail-Closed Enforcement:** Explicit `user_id` rows with `status == "REVOKED"` override active role grants, organization-wide (`internal`/`public`) grants, document creator ownership, and admin defaults. If database permission verification raises an error, retrieval aborts with `503 AUTHORIZATION_CHECK_FAILED` rather than returning cached or unverified passages.
3. **Preservation of Shared Assets:** Revoking User A from a document NEVER deletes raw files in local/Backblaze B2 storage or shared Qdrant vector points needed by User B. Qdrant receives additive, non-destructive `revoked_user_ids` ACL metadata updates.
4. **Zero Mandatory New Paid Infrastructure:** The Transactional Outbox worker (`RevocationOutboxProcessor` / `run_outbox_worker_loop`) and `ReleCacheService` run natively on the configured PostgreSQL/SQLite database and FastAPI async runtime, with optional Redis epoch invalidation when `REDIS_URL` is configured.

---

## 2. Database Schema & Migration (`0004_rele_revocation_and_lineage.py`)

- **Extended `document_permissions`** (`backend/app/models/document.py`):
  - Added `tenant_id` (indexed FK `tenants.id`), `permission_level` (`READ | WRITE | ADMIN`), `status` (`ACTIVE | REVOKED`, indexed), `granted_at`, `granted_by`, `revoked_at`, `revoked_by`, `revocation_reason`.
  - Added composite indexes `ix_document_permissions_doc_user_status` and `ix_document_permissions_tenant_doc_user_status`.
- **Transactional Outbox (`revocation_events`)** (`backend/app/models/rele.py`):
  - Tracks `tenant_id`, `document_id`, `affected_user_id`, `actor_user_id`, `event_type` (`ACCESS_REVOKED | ACCESS_GRANTED`), `status` (`PENDING | PROCESSING | COMPLETED | FAILED`), `attempts`, `max_attempts`, `next_retry_at`, `last_error`, `created_at`, `processed_at`, and `payload`.
- **Evidence Lineage & Claims (`answer_evidence_lineage`, `answer_claims`, `claim_evidence_links`)** (`backend/app/models/rele.py`):
  - Links every assistant `Message` inside a `Conversation` and `Tenant` to its supporting `document_id` (plus preserved `source_document_id`), `chunk_id`, `chunk_index`, `page_number`, `citation_index`, `relevance_score`, and individual extracted claims with `verification_status` (`VERIFIED | REVALIDATION_REQUIRED | UNSUPPORTED | REVOKED_EVIDENCE`).
- **Migration Tested:** Verified SQLite upgrade (`0001 -> 0004`), downgrade (`0004 -> 0003` and `0002`), re-upgrade (`0004`), and PostgreSQL SQL DDL generation via Alembic.

---

## 3. API Endpoints Implemented

All endpoints follow SecureRAG camelCase JSON serialization + snake_case/camelCase input parsing, tenant isolation, and RBAC guards (`backend/app/api/v1/documents.py`, `backend/app/api/v1/rele.py`, `backend/app/api/v1/chat.py`):

- `POST /api/v1/documents/{document_id}/revoke-access` (idempotent user revocation + atomic `RevocationEvent` outbox creation + audit logging + immediate cache invalidation & outbox sync trigger)
- `POST /api/v1/documents/{document_id}/grant-access` (grant or restore `READ | WRITE | ADMIN` access + outbox sync)
- `GET /api/v1/documents/{document_id}/revocations` (per-document access entries, reasons, timestamps, and outbox sync statuses)
- `GET /api/v1/revocations/events` (`ADMIN+`, outbox event inspection filtered by status/document)
- `POST /api/v1/revocations/events/process` (`ADMIN+`, batch processing of pending/retryable outbox events)
- `POST /api/v1/revocations/events/{event_id}/retry` (`ADMIN+`, explicit retry for failed events)
- `GET /api/v1/chat/messages/{message_id}/lineage` (viewer-authorized evidence chunks & claim verification breakdown; redacts revoked sources)
- `POST /api/v1/chat/messages/{message_id}/revalidate` (revalidates affected claims against currently authorized alternative evidence or marks `UNSUPPORTED`)

---

## 4. Retrieval, Outbox Sync, Cache & Lineage Flow

1. **Immediate Retrieval & Endpoint Authorization:**
   - `DocumentRepository.not_revoked_clause` & `visibility_clause`, `DocumentService._can_view`, `SearchService.search`, `TenantScopedRetriever._visible_document_ids`, and `ChatService` enforce live DB permissions before and after retrieval/reranking.
   - `QdrantVectorStore.search` applies `exclude_user_id` (`must_not` on `revoked_user_ids`) as defense-in-depth, backed by PostgreSQL truth filtering.
   - `ChatService._generate_answer` performs a final pre-assembly DB authorization check (`ReleLineageService.filter_authorized_chunks`) before sending chunks to the LLM.
2. **Reliable Outbox Worker & Recovery:**
   - `RevocationOutboxProcessor` updates Qdrant `revoked_user_ids` payloads non-destructively, invalidates `ReleCacheService`, marks affected user `AnswerEvidenceLineage`/`AnswerClaim` records, and logs `REVOCATION_EVENT_PROCESSED` / `REVOCATION_SYNC_FAILED` to `audit_logs`.
   - Failed syncs record exponential backoff retries without rolling back the immediate PostgreSQL revocation.
   - App startup registers a FastAPI `lifespan` background worker loop (`run_outbox_worker_loop`) to recover `PENDING`/`FAILED` events after restarts without external paid queue infrastructure.
3. **Conversation History & Claim Revalidation:**
   - Reading conversations (`GET /chat/conversations` and `GET /chat/conversations/{id}`) dynamically checks every referenced document against the caller's live DB permissions, strips unauthorized citations/snippets, and redacts unvalidated revoked claims (`revalidationRequired=True`).
   - Revalidation preserves unaffected `VERIFIED` claims, queries currently authorized chunks per affected claim, grounds supported replacements, and marks insufficient claims `UNSUPPORTED`.

---

## 5. Frontend UI Integration

- **Document Permissions & Revocation Controls** (`src/components/documents/document-permissions.tsx`): Added member grant/level (`READ`/`WRITE`/`ADMIN`) controls, an interactive User Access & Revocation Ledger table with outbox sync badges (`COMPLETED`, `PENDING`, `FAILED`), confirmation `AlertDialog` with optional reason, and one-click access restoration.
- **Document & Security Audit Views** (`src/app/app/documents/[id]/page.tsx`, `src/components/security/audit-table.tsx`): Added human-readable audit labels and tones for `DOCUMENT_ACCESS_REVOKED`, `DOCUMENT_ACCESS_GRANTED`, `REVOCATION_EVENT_PROCESSED`, `REVOCATION_SYNC_FAILED`, and `EVIDENCE_REVALIDATED`.
- **Chat Lineage & Revalidation UI** (`src/components/chat/message.tsx`, `src/components/chat/chat-window.tsx`): Added revocation warning banners on affected answers, an interactive **Evidence Lineage** panel displaying per-claim verification status (`VERIFIED`, `REVALIDATION_REQUIRED`, `UNSUPPORTED`, `REVOKED_EVIDENCE`) and authorized source chunks, and one-click **Revalidate answer** action.

---

## 6. Known Operational Notes

- When Redis is unconfigured, `ReleCacheService` operates per-process in memory (and PostgreSQL always validates authorization on every request regardless of cache backend).
- In local embedded Qdrant tests (`:memory:`), `qdrant-client` logs a non-fatal `UserWarning` that payload indexes have no effect locally; production Qdrant servers index `revoked_user_ids` natively as keyword arrays.
