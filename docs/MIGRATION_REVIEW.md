# Alembic Migration Review — SecureRAG

Status: **executed on Neon on 2026-11-04 — verified**

Target: Neon PostgreSQL project `securerag` (`rapid-wind-12879558`), branch `main`, database `neondb`
Reviewed at commit: `3b4eb97`
Review method: source inspection + offline PostgreSQL DDL generation (`alembic upgrade head --sql`)
Database changes made: **schema applied (empty database, no data existed)**

## Execution record (2026-11-04)

- Applied the exact Alembic offline PostgreSQL DDL in **one transaction** through the Neon integration.
- Statements: 41 total — 13 `CREATE TABLE`, 26 `CREATE INDEX` (including the GIN FTS index), 1 `alembic_version` insert, 1 update.
- Pre-check: `public` schema had 0 tables.
- Post-check (all verified):
  - 13 tables: `alembic_version`, `api_keys`, `audit_logs`, `collections`, `conversations`, `document_chunks`, `document_permissions`, `documents`, `memberships`, `messages`, `tenant_settings`, `tenants`, `users`
  - `alembic_version.version_num = 0002`
  - `ix_document_chunks_tsv` GIN index present
  - 21 foreign-key constraints
- No application data was created, modified, or deleted.
- Render `/health/ready` still reported `database: error` at the time of execution; that is a separate Render-to-Neon connection issue, not a schema issue.

## 1. Current Neon state

| Check | Result |
|---|---|
| Application tables in `public` | 0 |
| `alembic_version` table | absent |
| Existing schema objects | `public.show_db_tree()` function only (pre-existing) |
| Migration conflicts | none |
| Extensions required by this migration | none (`to_tsvector` is built in) |

## 2. Revision chain

```
<base> -> 0001 (initial schema) -> 0002 (document_chunks lexical storage) [head]
```

- Linear chain; no branches or merge revisions.
- `alembic heads` reports exactly one head: `0002`.
- `alembic upgrade head` will create `alembic_version` plus 12 application tables = **13 tables**.

## 3. Objects created

### Revision 0001 — 11 tables

| Table | Primary key | Notable constraints / indexes |
|---|---|---|
| `tenants` | `id` UUID | unique `slug` |
| `users` | `id` UUID | unique `email` |
| `api_keys` | `id` UUID | unique `key_hash`; `tenant_id` index; FK `tenant_id -> tenants` CASCADE; FK `created_by -> users` SET NULL |
| `audit_logs` | `id` UUID | FKs `tenant_id -> tenants` CASCADE (nullable), `user_id -> users` SET NULL (nullable); indexes on `tenant_id`, `user_id`, `(tenant_id, action)`, `(tenant_id, created_at)` |
| `collections` | `id` UUID | FK `tenant_id -> tenants` CASCADE; FK `created_by -> users` SET NULL; `tenant_id` index |
| `memberships` | `id` UUID | FKs `tenant_id`, `user_id` CASCADE; unique `(tenant_id, user_id)`; indexes on both FKs |
| `tenant_settings` | `id` UUID | FK `tenant_id -> tenants` CASCADE; unique `(tenant_id, section)`; `tenant_id` index |
| `conversations` | `id` UUID | FKs `tenant_id`, `user_id` CASCADE; FK `collection_id -> collections` SET NULL; indexes on `tenant_id`, `user_id`, `(tenant_id, user_id)` |
| `documents` | `id` UUID | FKs `tenant_id` CASCADE, `collection_id` SET NULL, `created_by` SET NULL; indexes on `status`, `tenant_id`, `(tenant_id, collection_id)`, `(tenant_id, status)` |
| `document_permissions` | `id` UUID | FKs `document_id` CASCADE, `user_id` CASCADE; unique `(document_id, user_id, role)`; `document_id` index |
| `messages` | `id` UUID | FK `conversation_id -> conversations` CASCADE; `conversation_id` index |

### Revision 0002 — 1 table

`document_chunks`:

- FKs: `tenant_id -> tenants` CASCADE, `document_id -> documents` CASCADE, `collection_id -> collections` SET NULL.
- Unique `chunk_id`.
- Indexes: `tenant_id`, `(tenant_id, collection_id)`, `(tenant_id, document_id)`.
- PostgreSQL-only GIN expression index:
  `CREATE INDEX ix_document_chunks_tsv ON document_chunks USING GIN (to_tsvector('simple', text));`
- SQLite test/dev path skips the GIN index; the application maintains an FTS5 mirror table instead.

## 4. Ordering and safety

- Order is correct: parent tables (`tenants`, `users`) are created before dependent tables; `documents` before `document_chunks`; `conversations` before `messages`.
- All upgrade operations are `CREATE TABLE` / `CREATE INDEX`; there is no data backfill, no `ALTER` of existing data, and no destructive statement.
- PostgreSQL runs transactional DDL; a mid-migration failure should roll back cleanly on an empty database.
- `0002` guards its PostgreSQL-specific GIN index with a dialect check, so the same revision remains usable on SQLite.
- `0001` uses `batch_alter_table` only to create indexes. On PostgreSQL this emits ordinary `CREATE INDEX` statements, not table rebuilds.
- No extensions need to be installed before running the migration.

## 5. Findings

### Blocking

None.

### Worth fixing later (non-blocking)

1. **`document_chunks.document_id` has no standalone index.** The composite index `(tenant_id, document_id)` cannot efficiently serve a `document_id`-only lookup, including the FK cascade when a document is deleted. Add `ix_document_chunks_document_id` if document deletion volume grows.
2. **`membership_role` has no database CHECK constraint.** SQLAlchemy 2.x creates the enum as `VARCHAR(32)` without a check by default. The application validates roles, but the database will accept arbitrary strings from direct SQL. Add a CHECK constraint if defense-in-depth is required.
3. **`document_permissions` uniqueness and NULLs.** PostgreSQL treats NULLs as distinct in unique constraints, so `(document_id, user_id, role)` does not prevent duplicate “everyone” grants where both `user_id` and `role` are NULL, nor duplicate role-only/user-only rows with a NULL in the other column. Enforce this in the service layer or use partial unique indexes.
4. **`audit_logs` cascade on tenant deletion.** Deleting a tenant deletes its audit history. If audit records must survive tenant deletion, change the FK to `SET NULL` or restrict deletion. This is a product/compliance decision.
5. **JSON vs JSONB.** `api_keys.permissions`, `audit_logs.metadata`, `tenant_settings.data`, `documents.tags`, and `messages.citations` use `JSON`. Functional for this release; `JSONB` would allow indexing/operators later. Not needed for initial deployment.

## 6. Pre-execution checklist

- [ ] Explicit user approval to run the migration.
- [ ] Confirm Render `DATABASE_URL` is the **direct, non-pooled** Neon URL (host without `-pooler`) before running Alembic.
- [ ] Optional: create a Neon branch/snapshot as a rollback point (no data exists yet, so low value).
- [ ] Run from `backend/` with the production `DATABASE_URL`:
      `alembic upgrade head`
- [ ] Confirm `alembic current` reports `0002`.
- [ ] Confirm 13 tables in `public` and the GIN index exists.
- [ ] Re-run `/health/ready` and confirm `database: ok`.

## 7. Post-migration verification SQL (read-only)

```sql
select table_name
from information_schema.tables
where table_schema = 'public'
order by table_name;

select indexname, indexdef
from pg_indexes
where schemaname = 'public'
  and tablename = 'document_chunks'
order by indexname;

select conname, conrelid::regclass as table_name, pg_get_constraintdef(oid) as definition
from pg_constraint
where connamespace = 'public'::regnamespace
order by table_name, conname;
```

## 8. Recommendation

The migration is structurally sound for an empty Neon database and is low risk. Execute only after explicit approval and after confirming the direct Neon URL. No application-data migration is involved.
