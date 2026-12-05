# Local Recovery Report — SecureRAG

Date: 2026-11-24
Branch: `testing`
HEAD: `4b264f1 fix(ui): personalize dashboard greeting with authenticated user name`
Working tree: **dirty, intentionally preserved** (no commits, resets, cleans, or file discards performed)

This report records the state found at the start of the recovery session so the
uncommitted work can be reviewed, continued, or rolled back deliberately. It
contains file names and purposes only — **no secret values**.

## 1. Preservation policy applied

- Every modified tracked file and every untracked path was treated as prior
  work to preserve.
- No `git reset`, `git checkout --`, `git clean`, `git stash`, or branch
  operation was run.
- No file was deleted or overwritten wholesale; changes in this session are
  additive or targeted edits.
- No commit, push, deployment, production database change, Qdrant collection
  deletion, or paid-service activation was performed.

## 2. Git state observed

`git status --porcelain` reports **40 modified tracked files** and untracked
content under 11 top-level paths. (The hand-off note mentioned 43 modified
files; the repository itself currently reports 40. Nothing was changed to
reconcile that difference.)

### Modified tracked files (40)

Backend (6):

| File | Local change |
|---|---|
| `backend/app/api/v1/documents.py` | Adds `GET /documents/{id}/download` (exact bytes, safe `Content-Disposition`, no-store cache) and `GET /documents/{id}/permissions`. |
| `backend/app/core/exceptions.py` | Makes 422 validation details JSON-safe (exception objects in pydantic `ctx` previously produced a 500). |
| `backend/app/services/document_service.py` | Implements `download_document` (tenant + permission check, audit `DOCUMENT_DOWNLOAD`, commit) and `get_permissions`. |
| `backend/tests/test_documents.py` | Tests for download/permissions behavior. |
| `backend/tests/test_ingestion_api.py` | Tests for storage/download/tenant paths. |
| `backend/tests/test_rbac.py` | RBAC coverage for the new document endpoints. |

Frontend and tooling (34):

| Area | Files | Local change |
|---|---|---|
| API client | `src/lib/api/client.ts` | Sends the active organization as an `X-Tenant-Id` hint from persisted UI state; still relies on cookies. |
| API modules | `src/lib/api/documents.ts` | Real upload/download/permissions wiring; removes mock-only behavior in live mode. |
| Data layer | `src/lib/queries.ts`, `src/lib/types.ts` | Types/hooks for download, permissions and real API payloads. |
| Documents UI | `src/app/app/documents/page.tsx`, `src/app/app/documents/[id]/page.tsx`, `src/components/documents/*` | Detail page uses real data, permission editor loads current grants, table/download actions, archive/delete flows. |
| Auth pages | `src/app/(auth)/login/page.tsx`, `src/app/(auth)/signup/page.tsx` | Live auth wiring and error handling. |
| Layout | `src/components/layout/*`, `src/components/ui/sidebar.tsx` | Organization switcher, notifications, header/sidebar cleanup. |
| Settings/usage | `src/app/app/settings/*`, `src/app/app/usage/page.tsx`, `src/components/settings/security-overview.tsx` | Remove placeholder data paths; use live settings/usage where available. |
| Security UI | `src/components/security/*`, `src/app/app/audit-logs/page.tsx`, `src/components/users/invite-user-dialog.tsx` | Permission matrix/audit table driven by API data; CSV export. |
| Dashboard | `src/app/app/dashboard/page.tsx`, `src/components/dashboard/*` | Live metrics and honest empty states. |
| API keys | `src/app/app/api-keys/page.tsx` | Real list/revoke wiring. |
| Mocks | `src/lib/mock/audit.ts`, `src/lib/mock/settings.ts`, `src/lib/mock/utils.ts` | Compatibility updates for the above. |
| Tooling | `eslint.config.mjs`, `next.config.ts`, `tsconfig.json` | Lint ignores for the isolated QA harness; build/type config adjustments. |

### Untracked paths (preserved)

| Path | Purpose |
|---|---|
| `.agents/skills/neon/`, `.agents/skills/neon-postgres/` | Local agent skills/references for Neon. |
| `.vercelignore` | Vercel ignore rules. |
| `backend/qa_db_inspect.py`, `backend/qa_init_db.py`, `backend/qa_inspect.py` | Local QA database helpers. |
| `docs/MIGRATION_REVIEW.md` | Alembic migration review; records that schema `0002` was applied to Neon. |
| `docs/VERCEL_DEPLOYMENT.md` | Vercel deployment notes. |
| `qa/` | Isolated Playwright harness (`qa/package.json`, `qa/playwright.config.ts`, `qa/tests/local/*`, `qa/tests/prod/*`, helpers) plus local `node_modules`, reports, results, logs, and test fixtures. |
| `skills-lock.json` | Lockfile for local skills. |
| `src/lib/download.ts` | Browser blob/CSV download helpers with CSV formula-injection protection. |
| `src/lib/validators/settings-general.ts` (+ test) | Zod schema and unit test for the General settings form. |

`qa/node_modules/`, `qa/report/`, `qa/results/`, and `qa/tmp/` are local
artifacts and are not application source. They were left untouched.

## 3. Sensitive files present (names only)

The following files exist locally and were **not read into any report or
output**:

- root `.env` / `.env.local` style files
- `backend/.env`
- `backend/.env.example` (template only)
- `qa/tmp/*` logs and report data (may contain test-session data)

Known secret-bearing variable names include `JWT_SECRET_KEY`,
`DATABASE_URL`, `QDRANT_API_KEY`, `LLM_API_KEY`, `STORAGE_ACCESS_KEY_ID`, and
`STORAGE_SECRET_ACCESS_KEY`. No values are reproduced here.

## 4. Baseline verification before new changes

Run from the existing local environment on 2026-11-24:

| Check | Command | Result |
|---|---|---|
| Backend lint | `python -m ruff check app tests` | pass |
| Backend tests | `python -m pytest -q` | **429 passed**, 1 third-party Qdrant warning, 372 s |
| Frontend typecheck | `npm run typecheck` | pass |
| Frontend lint | `npm run lint` | pass |
| Frontend unit tests | `npm test` | **13 passed** (5 files) |

This establishes that the preserved working tree is coherent before the
recovery fixes below.

## 5. Prior local fixes confirmed in code

- **Document download**: server reads stored bytes through the configured
  storage adapter, checks tenant membership and document permissions, writes a
  `DOCUMENT_DOWNLOAD` audit event, and returns `Cache-Control: private,
  no-store`. The download filename uses an ASCII fallback plus RFC 5987
  `filename*` encoding, so user-controlled names cannot inject headers.
- **Document permissions read**: `GET /documents/{id}/permissions` reconstructs
  the current scope/targets and hides documents the caller cannot view (404,
  not 403, to avoid existence leaks).
- **JSON-safe validation errors**: pydantic errors whose `ctx` contains an
  exception are stringified before serialization, so custom validators return
  the intended 422 instead of a 500.
- **Frontend live wiring**: documents, permissions, audit export, settings and
  API-key pages use the API client rather than placeholder data in live mode.

## 6. Open issues found during inspection

These are the items this session will address (or explicitly report as
blocked):

1. `backend/requirements.txt` does not include `boto3`, while
   `requirements-s3.txt` does. A Render build using only `requirements.txt`
   cannot construct the S3/B2 adapter.
2. `S3Storage` passes the configured endpoint through unchanged and lets
   botocore apply its default flexible checksums. Backblaze B2 needs a
   scheme-qualified endpoint, SigV4, and checksum behavior compatible with
   S3-compatible providers.
3. Qdrant collection creation does not create payload indexes for
   `tenant_id`, `collection_id`, or `document_id`; filtered queries on large
   collections can degrade and server-side filtering is central to tenancy.
4. DOCX extraction reads only `document.paragraphs`, so table-only documents
   produce no text and cannot be indexed.
5. Several services call `uuid.UUID(...)` on client-supplied values without a
   guard, turning malformed IDs into 500s instead of 404/422.
6. The UI store falls back to a hardcoded `org_acme` tenant, which can send a
   stale/foreign tenant hint.
7. The frontend never sends `Authorization: Bearer`, even though the backend
   returns and accepts access tokens; cookie-only operation is fragile in
   cross-site or cookie-restricted browsers.
8. No live end-to-end run has yet been evidenced against real Postgres,
   Qdrant, storage, and LLM services. Local QA has one prior Playwright failure
   (`document detail archive then delete`) caused by the frontend dev server
   resetting the connection, not by an asserted product defect.

## 7. Constraints for the continuation

- Keep embedding dimension `384` and Qdrant distance `COSINE`.
- Keep the shared Qdrant collection model with a mandatory server-built
  `tenant_id` filter; never trust a client-supplied tenant.
- Do not delete or recreate existing Qdrant collections or vectors.
- Do not enable paid services or expose credentials.
- Stop and request approval before any destructive operation.
