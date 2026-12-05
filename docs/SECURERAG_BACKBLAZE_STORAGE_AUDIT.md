# SecureRAG Step 4 — Backblaze B2 S3-Compatible Storage Audit Report

**Workspace:** `C:\Users\vishv\securerag` (branch `testing`)  
**Storage Target:** Backblaze B2 (S3-compatible API)  
**Scope:** Step 4 ONLY (storage code inspection, S3/B2 configuration & dependency verification, safe local hardening fixes, isolated unit & integration tests, and live status/manual runbook). No production objects were deleted, no production environment variables were modified, and no commits, pushes, or deployments were performed.

---

## 1. Storage Architecture

- **Protocol & Adapters (`backend/app/services/storage.py`):**
  - `Storage` Protocol defines `save(...)`, `read(...)`, `delete(...)`, and `exists(...)`.
  - `LocalStorage` (default `STORAGE_PROVIDER=local`) stores files under `STORAGE_DIR/<tenant_id>/<document_id>.<ext>`, supports legacy relative/absolute path reads cleanly, and enforces containment within `STORAGE_DIR` to block path traversal.
  - `S3Storage` (`STORAGE_PROVIDER=s3`) wraps `boto3.client("s3")` via `asyncio.to_thread` with lazy thread-safe client construction (`threading.Lock`), server-generated tenant-scoped object keys (`<tenant_id>/<document_id>.<ext>`), zero public ACLs/URLs/presigned URLs, and bucket privacy preservation.
  - `UnconfiguredStorage` allows FastAPI startup when S3 configuration is incomplete, failing reads/writes cleanly with `501 SERVICE_NOT_CONFIGURED` while keeping `delete` safe as a no-op for metadata cleanup.
- **Document Service & API Integration (`backend/app/services/document_service.py`, `backend/app/api/v1/documents.py`):**
  - `POST /documents/upload` & `POST /documents/{document_id}/content` bound uploads to `MAX_UPLOAD_BYTES + 1` (`10 MiB` default), store raw bytes via `DocumentService._store_file`, persist `storage_path`, and preserve operational resilience (`StorageError` on upload is logged without breaking vector/lexical ingestion).
  - `GET /documents/{document_id}/download` verifies tenant + RBAC/document visibility, reads exact bytes from `storage.read`, sets `Content-Type` (`DOWNLOAD_MEDIA_TYPES = MEDIA_TYPES_BY_EXTENSION`), safe RFC 5987 `Content-Disposition`, and `Cache-Control: private, no-store`.
  - `DELETE /documents/{document_id}` deletes vectors and lexical chunks first, removes the DB record, and then deletes the backing storage object via `storage.delete`.

---

## 2. Configuration Requirements

Exact environment variable names expected by `Settings` (`backend/app/core/config.py` lines 98–106 & `get_storage()` in `backend/app/services/storage.py`):

| Variable | Expected Value / Purpose | Notes |
| :--- | :--- | :--- |
| `STORAGE_PROVIDER` | `local` (default) or `s3` | Case-insensitive, whitespace trimmed |
| `STORAGE_DIR` | `data/uploads` (default) | Used only when `STORAGE_PROVIDER=local` |
| `STORAGE_BUCKET` | Private B2 bucket name | Required for `s3` |
| `STORAGE_ENDPOINT_URL` | `https://s3.<region>.backblazeb2.com` | Bare host auto-upgraded to `https://`; trailing `/` removed |
| `STORAGE_REGION` | B2 region (e.g., `us-west-004`) | Auto-inferred from `s3.<region>.backblazeb2.com` if omitted |
| `STORAGE_ACCESS_KEY_ID` | Backblaze B2 Application Key ID | **Exact name is `STORAGE_ACCESS_KEY_ID`** (not `STORAGE_ACCESS_KEY`) |
| `STORAGE_SECRET_ACCESS_KEY` | Backblaze B2 Application Key secret | **Exact name is `STORAGE_SECRET_ACCESS_KEY`** (not `STORAGE_SECRET_KEY`) |
| `STORAGE_TIMEOUT_SECONDS` | `30.0` (default, range `1..300`) | Controls B2 connect (`min(10, timeout)`) and read timeout |
| `MAX_UPLOAD_BYTES` | `10485760` (10 MiB default) | Enforced cleanly (`413 FILE_TOO_LARGE`) |

**Backblaze B2 client settings (`S3Storage._build_client()`):**
- Signature version: `s3v4`
- Addressing style: `path` when `STORAGE_ENDPOINT_URL` is configured (`auto` otherwise)
- Checksums: `request_checksum_calculation="when_required"`, `response_checksum_validation="when_required"` (required because newer `botocore` adds `x-amz-checksum-crc32` by default, which B2 rejects)
- TLS: `https://` verified by `botocore` by default

---

## 3. Dependency Status

- **Installed in `backend/.venv`:**
  - `boto3 == 1.43.123`
  - `botocore == 1.43.123`
  - `s3transfer == 0.19.3`
- **Requirements files (`backend/requirements.txt`, `backend/requirements-s3.txt`):**
  - `requirements.txt` pins `boto3>=1.36`.
  - `requirements-s3.txt` previously specified `boto3>=1.34` and was updated to `boto3>=1.36` for consistency.

---

## 4. Issues Discovered

1. **Missing S3 Connect/Read Timeouts & Bounded Retries:** `botocore.config.Config` previously used default `60s` timeouts and `5` retries with no `STORAGE_TIMEOUT_SECONDS` option.
2. **Missing Endpoint Validation & B2 Region Auto-Inference:** Invalid schemes/hostnames (e.g. `ftp://...` or empty netloc) passed `_normalize_endpoint` unvalidated, and omitting `STORAGE_REGION` with a B2 endpoint left `region_name` unset (causing `botocore` to default to `us-east-1` instead of the B2 cluster region).
3. **Missing B2 Credential Guard on `_build_client()`:** Leaving both `STORAGE_ACCESS_KEY_ID` and `STORAGE_SECRET_ACCESS_KEY` empty with a `backblazeb2.com` endpoint fell through to `boto3` instead of failing cleanly with `501 SERVICE_NOT_CONFIGURED`.
4. **`ContentType`, Safe `Metadata`, Multipart Upload, and Stream Cleanup Gaps:**
   - `S3Storage.save` previously sent only `Bucket`, `Key`, and `Body` (without `ContentType`, safe ASCII `Metadata`, or multipart `upload_fileobj` support for objects `>= 16 MiB`).
   - `S3Storage.read` did not explicitly close the S3 `StreamingBody` in `finally`.
5. **Opaque S3 Error Handling & Missing Paste-Prefix Stripping:**
   - `S3Storage._call` swallowed all exceptions into an identical generic `StorageError()` without server-side safe diagnostics or safe error categorization (`NoSuchBucket`, `AccessDenied`/403, timeouts).
   - `_strip_storage_option` in `config.py` did not strip accidentally pasted `STORAGE_*=` prefixes or trailing slashes on `STORAGE_ENDPOINT_URL`.
6. **Extension Media-Type Map Duplication:** `DOWNLOAD_MEDIA_TYPES` in `documents.py` duplicated MIME mappings instead of sharing a single canonical table with storage.

---

## 5. Fixes Implemented

1. **Configuration & Paste Hardening (`backend/app/core/config.py`, `backend/requirements-s3.txt`):**
   - Added `storage_timeout_seconds` (`Field(default=30.0, ge=1, le=300)`), updated `_strip_storage_option` using `ValidationInfo` to strip pasted `STORAGE_*=` prefixes and trailing `/` on `storage_endpoint_url`, and aligned `requirements-s3.txt` to `boto3>=1.36`.
2. **S3 / Backblaze B2 Adapter Hardening (`backend/app/services/storage.py`):**
   - Validated HTTP/HTTPS endpoint URLs (`urlsplit`) in `_normalize_endpoint`, throwing `501 SERVICE_NOT_CONFIGURED` on invalid URLs.
   - Added `_infer_b2_region` to infer `<region>` from `s3.<region>.backblazeb2.com` when `STORAGE_REGION` is blank, and guarded empty credentials on `backblazeb2.com` endpoints in `_build_client()`.
   - Added explicit `connect_timeout`, `read_timeout`, and bounded `retries={"max_attempts": 2, "mode": "standard"}` to `botocore.config.Config`.
   - Shared canonical `MEDIA_TYPES_BY_EXTENSION` + `resolve_media_type()`, added optional `content_type` parameter to `Storage.save` / `LocalStorage.save` / `S3Storage.save` / `UnconfiguredStorage.save`, attached `ContentType` and non-PII `Metadata={"tenant_id": ..., "document_id": ...}`, added `upload_fileobj` multipart path (`>= 16 MiB` threshold, `8 MiB` chunk size), and guaranteed `StreamingBody.close()` in `S3Storage.read()`.
   - Added `_map_storage_error` + `_extract_s3_error` returning specific safe `503 StorageError` messages while logging only method, exception type, S3 error code, and HTTP status (never credentials, keys, bucket names, or endpoints).
3. **API & Service Integration (`backend/app/api/v1/documents.py`, `backend/app/services/document_service.py`):**
   - Reused `MEDIA_TYPES_BY_EXTENSION` for `DOWNLOAD_MEDIA_TYPES` in `documents.py` and forwarded `content_type` into `self.storage.save(...)` inside `DocumentService._store_file`.

---

## 6. Files Modified (Local Working Tree Only — Uncommitted)

- `backend/requirements-s3.txt`
- `backend/app/core/config.py`
- `backend/app/services/storage.py`
- `backend/app/services/document_service.py`
- `backend/app/api/v1/documents.py`
- `backend/tests/test_storage.py`
- `docs/SECURERAG_BACKBLAZE_STORAGE_AUDIT.md` (this report)

---

## 7. Actual Test Results

Executed inside `C:\Users\vishv\securerag\backend` using `.venv\Scripts\`:

1. **`ruff check app tests`**
   - Result: `All checks passed!` (exit code `0`).
2. **`pytest tests/test_storage.py tests/test_documents.py tests/test_config.py -q`**
   - Result: `73 passed, 1 warning in 10.41s` (exit code `0`, zero failures, zero skips).
   - Warning note: standard local Qdrant payload index `UserWarning` in existing `test_upload_read_and_delete_use_local_storage`.
   - Verified scenarios (using local `tmp_path` + mocked S3 client, real `boto3`/`botocore` config checks, never touching production objects):
     1. S3 client initialization (`https://`, B2 region inference, path-style, `s3v4`, timeouts, retries, checksum disabling, `STORAGE_*` paste normalization).
     2. Missing/partial credentials (`STORAGE_BUCKET`, single key/secret, B2 endpoint missing keys -> `501`).
     3. Invalid endpoint rejection (`ftp://`, `https://`, malformed host -> `501`).
     4. Private upload (`put_object` without public `ACL`/grants).
     5. Download (`get_object` with verified `StreamingBody.close()`).
     6. Byte-identical roundtrip (arbitrary binary PDF payload `b"%PDF-1.4\n\x00\xff..."`).
     7. Content-Type preservation (`application/pdf`, `text/plain; charset=utf-8`).
     8. Safe ASCII `Metadata` (`tenant_id`, `document_id`).
     9. Deletion & missing-object idempotency.
     10. Operational error classification (`NoSuchBucket`, `AccessDenied` 403, `TimeoutError`) with zero credential/endpoint leakage.
     11. Large file multipart path (`> 16 MiB` via `upload_fileobj`) and `413 FILE_TOO_LARGE` guard.
     12. Full `DocumentService` + FastAPI API upload → S3 object verify → HTTP `/documents/{id}/download` → HTTP `DELETE /documents/{id}` integration.

---

## 8. Live Connectivity Status

**LIVE BACKBLAZE B2 CONNECTIVITY NOT VERIFIED FROM THIS ENVIRONMENT.**

- No `STORAGE_*` variables exist in the local OS environment or `backend/.env*` files, and `render` CLI is not installed (`render.yaml` also leaves `STORAGE_PROVIDER=local` unless overridden in the Render dashboard).
- Per safety instructions, no fabricated live B2 result is claimed and no production objects or settings were altered.

---

## 9. Manual Dashboard Actions Required

1. **Backblaze B2 Console (`https://secure.backblaze.com`):**
   - Verify your target bucket exists, is set to **Private** (`Files in Bucket are: Private`), and copy the exact **Endpoint** (e.g., `s3.us-west-004.backblazeb2.com`) and **Region** (`us-west-004`).
   - Verify the **Application Key** (`keyID` + `applicationKey`) is scoped to that bucket and has read/write/delete permissions (`listBuckets`, `readFiles`, `writeFiles`, `deleteFiles`).
2. **Render Dashboard (`https://dashboard.render.com`):**
   - Check the backend service **Environment** variables:
     - Note whether production intentionally keeps `STORAGE_PROVIDER=local` (ephemeral free-tier demo) or enables B2 with:
       - `STORAGE_PROVIDER=s3`
       - `STORAGE_BUCKET=<bucket-name>`
       - `STORAGE_ENDPOINT_URL=https://s3.<region>.backblazeb2.com`
       - `STORAGE_REGION=<region>`
       - `STORAGE_ACCESS_KEY_ID=<b2-key-id>` *(verify exact name!)*
       - `STORAGE_SECRET_ACCESS_KEY=<b2-application-key>` *(verify exact name!)*
       - `STORAGE_TIMEOUT_SECONDS=30` (optional once updated code is deployed)
   - Never use `STORAGE_ACCESS_KEY` or `STORAGE_SECRET_KEY` — the application strictly reads `STORAGE_ACCESS_KEY_ID` and `STORAGE_SECRET_ACCESS_KEY`.
3. **Optional Isolated Live QA Verification (when credentials are supplied securely and deploy/run is approved):**
   - Verify `S3Storage(...).save/exists/read/delete` using a uniquely prefixed isolated QA object key (`qa_check/...`) and delete only that QA key after verifying exact byte equality, without touching any existing production objects.

---

## 10. Remaining Blockers

1. **No Local Backblaze B2 Credentials or Render Dashboard Session:** Live bucket existence, key authentication, CORS/bucket ACLs, and actual B2 `PutObject`/`GetObject`/`DeleteObject` roundtrip cannot be executed from this workstation.
2. **Changes Uncommitted / Undeployed:** Per Step 4 rules, all local storage hardening fixes remain in the local working tree until approved for commit, push, and deployment.
