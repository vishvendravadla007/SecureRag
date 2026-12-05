# SecureRAG Step 5 — Groq LLM & End-to-End RAG Pipeline Audit Report

**Workspace:** `C:\Users\vishv\securerag` (branch `testing`)  
**LLM Target:** Groq (`OpenAI-compatible` chat-completions API)  
**Scope:** Step 5 ONLY (Groq integration, embeddings, document ingestion pipeline, tenant-scoped retrieval, grounded chat citations, isolated testing, and safe local hardening). No production data was modified, no production vectors/collections were touched, and no commits, pushes, or deployments were performed.

---

## 1. Groq Configuration

- **Expected Environment Variables (`backend/app/core/config.py`, `backend/app/services/rag/llm.py`):**
  - `LLM_PROVIDER`: `"openai"` (configured in `render.yaml`) or `"groq"` (added alias). Paste artifacts (`LLM_*=`, quotes) are stripped on load.
  - `LLM_MODEL`: Target model ID (e.g., Groq `llama-3.1-8b-instant`; required — empty returns `501 SERVICE_NOT_CONFIGURED`).
  - `LLM_API_KEY`: Bearer credential (`Field(..., repr=False)`; required for `api.openai.com` and `api.groq.com`, optional only for custom/local endpoints such as `http://localhost:11434/v1`).
  - `LLM_BASE_URL`: Hosted Groq endpoint `https://api.groq.com/openai/v1` (in `render.yaml`). Defaults to `https://api.groq.com/openai/v1` when `LLM_PROVIDER=groq` and `LLM_BASE_URL` is unset/default OpenAI URL.
  - `LLM_TIMEOUT_SECONDS`: Float request timeout (`default=30.0`, valid `1..300`).
- **Client & Request Architecture (`OpenAIChatProvider` in `backend/app/services/rag/llm.py`):**
  - Uses `httpx.AsyncClient` posting JSON to `{base_url}/chat/completions` with `temperature = 0.2`, `max_tokens` clamped in `ChatService` (`64..8192`, default `1024`), and `[system, user]` single-turn prompt framing (`SYSTEM_PROMPT` + `_render_user_message` in `answer.py` / `llm.py`).
  - **Token & Context Budgeting:** `bound_context()` (`answer.py`) limits passages to `MAX_CONTEXT_CHUNKS = 8` and `MAX_CONTEXT_CHARS = 12_000`, truncating only the tail passage if needed. Conversation history rows are persisted in PostgreSQL/SQLite for UI playback rather than re-injected into the Groq prompt window.
  - **Rate-Limit, Retry & Error Handling:** Bounded transient retries (`retry_attempts = 2`, `retry_delay = 0.25s`) apply to HTTP `{429, 502, 503, 504}` (honoring integer `Retry-After` capped at `2.0s`), `httpx.TimeoutException`, `httpx.ConnectError`, and `httpx.RemoteProtocolError`. Exhausted `429` maps cleanly to `429 TOO_MANY_REQUESTS`; timeouts, transport failures, other non-2xx responses, malformed JSON, or empty/thinking-only responses map to `503 SERVICE_UNAVAILABLE` with zero upstream body or API key leakage.
  - **Streaming:** No backend SSE streaming endpoint exists (`src/lib/api/chat.ts` confirms real mode issues `POST /chat/conversations/{id}/messages` and renders the returned grounded answer directly).

---

## 2. Embedding Configuration

- **Configured Provider (`backend/app/services/ingestion/embeddings.py`, `backend/app/services/rag/__init__.py`):**
  - `EMBEDDING_PROVIDER`: `"hashing"` (production default in `render.yaml`) or `"fastembed"` (optional local ONNX semantic provider).
  - `EMBEDDING_DIM`: **`384`** (`render.yaml`, matching the `384`-dimension `COSINE` Qdrant collection).
  - `EMBEDDING_MODEL` / `EMBEDDING_CACHE_DIR`: Optional overrides for `fastembed` (`DEFAULT_FASTEMBED_MODEL = "BAAI/bge-small-en-v1.5"`, also `384` dims). `FastEmbedEmbeddingProvider` validates exact model dimension metadata before loading or downloading weights and maintains an LRU cache (`_MAX_CACHED_MODELS = 2`).
- **Preprocessing & Batching:**
  - `HashingEmbeddingProvider` lowercases text, collapses whitespace (`\s+` -> space), extracts word tokens (`\w+`) plus character trigrams (`c:...`), hashes features via `blake2b` into a `384`-dim signed vector, and applies L2 normalization (`_l2_normalize`) so dot/cosine similarity remains well-scaled.
  - Document ingestion embeds all chunk texts via `embed_documents(texts)` per document upload (`IngestionPipeline.ingest`), while queries embed once via `embed_query(text)`.
- **Production Compatibility:** `EMBEDDING_PROVIDER=hashing` + `EMBEDDING_DIM=384` matches the existing `384`-dim `COSINE` Qdrant collection (`securerag`) cleanly with no model or dimension drift.

---

## 3. Document Ingestion Architecture

Trace verified across `backend/app/api/v1/documents.py`, `backend/app/services/document_service.py`, `backend/app/services/ingestion/processor.py`, `chunker.py`, and `pipeline.py`:

1. **Upload & Validation:** `POST /documents/upload` reads at most `MAX_UPLOAD_BYTES + 1` bytes; `_validate_content()` enforces `is_supported()`, non-empty bytes (`422 EMPTY_DOCUMENT`), and `<= max_upload_bytes` (`413 FILE_TOO_LARGE`). Unsupported extensions fail with `415 UNSUPPORTED_FILE_TYPE`.
2. **Metadata & Storage:** Creates `Document(status="processing")`, adds default `DocumentPermission` (for `public`/`internal`), stores private bytes via `LocalStorage`/`S3Storage`, persists `storage_path`, logs `DOCUMENT_UPLOAD`, and commits initial metadata.
3. **Text Extraction & Normalization (`FileDocumentProcessor`):**
   - Supported formats verified: `pdf` (via `pypdf`), `docx` (via `python-docx`, preserving body order of paragraphs and flattened pipe-delimited tables), and plain-text variants (`txt`, `md`, `markdown`, `csv`, `tsv`, `log`, `json`, `yaml`, `yml`; decoded `utf-8-sig` -> `utf-8` -> `cp1252` -> `latin-1`, form-feed split into pages).
   - Corrupt/encrypted PDFs or DOCX files fail cleanly with `422 DOCUMENT_UNREADABLE`; blank/image-only PDFs fail with `422 EMPTY_DOCUMENT`.
4. **Chunking (`ChunkingService`):** Collapses extra whitespace while retaining paragraph breaks (`\n\n`), splits within `CHUNK_SIZE = 800` / `CHUNK_OVERLAP = 120` preferring paragraph/newline/sentence/word boundaries, and computes deterministic `stable_chunk_id` (UUID5 from `document_id:page:index:sha256[:16]`).
5. **Embedding & Dual Indexing (`IngestionPipeline.ingest`):** Generates `384`-dim vectors, writes flush-only canonical rows + SQLite FTS5 mirror via `SqlLexicalIndex.replace_document`, deletes prior document vectors in Qdrant, and upserts `(vector, payload)` with `tenant_id`, `document_id`, `collection_id`, `chunk_index`, `page`, `filename`, `text`.
6. **Status Transition & Failure Recovery:** Success sets `status="ready"`, updates `page_count` and `chunk_count`, and audits `DOCUMENT_INDEXED`. On ingestion exception, `DocumentService._run_ingestion` executes `db.rollback()`, removes compensated lexical rows, sets `status="failed"`, and audits `INGESTION_FAILED` with sanitized reason text.
7. **Duplicate Uploads Observation:** Uploading a file with the same name creates a new `Document` record (`uuid4`) rather than deduplicating at upload time; `POST /documents/{document_id}/content` re-ingests an existing document idempotently by replacing its lexical rows and Qdrant vectors.

---

## 4. Retrieval Architecture

Verified in `backend/app/services/rag/retriever.py`, `reranker.py`, and `lexical.py`:

- **Modes (`RETRIEVAL_MODE`):** Supports `"vector"` (default) and `"hybrid"` (`render.yaml` sets `RETRIEVAL_MODE=hybrid`). Misconfigured hybrid without a DB lexical index fails closed (`501 SERVICE_NOT_CONFIGURED`).
- **Execution Order (`TenantScopedRetriever`):**
  1. Validates non-empty query (`<= 1000` chars) and `top_k` (`1..50`).
  2. Resolves caller `Role` strictly from DB `Membership(user_id, tenant_id)` (`403 TENANT_ACCESS_DENIED` if absent).
  3. Fetches bounded candidate pool (`_initial_fetch(top_k)`, hard-capped at `MAX_CANDIDATES = 40`) using server-side `tenant_id` fence (Qdrant `build_tenant_filter` + SQL `WHERE tenant_id = ...`).
  4. Deduplicates union (`_union_candidates`) by `chunk_id` and executes **one authoritative DB `Document` / `DocumentPermission` visibility filter** (`_visible_document_ids`) over current DB grants before ranking.
  5. Recomputes dense per-source ranks strictly over authorized candidates (`_recompute_source_ranks`) and applies Reciprocal Rank Fusion (`RRF_K = 60`), closing rank side-channels from unauthorized docs.
  6. Applies `HeuristicReranker` (default offline lexical overlap) or optional `FastEmbedReranker` strictly over authorized chunks (`<= 40`).

---

## 5. Tenant Isolation Results

- Vector search filters are server-built via `build_tenant_filter()`, explicitly discarding any caller-supplied `"tenant_id"` inside `extra_filter`.
- Lexical search (`SqlLexicalIndex`) queries PostgreSQL/SQLite with mandatory `tenant_id` binding.
- `ChatService` fetches conversations via `ConversationRepository.get(tenant.id, conversation_id, user_id=user.id)` and narrows collection filters strictly to tenant-validated collections.
- Cross-tenant and cross-user isolation regression tests passed with zero foreign chunks or foreign citations reaching prompts or API responses.

---

## 6. Citation Verification

- **Backend (`build_citations` in `backend/app/services/rag/answer.py`):**
  - `OpenAIChatProvider` always returns `citations=[]`.
  - Only `[n]` markers matching `1 <= n <= len(context)` are resolved, deduplicated, and hydrated exclusively from retrieved chunk metadata (`documentId`, `documentName`, `collectionId`, `collectionName`, `pageNumber`, `chunkId`, `quote[:200]`). Invented indices (e.g. `[99]`) and empty-context markers produce `citations = []` cleanly.
- **Frontend (`src/components/chat/citation.tsx`, `message.tsx`, `source-preview.tsx`):**
  - Renders inline `CitationChip` triggers, expandable `Sources` cards (`CitationSource`), and a slide-over `SourcePreview` sheet fetching tenant-authorized `/documents/{id}/pages` with highlighted matched passages and private download support.

---

## 7. Test Results

1. **Backend Lint (`ruff check app tests` in `C:\Users\vishv\securerag\backend`):**
   - Result: `All checks passed!` (exit code `0`).
2. **Isolated Backend RAG, Ingestion, Embedding, Retrieval, ACL & Chat Suite:**
   - Command: `pytest tests/test_chat_generation.py tests/test_embeddings.py tests/test_embeddings_fastembed.py tests/test_chunking.py tests/test_ingestion_processor.py tests/test_ingestion_api.py tests/test_ingestion_lexical.py tests/test_retrieval.py tests/test_retrieval_hybrid.py tests/test_retrieval_rerank.py tests/test_retrieval_response.py tests/test_reranker_neural.py tests/test_search_acl.py tests/test_search_rate_limit.py tests/test_lexical_index.py tests/test_lexical_search.py tests/test_tenant_security_regression.py tests/test_e2e_acceptance.py tests/test_config.py -q`
   - Result: **`303 passed, 1 warning in 350.99s (0:05:50)`** (zero failures, zero skips; using isolated SQLite `:memory:`, local `HashingEmbeddingProvider`, in-memory Qdrant, `tmp_path` storage, synthetic PDF/DOCX/TXT/CSV docs, and mocked HTTP/provider transports).
   - Warning note: in-memory Qdrant emits standard `UserWarning: Payload indexes have no effect in the local Qdrant`.
3. **Frontend Chat API Unit Test (`npm test -- --run src/lib/api/chat.test.ts`):**
   - Result: **`1 passed (1)`** in Vitest (`303ms`).

---

## 8. Files Modified (Local Working Tree Only — Uncommitted)

- `backend/app/services/rag/llm.py`
- `backend/tests/test_chat_generation.py`
- `backend/tests/test_ingestion_processor.py`
- `docs/SECURERAG_RAG_PIPELINE_AUDIT.md` (this report)

---

## 9. Confirmed Fixes

1. **`LLM_PROVIDER=groq` Support & Keyless Guard (`backend/app/services/rag/llm.py`):**
   - Registered `"groq"` in `_LLM_PROVIDERS` and defaulted `base_url` to `https://api.groq.com/openai/v1` when `LLM_PROVIDER=groq` and no custom URL is specified.
   - Required non-empty `LLM_API_KEY` whenever targeting `api.groq.com` (previously only enforced for `api.openai.com`), failing fast with `501 SERVICE_NOT_CONFIGURED` while keeping custom local URLs (`http://localhost:11434/v1`) keyless.
2. **Groq Rate-Limit (`429`) & Transient Retry Handling (`backend/app/services/rag/llm.py`):**
   - Added bounded retry (`retry_attempts=2`, `retry_delay=0.25s`) on HTTP `{429, 502, 503, 504}` (honoring numeric `Retry-After` capped at `2.0s`), timeouts, and `ConnectError` / `RemoteProtocolError`.
   - Mapped exhausted HTTP `429` cleanly to `429 TOO_MANY_REQUESTS` without leaking upstream error text.
3. **Additional Automated Coverage (`test_chat_generation.py`, `test_ingestion_processor.py`):**
   - Added unit tests for `LLM_PROVIDER=groq` defaults/missing-key checks, `429` retry recovery and exhausted `429` mapping, CSV extraction, and a full end-to-end hybrid-retrieval grounded chat & cross-tenant isolation regression test with `OpenAIChatProvider` + `MockTransport`.

---

## 10. Live Integration Status

- **Groq API (Live):** **NOT TESTED LIVE FROM THIS ENVIRONMENT.** Local `backend/.env` targets local Ollama (`http://localhost:11434/v1`, `qwen3:4b`) and contains no Groq Cloud API key.
- **Qdrant Cloud (Production):** **STILL UNRESOLVED (`503 qdrant: error`)** pending manual Qdrant Cloud / Render verification from Step 2.
- **Backblaze B2 (Production):** **NOT VERIFIED LIVE** pending Render/B2 dashboard verification from Step 4.
- **Neon PostgreSQL (Production):** Connectivity `ok`, pending manual confirmation of revision `0003` from Step 3.

---

## 11. Remaining Blockers

1. **No Live Groq Credentials Locally:** Live Groq model call (`llama-3.1-8b-instant` / configured model), real RPM/TPM behavior, and live API key authentication remain unverified until checked against Render's configured `LLM_API_KEY`.
2. **Upstream Infrastructure Blockers Carried Forward:** Production Qdrant Cloud cluster (`503`), unverified Neon `0003` revision, and unverified Backblaze B2 credentials prevent full live production RAG ingestion + generation testing until resolved.
3. **Changes Uncommitted / Undeployed:** All Step 2–5 local code fixes remain uncommitted until user approval.

---

## 12. Required Manual Actions

1. **Verify Render LLM & RAG Environment Variables (`https://dashboard.render.com`):**
   - `LLM_PROVIDER=openai` (or `groq` once updated code is deployed)
   - `LLM_BASE_URL=https://api.groq.com/openai/v1`
   - `LLM_MODEL=<active Groq model ID, e.g. llama-3.1-8b-instant>`
   - `LLM_API_KEY=<valid Groq API key>` (no quotes or `LLM_API_KEY=` prefix)
   - `LLM_TIMEOUT_SECONDS=30`
   - `EMBEDDING_PROVIDER=hashing`, `EMBEDDING_DIM=384` (matching existing Qdrant collection)
   - `RETRIEVAL_MODE=hybrid`
2. **Resolve Steps 2–4 Infrastructure Before Live E2E Smoke Testing:**
   - Ensure Qdrant Cloud cluster is active and `/health/ready` returns `200 {"status":"ready","checks":{"database":"ok","redis":"disabled","qdrant":"ok"}}`.
   - Confirm Neon `alembic_version = 0003`.
   - Verify Backblaze B2 (if enabled on Render) or keep `STORAGE_PROVIDER=local` intentionally for demo.
3. **Safe Post-Deployment Verification:** Upload one isolated non-confidential QA document (`txt`), ask a question scoped to that test tenant/collection, verify accurate `[1]` citation and answer persistence, then delete only that QA test conversation/document.
