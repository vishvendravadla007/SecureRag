# SecureRAG Step 2 — Qdrant Cloud Connectivity Diagnosis & Recovery Report

**Workspace:** `C:\Users\vishv\securerag` (branch `testing`)  
**Production Backend:** `https://securerag-3sxo.onrender.com`  
**Scope:** Step 2 ONLY (Qdrant Cloud investigation, local code hardening, automated test verification, live production probe, and recovery runbook). No commits, pushes, deployments, or production environment changes were performed.

---

## 1. Root Cause

Live probes confirm the Render backend process is running (`GET /health` returns HTTP `200 {"status":"ok"}`), while the readiness check `GET /health/ready` returns HTTP `503 {"status":"degraded","checks":{"database":"ok","redis":"disabled","qdrant":"error"}}`.

- **Code-level proof that `QDRANT_URL` is present on Render:** In `backend/app/main.py`, `checks["qdrant"]` defaults to `"disabled"` when `settings.qdrant_url` is empty (`UnconfiguredVectorStore`). Because Render returns `"qdrant": "error"` instead of `"disabled"`, `QDRANT_URL` is configured (non-empty) in Render, `QdrantVectorStore` initialized, and `self._client.get_collections()` raised an exception at runtime.
- **Why exact runtime failure is hidden in current production:** Deployed Render runs an earlier commit that:
  1. Logs only generic failure text on `/health/ready` without recording exception class names (`type(exc).__name__`) or HTTP status codes (`status_code`).
  2. Uses the `qdrant-client` default 5-second request timeout without HTTPS scheme normalization or paste-artifact stripping (`QDRANT_URL=...`, surrounding quotes, trailing slashes).
  3. Does not perform bounded retries for transient network resets/5xx responses.
- **External infrastructure factors:** Neither Render CLI (`render`) nor Qdrant Cloud dashboard/credentials are accessible from this workstation (`backend/.env` points to `http://localhost:6333`, with no local Qdrant daemon running). Consequently, live cluster state—such as a paused/suspended Qdrant Cloud Free Tier cluster, invalid/rotated `QDRANT_API_KEY`, misformatted `QDRANT_URL`, or transient timeout—cannot be observed or modified from this environment.

---

## 2. Evidence

| Check / Inspection | Observed Result |
| :--- | :--- |
| Live `GET https://securerag-3sxo.onrender.com/health` | HTTP `200` `{"status":"ok"}` |
| Live `GET https://securerag-3sxo.onrender.com/health/ready` | HTTP `503` `{"status":"degraded","checks":{"database":"ok","redis":"disabled","qdrant":"error"}}` |
| `qdrant-client` version in `backend/.venv` | `1.19.1` |
| `QdrantClient` runtime inspection (`create_qdrant_client`) | Confirms `prefer_grpc=False`, `check_compatibility=False`, `timeout=15`, normalized `rest_uri` (`https://...`), and `api-key` HTTP header propagation |
| Local `.env*` & Render CLI check | `render` CLI not installed; no Qdrant Cloud URL or API key present locally |

---

## 3. Files Inspected

- `backend/app/services/ingestion/vector_store.py`
- `backend/app/services/ingestion/embedding_migration.py`
- `backend/app/services/ingestion/pipeline.py`
- `backend/app/services/rag/__init__.py`
- `backend/app/core/config.py`
- `backend/app/core/dependencies.py`
- `backend/app/main.py`
- `backend/tests/test_health.py`
- `backend/tests/test_vector_store.py`
- `backend/tests/test_config.py`
- `render.yaml`

---

## 4. Files Modified (Local Working Tree Only — Uncommitted)

- `backend/app/services/ingestion/vector_store.py`
- `backend/app/services/ingestion/embedding_migration.py`
- `backend/app/core/config.py`
- `backend/app/services/rag/__init__.py`
- `backend/app/main.py`
- `backend/tests/test_vector_store.py`
- `backend/tests/test_health.py`
- `docs/SECURERAG_QDRANT_RECOVERY.md` (this report)

---

## 5. Fixes Implemented

1. **Unified Hardened Client Factory (`create_qdrant_client` in `backend/app/services/ingestion/vector_store.py`):**
   - Reused by both `QdrantVectorStore.__init__` and `QdrantCollectionCatalog.__init__` (`backend/app/services/ingestion/embedding_migration.py`).
   - Trims whitespace, surrounding quotes, and trailing `/`, prepends `https://` when the protocol scheme is omitted (except `:memory:`), trims `QDRANT_API_KEY`, applies configurable `timeout` (`DEFAULT_QDRANT_TIMEOUT = 15.0`, wired from `settings.qdrant_timeout_seconds`), and sets `prefer_grpc=False` and `check_compatibility=False` for reliable HTTPS/REST communication with Qdrant Cloud.
2. **Paste-Artifact Normalization & Timeout Setting (`backend/app/core/config.py`, `backend/app/services/rag/__init__.py`):**
   - Strips accidental pasted `KEY=` prefixes, quotes, and trailing slashes via `_strip_paste_artifacts` and `_normalize_qdrant_url`.
   - Adds `qdrant_timeout_seconds: float = Field(default=15.0, ge=1, le=120)` and passes it into `QdrantVectorStore`.
3. **Bounded Transient Retry (`_call_with_retry`, `_is_transient_qdrant_error` in `backend/app/services/ingestion/vector_store.py`):**
   - Retries idempotent read-only operations (`check_health`, `_collection_exists`, `search`) up to `retry_attempts=2` (`retry_delay=0.25s`) only on transient transport/timeout/5xx/`408`/`429` errors.
   - Fails immediately without retrying HTTP `401`/`403` authentication or other non-transient `4xx` client errors.
4. **Non-Destructive 384-Dim & `COSINE` Compatibility Guards (`backend/app/services/ingestion/vector_store.py`):**
   - `_ensure_collection` checks existing collection vector width and distance (`_collection_vector_config`) before writing, raising `VectorDimensionMismatchError` (`503`) or `VectorDistanceMismatchError` (`503`) rather than deleting, resizing, or recreating existing collections.
   - `_ensure_payload_indexes` remains strictly additive for `("tenant_id", "collection_id", "document_id")`.
5. **Safe Readiness Diagnostics (`backend/app/main.py`):**
   - Logs `type(exc).__name__` and optional HTTP `status_code` when `vector_store.check_health()` fails, without ever logging `QDRANT_URL`, `QDRANT_API_KEY`, or response error bodies to HTTP responses or logs.

---

## 6. Tests Executed & Actual Results

All commands were executed inside `C:\Users\vishv\securerag\backend` using `.venv\Scripts\`:

1. **`ruff check app tests`**
   - Result: `All checks passed!` (exit code `0`).
2. **`pytest tests/test_vector_store.py tests/test_health.py tests/test_embedding_migration.py -q`**
   - Result: `33 passed, 1 warning in 4.40s` (exit code `0`).
   - Verified scenarios (all offline using `:memory:`, mocked failure clients, and isolated `qa_*` collection names—zero production data touched):
     - Qdrant client HTTPS scheme, `timeout`, `prefer_grpc=False`, `check_compatibility=False`, paste normalization, and `api-key` header propagation.
     - Transient connection error retry (`ConnectionError` recovered on attempt 2).
     - Invalid credentials (`UnexpectedResponse` 401/403) fails without retry and `/health/ready` returns `503` `"qdrant": "error"` without leaking API keys or error bodies.
     - Collection existence and empty search when unindexed.
     - Existing collection protection for `384`-dimension and `COSINE` distance (`VectorDimensionMismatchError` and `VectorDistanceMismatchError` refuse writes without altering existing vectors).
     - Isolated `384`-dim `COSINE` test collection insert/retrieve (`qa_isolated_*`).
     - Mandatory tenant isolation (`tenant-a` vs `tenant-b`, plus forged `extra_filter={"tenant_id": "tenant-b"}` ignored).
     - Payload filtering (`collection_id`, `document_ids`, `extra_filter` on `classification`).
     - Readiness probe states: `ok`, `error`, and `disabled`.
3. **`pytest -q` (full backend test suite)**
   - Result: `453 passed, 1 warning in 411.20s (0:06:51)` (exit code `0`, zero failures, zero skips).
   - Warning note: in-memory Qdrant emits `UserWarning: Payload indexes have no effect in the local Qdrant. Please use server Qdrant if you need payload indexes.`

---

## 7. Production Connection Status

**Status: STILL DEGRADED / NOT YET RESOLVED IN PRODUCTION.**

After local fixes and tests completed, re-probing `https://securerag-3sxo.onrender.com/health/ready` returned:

- HTTP `503`
- Body: `{"status":"degraded","checks":{"database":"ok","redis":"disabled","qdrant":"error"}}`

Production Qdrant connectivity must **not** be considered fixed until `/health/ready` returns HTTP `200` with `"qdrant": "ok"`.

---

## 8. Manual Render & Qdrant Cloud Dashboard Actions Required

Perform these read-only checks first without deleting or recreating any collection:

1. **Inspect Qdrant Cloud Dashboard (`https://cloud.qdrant.io`):**
   - Open your cluster and verify its status is **Active** (if **Paused** / **Suspended** due to free-tier inactivity, resume/reactivate it and wait until healthy).
   - Copy the cluster REST endpoint URL (format: `https://<cluster-id>.<region>.cloud.qdrant.io:6333`).
   - Open **API Keys** and confirm a valid read/write key exists for this cluster (do not expose it).
   - Open **Collections** and inspect the existing collection (default `securerag`):
     - Confirm **Vector size = `384`** and **Distance = `Cosine`**.
     - Confirm existing points/vectors remain intact (**do NOT delete or recreate**).
     - Check whether payload indexes exist for `tenant_id`, `collection_id`, and `document_id` (keyword).
2. **Inspect Render Dashboard (`https://dashboard.render.com`):**
   - Open the `securerag` backend service → **Environment** tab and verify:
     - `QDRANT_URL` matches the exact Qdrant Cloud HTTPS endpoint (no quotes, no trailing slash, no `QDRANT_URL=` prefix).
     - `QDRANT_API_KEY` matches the active Qdrant Cloud API key (no quotes or surrounding spaces).
     - `QDRANT_COLLECTION` matches the target collection name (e.g., `securerag`).
     - `QDRANT_TIMEOUT_SECONDS=15` (optional, defaults to `15.0` once updated code is deployed).
     - `EMBEDDING_PROVIDER=hashing` and `EMBEDDING_DIM=384` (matching the existing `384`-dim `Cosine` collection).
   - Open **Logs** in Render and check for `"Readiness check: Qdrant connectivity failed"` entries to see the exact failure if the cluster was already active.
3. **Deploy Updated Code & Re-Verify (only when you approve commit/push/deploy):**
   - After deploying the updated `testing` branch commit, check:
     - `GET https://securerag-3sxo.onrender.com/health/ready` → expect HTTP `200 {"status":"ready","checks":{"database":"ok","redis":"disabled","qdrant":"ok"}}`.
     - If `status` remains `degraded`, check Render logs for the newly added safe error log containing `type=<ExceptionClass> status=<HTTPStatus>` (no secrets logged).

---

## 9. Remaining Blockers

1. **No Live Qdrant Cloud / Render Access From This Environment:** Live cluster state, `QDRANT_URL`, `QDRANT_API_KEY`, and Render runtime logs cannot be accessed or verified locally.
2. **No Commit / Push / Deploy Performed:** Per Step 2 instructions, local fixes remain uncommitted in `C:\Users\vishv\securerag`, so production is still executing the previous deployment.
3. **End-to-End Vector Verification Pending Cluster Recovery:** Safe production collection inspection (`384`-dim `Cosine`, payload indexes) and later end-to-end verification remain blocked until Qdrant Cloud is verified active and reachable from Render.
