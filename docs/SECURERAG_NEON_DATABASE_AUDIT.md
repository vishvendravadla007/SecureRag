# SecureRAG Step 3 — Neon PostgreSQL Database Audit Report

**Workspace:** `C:\Users\vishv\securerag` (branch `testing`)  
**Production Backend:** `https://securerag-3sxo.onrender.com`  
**Scope:** Step 3 ONLY (SQLAlchemy configuration, ORM models, tenant isolation, Alembic migration chain, migration `0003_password_reset.py` safety review, isolated local database tests, and read-only production assessment). No production writes, schema changes, commits, pushes, or deployments were performed.

---

## 1. Database Architecture

- **Async Engine & Pooling (`backend/app/db/database.py`):**
  - `create_engine_and_factory()` builds `AsyncEngine` and `async_sessionmaker[AsyncSession]` (`expire_on_commit=False`).
  - **PostgreSQL / Neon path:** Uses `AsyncAdaptedQueuePool` with `pool_pre_ping=True`, validating pooled connections before reuse after Neon serverless idle suspends.
  - **SQLite path (local/tests):** Uses `StaticPool` (`check_same_thread=False`) for `:memory:` and `NullPool` (`timeout=30`, WAL journal mode) for file-backed SQLite, with `PRAGMA foreign_keys=ON` and `PRAGMA busy_timeout=5000` scoped strictly to SQLite engines.
- **Connection URL Normalization (`backend/app/core/config.py`):**
  - `Settings._normalize_database_url` strips accidental quotes/whitespace and pasted `DATABASE_URL=` prefixes, converts `postgres://` and `postgresql://` to `postgresql+asyncpg://`, maps `sslmode` to `ssl`, drops `channel_binding`, and automatically sets `prepared_statement_cache_size=0` when `-pooler` is present in the hostname (required for Neon PgBouncer transaction pooling).
- **ORM Schema & Tenant Isolation (`backend/app/models/`, `backend/app/core/dependencies.py`, `backend/app/repositories/`):**
  - 12 ORM tables inheriting `Base`, `UUIDPk` (portable `Uuid` PK), and `TimestampMixin` / `CreatedAtMixin`:
    - `tenants`, `users`, `memberships`, `collections`, `documents`, `document_permissions`, `document_chunks`, `conversations`, `messages`, `api_keys`, `audit_logs`, `tenant_settings`.
  - **Tenant isolation:** Derived strictly server-side from verified `Membership` rows (`get_current_membership` -> `get_current_tenant` in `backend/app/core/dependencies.py`). Repositories (`TenantRepository`, `UserRepository`, `CollectionRepository`, `DocumentRepository`, `AuditRepository`, `ConversationRepository`, `ApiKeyRepository`, `SettingsRepository`) scope every tenant-owned query by `tenant_id` and enforce visibility via `DocumentPermission` / `Document.created_by`.
  - **Lexical full-text storage (`backend/app/services/rag/lexical.py`):** Canonical chunks are persisted in `document_chunks`; PostgreSQL uses the migration-created GIN expression index `to_tsvector('simple', text)`, while SQLite maintains a transactional `document_chunks_fts` FTS5 mirror at runtime.
- **Alembic Environment (`backend/alembic.ini`, `backend/app/db/migrations/env.py`):**
  - Uses async Alembic (`async_engine_from_config` with `NullPool`), reads `get_settings().database_url`, imports `app.models` so `Base.metadata` is complete, and enables `render_as_batch=True` for cross-dialect SQLite/PostgreSQL compatibility.

---

## 2. Local Database Status

- **Environment state:** No OS `DATABASE_URL` variable is set, local `backend/.env` targets SQLite (`uses_neon=False`, `uses_sqlite=True`), and `neonctl`, `psql`, and `render` CLIs are not installed locally.
- **Isolated local verification:** Running `alembic upgrade head` against an isolated ephemeral SQLite file initializes `alembic_version` at `0003 (head)` and all 12 ORM tables. Downgrade (`0003 -> 0002 -> base`) and re-upgrade (`head`) succeed cleanly.

---

## 3. Production Database Status

- **Read-only Render probes (`2026-12-05`):**
  - `GET https://securerag-3sxo.onrender.com/health/ready` returned HTTP `503 {"status":"degraded","checks":{"database":"ok","redis":"disabled","qdrant":"error"}}`. Because `/health/ready` runs `SELECT 1` (`backend/app/main.py`), `"database": "ok"` confirms active Render-to-Neon PostgreSQL connectivity, **not** that migration `0003` has been applied.
  - `GET https://securerag-3sxo.onrender.com/openapi.json` returned HTTP `200` and already exposes `"/api/v1/auth/forgot-password"` and `"/api/v1/auth/reset-password"`, showing the deployed Render codebase already includes the `User.password_reset_token_hash` / `User.password_reset_expires_at` model fields.
- **Historical Neon record (`docs/MIGRATION_REVIEW.md`):** Records that on `2026-11-04`, revisions `0001` and `0002` were applied on Neon database `neondb` (non-secret metadata in `.neon` lists `orgId`, `projectId`, `branch`), reaching `alembic_version.version_num = 0002` with 13 tables (`alembic_version` + 12 app tables, missing `0003` which was created the same day), 21 FKs, and GIN index `ix_document_chunks_tsv`.
- **Direct Neon verification status:** **UNVERIFIED DIRECTLY IN STEP 3.** Production Neon credentials and CLI/dashboard access are unavailable locally, so live `alembic_version` and `users` columns could not be queried directly without manual operator inspection.

---

## 4. Current Migration Revision

- **Repository Alembic head (`alembic heads`):** `0003 (head)` (single linear chain, zero branch conflicts):
  - `<base> -> 0001 (initial schema)` (`2026-09-30`)
  - `0001 -> 0002 (document_chunks lexical storage)` (`2026-10-03`)
  - `0002 -> 0003 (password reset token storage on users)` (`2026-11-04`)
- **Last recorded Neon revision (`docs/MIGRATION_REVIEW.md`):** `0002` (requires live manual check to confirm whether `0003` was later applied).

---

## 5. Pending Migrations

- **Only candidate pending migration:** `backend/app/db/migrations/versions/0003_password_reset.py` (Revision `0003`, down_revision `0002`).
- No newer migration files exist beyond `0003`.

---

## 6. Migration Safety Review (`0003_password_reset.py`)

Inspected directly (`backend/app/db/migrations/versions/0003_password_reset.py`) and verified via offline PostgreSQL DDL generation (`alembic upgrade 0002:0003 --sql` and `alembic downgrade 0003:0002 --sql`):

- **Generated PostgreSQL Upgrade DDL:**
  ```sql
  BEGIN;
  ALTER TABLE users ADD COLUMN password_reset_token_hash VARCHAR(128);
  ALTER TABLE users ADD COLUMN password_reset_expires_at TIMESTAMP WITH TIME ZONE;
  CREATE INDEX ix_users_password_reset_token_hash ON users (password_reset_token_hash);
  UPDATE alembic_version SET version_num='0003' WHERE alembic_version.version_num = '0002';
  COMMIT;
  ```
- **Tables created:** None.
- **Columns added on `users`:**
  - `password_reset_token_hash VARCHAR(128)` (`nullable=True`)
  - `password_reset_expires_at TIMESTAMP WITH TIME ZONE` (`nullable=True`)
- **Indexes created:** `ix_users_password_reset_token_hash` (non-unique B-tree index on `users (password_reset_token_hash)`).
- **Constraints added:** None.
- **Impact on existing data:** Non-destructive and additive only. Both columns default to `NULL` with no table rewrite or backfill needed in PostgreSQL 11+, preserving all existing `users` rows, password hashes, and memberships.
- **Reversibility & Atomicity:** Wrapped in transactional DDL (`BEGIN; ... COMMIT;`) and cleanly reversible via `alembic downgrade 0003:0002` (`DROP INDEX`, `DROP COLUMN password_reset_expires_at`, `DROP COLUMN password_reset_token_hash`).
- **Operational note:** Because `CREATE INDEX` is non-concurrent, it holds a brief `SHARE` lock on `users` while indexing (negligible for typical `users` row counts). Alembic DDL migrations should be run against the **direct (non-`-pooler`)** Neon endpoint.

---

## 7. Test Results

All tests ran strictly against isolated `:memory:` and `tmp_path` databases (zero production writes):

1. **`ruff check app tests`**
   - Result: `All checks passed!` (exit code `0`).
2. **`pytest tests/test_database.py tests/test_auth.py tests/test_config.py tests/test_health.py tests/test_tenant_isolation.py tests/test_sql_lexical_index.py tests/test_documents.py -q`**
   - Result: `98 passed in 34.59s` (exit code `0`, zero failures, zero skips).
   - Verified coverage includes:
     - Engine setup, SQLite-only FK/WAL hooks, and PostgreSQL/Neon `-pooler` `DATABASE_URL` normalization (`test_config.py`, `test_database.py`).
     - Schema creation for all 12 ORM tables plus `users.password_reset_*` columns/index (`test_database.py`).
     - User, Tenant, Membership, Collection, Document metadata, DocumentPermission, DocumentChunk, Conversation/Message (`selectinload` & delete-orphan), ApiKey, AuditLog, and TenantSettings relationships, `UniqueConstraint` & `ForeignKey` `IntegrityError` enforcement, `Collection` `ON DELETE SET NULL`, and `Tenant` `ON DELETE CASCADE` (`test_database.py`).
     - End-to-end forgot-password & single-use/expiring reset-password flows storing SHA-256 hashes only (`test_auth.py`).
     - Alembic `upgrade head`, `current`, `downgrade 0002`, re-`upgrade head`, and PostgreSQL `0002:0003 --sql` offline DDL (`test_database.py`).
3. **Standalone Alembic schema comparison (`alembic check` on isolated `0003`-migrated SQLite DB):**
   - Detected zero missing tables, columns, or foreign keys; flagged one minor autogenerate index-vs-constraint difference on `document_chunks.chunk_id` (see Issue #3 below).

---

## 8. Issues Discovered

1. **Production `0003` Status Unverified Against Live Reset Routes:** Render `/health/ready` reports `"database": "ok"` solely via `SELECT 1`, while live `/openapi.json` already exposes `/auth/forgot-password` and `/auth/reset-password`. Any mismatch between deployed `User` ORM columns and Neon's `users` table (if `0003` was not applied after `2026-11-04`) would cause `UndefinedColumnError` on ORM `User` queries.
2. **No Automated Pre-Deploy Migration Execution (`render.yaml`, `docs/DEPLOYMENT.md`):** Render's `buildCommand` (`pip install -r requirements.txt`) and `startCommand` (`uvicorn app.main:app --host 0.0.0.0 --port $PORT`) do not run `alembic upgrade head`, making schema updates manual and prone to drift.
3. **Minor `alembic check` Drift on `document_chunks.chunk_id`:** `0002_document_chunks.py` created unique index `ix_document_chunks_chunk_id`, whereas `DocumentChunk.chunk_id` in `backend/app/models/document.py` declares `unique=True` without `index=True`. Uniqueness is enforced in PostgreSQL either way, so runtime behavior is unaffected, though `alembic check` reports a cosmetic index/constraint difference.
4. **No Standalone Index on `document_chunks.document_id` (Non-Blocking):** `DocumentChunk` defines composite `(tenant_id, document_id)` and `(tenant_id, collection_id)` indexes without a standalone `document_id` index for `ON DELETE CASCADE` sweeps at high row counts.
5. **Previous Database/Migration/Reset Test Gap (Fixed Locally):** `backend/tests/test_database.py` previously lacked model/cascade/Alembic coverage and `backend/tests/test_auth.py` lacked `/auth/forgot-password` & `/auth/reset-password` tests; both have now been added locally and verified passing.

---

## 9. Recommended Fixes

1. Verify Neon's live `alembic_version` and `users` schema read-only first using the SQL queries in Section 10.
2. If `alembic_version.version_num` is still `0002`, apply `alembic upgrade head` once approved using Neon's **direct (non-`-pooler`)** connection string.
3. Keep database migrations explicitly gated before deploying future schema-changing releases (or configure an approved Render `preDeployCommand` with a direct non-`-pooler` connection URL).
4. Optional future hygiene (requires approval if touching production migrations): align `DocumentChunk.chunk_id` (`index=True` vs explicit unique constraint naming) and consider adding a standalone `ix_document_chunks_document_id` index if chunk volume scales substantially.

---

## 10. Manual Actions Required (Read-Only Checks First)

Run these **read-only** queries in the **Neon SQL Editor** (`https://console.neon.tech`, project `securerag`, branch `main`, database `neondb`) to confirm live schema status without modifying any data:

```sql
-- 1. Check current Alembic revision (expect '0003'; if '0002', migration 0003 is pending)
SELECT version_num FROM alembic_version;

-- 2. List all tables in public schema (expect all 13 tables including alembic_version)
SELECT table_name
FROM information_schema.tables
WHERE table_schema = 'public'
ORDER BY table_name;

-- 3. Check whether 0003 columns exist on users
SELECT column_name, data_type, is_nullable
FROM information_schema.columns
WHERE table_schema = 'public'
  AND table_name = 'users'
  AND column_name IN ('password_reset_token_hash', 'password_reset_expires_at');

-- 4. Check indexes on users and document_chunks (including GIN FTS index)
SELECT tablename, indexname, indexdef
FROM pg_indexes
WHERE schemaname = 'public'
  AND tablename IN ('users', 'document_chunks')
ORDER BY tablename, indexname;

-- 5. Verify foreign key constraints exist across tables (expect 21 FKs)
SELECT conname, conrelid::regclass AS table_name, pg_get_constraintdef(oid) AS definition
FROM pg_constraint
WHERE contype = 'f'
  AND connamespace = 'public'::regnamespace
ORDER BY conrelid::regclass::text, conname;
```

**If query #1 reports `0002` and you approve executing `0003`:**
Run locally from `C:\Users\vishv\securerag\backend` using Neon's **direct (non-`-pooler`)** connection string (never paste credentials into tracked files):

```powershell
cd C:\Users\vishv\securerag\backend
$env:DATABASE_URL = "<NEON_DIRECT_NON_POOLER_POSTGRESQL_URL>"
.venv\Scripts\alembic.exe upgrade head
.venv\Scripts\alembic.exe current
Remove-Item Env:DATABASE_URL
```
