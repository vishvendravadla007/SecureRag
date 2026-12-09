"""Engine setup: SQLite-only hooks must not run on PostgreSQL connections."""

from __future__ import annotations

import os
import subprocess
import sys
import uuid
from pathlib import Path

import pytest
from sqlalchemy import event, func, inspect, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.pool import NullPool, StaticPool

from app.core.permissions import Role
from app.db.database import (
    _enable_sqlite_foreign_keys,
    create_all,
    create_engine_and_factory,
    drop_all,
)
from app.models import (
    ApiKey,
    AuditLog,
    Collection,
    Conversation,
    Document,
    DocumentChunk,
    DocumentPermission,
    Membership,
    Message,
    Tenant,
    TenantSettings,
    User,
)


async def test_foreign_key_pragma_listener_is_sqlite_only():
    sqlite_engine, _ = create_engine_and_factory("sqlite+aiosqlite:///:memory:")
    postgres_engine, _ = create_engine_and_factory(
        "postgresql+asyncpg://user:pass@localhost:5432/test"
    )
    try:
        assert event.contains(
            sqlite_engine.sync_engine, "connect", _enable_sqlite_foreign_keys
        )
        assert not event.contains(
            postgres_engine.sync_engine, "connect", _enable_sqlite_foreign_keys
        )
    finally:
        await sqlite_engine.dispose()
        await postgres_engine.dispose()


async def test_sqlite_pool_isolation_for_file_vs_memory(tmp_path):
    mem_engine, _ = create_engine_and_factory("sqlite+aiosqlite:///:memory:")
    file_engine, _ = create_engine_and_factory(
        f"sqlite+aiosqlite:///{(tmp_path / 'local.db').as_posix()}"
    )
    try:
        assert isinstance(mem_engine.sync_engine.pool, StaticPool)
        assert isinstance(file_engine.sync_engine.pool, NullPool)
    finally:
        await mem_engine.dispose()
        await file_engine.dispose()


async def test_create_all_initializes_all_tables_and_password_reset_schema():
    engine, _ = create_engine_and_factory("sqlite+aiosqlite:///:memory:")
    try:
        await create_all(engine)
        async with engine.connect() as conn:
            table_names = await conn.run_sync(
                lambda sync_conn: set(inspect(sync_conn).get_table_names())
            )
            user_cols = await conn.run_sync(
                lambda sync_conn: {
                    col["name"]: col for col in inspect(sync_conn).get_columns("users")
                }
            )
            user_indexes = await conn.run_sync(
                lambda sync_conn: {
                    idx["name"] for idx in inspect(sync_conn).get_indexes("users")
                }
            )

        assert table_names == {
            "answer_claims",
            "answer_evidence_lineage",
            "api_keys",
            "audit_logs",
            "claim_evidence_links",
            "collections",
            "conversations",
            "deletion_jobs",
            "document_chunks",
            "document_permissions",
            "document_provenance",
            "documents",
            "kb_conflicts",
            "kb_poisoning_signals",
            "kb_security_assessments",
            "memberships",
            "messages",
            "revocation_events",
            "tenant_isolation_events",
            "tenant_settings",
            "tenants",
            "users",
        }
        assert "password_reset_token_hash" in user_cols
        assert user_cols["password_reset_token_hash"]["nullable"] is True
        assert "password_reset_expires_at" in user_cols
        assert user_cols["password_reset_expires_at"]["nullable"] is True
        assert "ix_users_password_reset_token_hash" in user_indexes
    finally:
        await drop_all(engine)
        await engine.dispose()


async def test_models_relationships_constraints_and_foreign_key_cascades():
    engine, factory = create_engine_and_factory("sqlite+aiosqlite:///:memory:")
    await create_all(engine)
    try:
        async with factory() as db:
            tenant = Tenant(name="Acme Corp", slug="acme-corp", plan="Pro")
            user = User(
                email="alice@acme.test",
                name="Alice",
                password_hash="argon2id$dummyhash",
            )
            db.add_all([tenant, user])
            await db.flush()

            membership = Membership(
                tenant_id=tenant.id, user_id=user.id, role=Role.OWNER
            )
            collection = Collection(
                tenant_id=tenant.id,
                name="Security Policies",
                description="Org policies",
                created_by=user.id,
            )
            db.add_all([membership, collection])
            await db.flush()

            doc = Document(
                tenant_id=tenant.id,
                collection_id=collection.id,
                name="Handbook",
                file_name="handbook.pdf",
                file_type="pdf",
                file_size=2048,
                storage_path=f"{tenant.id}/doc/handbook.pdf",
                status="ready",
                classification="confidential",
                created_by=user.id,
                page_count=4,
                chunk_count=1,
                tags=["hr", "security"],
            )
            db.add(doc)
            await db.flush()

            perm = DocumentPermission(
                document_id=doc.id, user_id=user.id, role=None
            )
            chunk = DocumentChunk(
                tenant_id=tenant.id,
                document_id=doc.id,
                collection_id=collection.id,
                chunk_id=f"{doc.id}:0",
                chunk_index=0,
                page=1,
                filename="handbook.pdf",
                text="Password policies require MFA.",
            )
            convo = Conversation(
                tenant_id=tenant.id,
                user_id=user.id,
                title="Policy Q&A",
                collection_id=collection.id,
            )
            convo.messages.append(Message(role="user", content="Is MFA required?"))
            convo.messages.append(
                Message(
                    role="assistant",
                    content="Yes, per Handbook p.1.",
                    model="llama-3.1-8b-instant",
                    latency_ms=120,
                    token_count=25,
                    citations=[{"documentId": str(doc.id), "page": 1}],
                )
            )
            api_key = ApiKey(
                tenant_id=tenant.id,
                name="CI Key",
                key_hash="a" * 64,
                environment="test",
                permissions=["documents:read"],
                created_by=user.id,
            )
            audit = AuditLog(
                tenant_id=tenant.id,
                user_id=user.id,
                action="DOCUMENT_UPLOAD",
                resource_type="document",
                resource_id=str(doc.id),
                resource_label="Handbook",
                metadata_={"source": "test"},
            )
            t_settings = TenantSettings(
                tenant_id=tenant.id,
                section="general",
                data={"ragTopK": 5},
            )
            db.add_all([perm, chunk, convo, api_key, audit, t_settings])
            await db.commit()

            tenant_id = tenant.id
            user_id = user.id
            col_id = collection.id
            doc_id = doc.id
            convo_id = convo.id

            # Unique constraint check on memberships
            db.add(
                Membership(tenant_id=tenant_id, user_id=user_id, role=Role.ADMIN)
            )
            with pytest.raises(IntegrityError):
                await db.commit()
            await db.rollback()

            # Foreign key check on nonexistent tenant
            db.add(
                Membership(
                    tenant_id=uuid.uuid4(), user_id=user_id, role=Role.MEMBER
                )
            )
            with pytest.raises(IntegrityError):
                await db.commit()
            await db.rollback()

            # Deleting Collection sets Document.collection_id & Conversation.collection_id to NULL
            col_row = await db.get(Collection, col_id)
            assert col_row is not None
            await db.delete(col_row)
            await db.commit()

            doc_refreshed = await db.get(Document, doc_id)
            convo_refreshed = await db.get(Conversation, convo_id)
            assert doc_refreshed is not None and doc_refreshed.collection_id is None
            assert convo_refreshed is not None and convo_refreshed.collection_id is None
            assert [m.role for m in convo_refreshed.messages] == ["user", "assistant"]

            # Deleting Tenant cascades across all tenant-scoped tables
            tenant_row = await db.get(Tenant, tenant_id)
            assert tenant_row is not None
            await db.delete(tenant_row)
            await db.commit()

            for model in (
                Membership,
                Document,
                DocumentPermission,
                DocumentChunk,
                Conversation,
                Message,
                ApiKey,
                AuditLog,
                TenantSettings,
            ):
                count = await db.scalar(select(func.count()).select_from(model))
                assert count == 0, f"expected CASCADE delete for {model.__tablename__}"
    finally:
        await drop_all(engine)
        await engine.dispose()


def test_alembic_upgrade_downgrade_and_postgresql_0003_sql_consistency(tmp_path: Path):
    backend_dir = Path(__file__).resolve().parents[1]
    db_file = tmp_path / "alembic_audit.db"
    env = os.environ.copy()
    env["DATABASE_URL"] = f"sqlite+aiosqlite:///{db_file.as_posix()}"

    def run_alembic(*args: str, override_url: str | None = None) -> subprocess.CompletedProcess:
        run_env = env.copy()
        if override_url is not None:
            run_env["DATABASE_URL"] = override_url
        return subprocess.run(
            [sys.executable, "-m", "alembic", *args],
            cwd=str(backend_dir),
            env=run_env,
            capture_output=True,
            text=True,
            check=False,
        )

    heads = run_alembic("heads")
    assert heads.returncode == 0, heads.stderr
    assert "0006 (head)" in heads.stdout

    up = run_alembic("upgrade", "head")
    assert up.returncode == 0, up.stderr

    cur = run_alembic("current")
    assert cur.returncode == 0, cur.stderr
    assert "0006 (head)" in cur.stdout

    down = run_alembic("downgrade", "0002")
    assert down.returncode == 0, down.stderr
    assert "0002" in run_alembic("current").stdout

    reup = run_alembic("upgrade", "head")
    assert reup.returncode == 0, reup.stderr
    assert "0006 (head)" in run_alembic("current").stdout

    pg_sql = run_alembic(
        "upgrade",
        "0002:0006",
        "--sql",
        override_url="postgresql+asyncpg://user:pass@localhost:5432/securerag",
    )
    assert pg_sql.returncode == 0, pg_sql.stderr
    assert "ALTER TABLE users ADD COLUMN password_reset_token_hash VARCHAR(128);" in pg_sql.stdout
    assert "CREATE TABLE revocation_events (" in pg_sql.stdout
    assert "CREATE TABLE document_provenance (" in pg_sql.stdout
    assert "CREATE TABLE kb_security_assessments (" in pg_sql.stdout
    assert "CREATE TABLE kb_poisoning_signals (" in pg_sql.stdout
    assert "CREATE TABLE kb_conflicts (" in pg_sql.stdout
    assert "CREATE TABLE deletion_jobs (" in pg_sql.stdout
    assert "CREATE TABLE tenant_isolation_events (" in pg_sql.stdout
