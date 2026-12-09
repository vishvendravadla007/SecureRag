"""Comprehensive automated tests for Distributed Data Deletion Verification Engine (DDVE)."""

from __future__ import annotations

import uuid
from datetime import timedelta

import pytest_asyncio
from sqlalchemy import func, select, text

from app.core.config import Settings
from app.db.database import create_all, drop_all
from app.models import (
    AnswerEvidenceLineage,
    AuditLog,
    DeletionJob,
    Document,
    DocumentChunk,
    utcnow,
)
from app.services.ddve_service import DeletionCoordinator
from app.services.rag import _LLM_PROVIDERS, get_embedding_service
from app.services.rag.base import GenerationResult
from app.services.rag.lexical import SqlLexicalIndex
from app.services.storage import StorageError
from tests.conftest import auth, create_collection, make_client, register


@pytest_asyncio.fixture
async def ddve_app(tmp_path):
    from app.main import create_app

    application = create_app(
        Settings(
            _env_file=None,
            app_env="test",
            jwt_secret_key="ddve-test-secret-key-not-for-production",
            database_url="sqlite+aiosqlite:///:memory:",
            qdrant_url=":memory:",
            storage_dir=str(tmp_path / "uploads"),
            retrieval_mode="hybrid",
            llm_provider="",
            llm_api_key="",
            llm_model="",
        )
    )
    await create_all(application.state.engine)
    yield application
    await drop_all(application.state.engine)
    await application.state.engine.dispose()


async def test_verified_delete_purges_all_stores_and_produces_checksum_report(
    ddve_app, monkeypatch
):
    class _Provider:
        def __init__(self, _settings):
            pass

        async def generate(self, *, system, prompt, context, max_tokens=1024):
            return GenerationResult(
                content="Secret project code ALPHA-9941 must rotate weekly [1].",
                model="ddve-stub",
                latency_ms=8,
                token_count=16,
            )

    monkeypatch.setitem(_LLM_PROVIDERS, "ddve_stub", _Provider)
    ddve_app.state.settings.llm_provider = "ddve_stub"
    ddve_app.state.settings.llm_api_key = "test-key"

    async with make_client(ddve_app) as client:
        session = await register(
            client, name="Owner", email="owner-ddve@example.com", org="DDVE Corp"
        )
        col = await create_collection(client, session, name="Secrets")
        secret_phrase = b"Secret project code ALPHA-9941 must rotate weekly."
        up = await client.post(
            "/documents/upload",
            files={"file": ("alpha.txt", secret_phrase, "text/plain")},
            data={"collection_id": col["id"], "classification": "internal"},
            headers=auth(session),
        )
        assert up.status_code == 201
        doc_id = up.json()["id"]
        tenant_id = session["user"]["organizationId"]

        # Ask a question so AnswerEvidenceLineage and cache state exist
        convo = await client.post(
            "/chat/conversations",
            json={"title": "Rotate", "collectionId": col["id"]},
            headers=auth(session),
        )
        cid = convo.json()["id"]
        asked = await client.post(
            f"/chat/conversations/{cid}/messages",
            json={"role": "user", "content": "What is the ALPHA-9941 rule?"},
            headers=auth(session),
        )
        assert asked.status_code == 201
        msg_id = asked.json()["id"]

        # Seed RELE cache with doc_id to verify cache eviction + verification
        await ddve_app.state.rele_cache.put(
            tenant_id=tenant_id,
            user_id=session["user"]["id"],
            key="cached-alpha",
            value={"snippet": "ALPHA-9941"},
            document_ids=[doc_id],
        )

        # Execute DDVE verified deletion
        res = await client.post(
            f"/security/deletions/documents/{doc_id}",
            headers=auth(session),
        )
        assert res.status_code == 200, res.text
        job = res.json()
        assert job["status"] == "VERIFIED_DELETED"
        assert job["sourceDocumentId"] == doc_id
        assert job["checksumValid"] is True
        assert job["reportSha256"]

        report_res = await client.get(
            f"/security/deletions/jobs/{job['id']}/report",
            headers=auth(session),
        )
        assert report_res.status_code == 200
        rep = report_res.json()
        assert rep["verifiedDeleted"] is True
        assert rep["postgresAbsent"] is True
        assert rep["qdrantAbsent"] is True
        assert rep["lexicalAbsent"] is True
        assert rep["storageAbsent"] is True
        assert rep["cacheAbsent"] is True
        assert rep["lineageMarkedDeleted"] is True
        assert rep["checksumValid"] is True
        assert len(rep["limitations"]) >= 1

        # Verify retrieval endpoints return 0 matches after deletion
        embedder = get_embedding_service(ddve_app.state.settings)
        vec = await embedder.embed_query("ALPHA-9941")
        hits = await ddve_app.state.vector_store.search(
            vector=vec, tenant_id=tenant_id, top_k=20
        )
        assert all(h.document_id != doc_id for h in hits)

        # Verify storage, PG tables, FTS5, lineage, and audit sanitization
        async with ddve_app.state.session_factory() as db:
            doc_uuid = uuid.UUID(doc_id)
            t_uuid = uuid.UUID(tenant_id)
            assert (
                await db.scalar(select(func.count(Document.id)).where(Document.id == doc_uuid))
            ) == 0
            assert (
                await db.scalar(
                    select(func.count(DocumentChunk.id)).where(
                        DocumentChunk.document_id == doc_uuid
                    )
                )
            ) == 0
            fts_left = await SqlLexicalIndex(db).count_document(
                tenant_id=tenant_id, document_id=doc_id
            )
            assert fts_left == 0

            lin = (
                await db.execute(
                    select(AnswerEvidenceLineage).where(
                        AnswerEvidenceLineage.message_id == uuid.UUID(msg_id)
                    )
                )
            ).scalar_one()
            assert lin.evidence_status == "DELETED"

            # Deleted secret text must NEVER appear inside DeletionJob or DDVE/DELETE audits
            audits = (
                await db.execute(
                    select(AuditLog).where(
                        AuditLog.tenant_id == t_uuid,
                        AuditLog.action.in_(("DDVE_DELETION_VERIFIED", "DOCUMENT_DELETE")),
                    )
                )
            ).scalars().all()
            assert audits
            assert all("ALPHA-9941" not in str(a.metadata_) for a in audits)
            assert "ALPHA-9941" not in str(job)

        # Direct GET/download fail with 404
        assert (await client.get(f"/documents/{doc_id}", headers=auth(session))).status_code == 404


async def test_partial_failure_transitions_and_retry_recovery(ddve_app, monkeypatch):
    async with make_client(ddve_app) as client:
        session = await register(
            client, name="Owner", email="retry-ddve@example.com", org="Retry Org"
        )
        col = await create_collection(client, session, name="Docs")
        up = await client.post(
            "/documents/upload",
            files={"file": ("retry.txt", b"Document subject to storage outage.", "text/plain")},
            data={"collection_id": col["id"], "classification": "internal"},
            headers=auth(session),
        )
        doc_id = up.json()["id"]

        original_delete = ddve_app.state.storage.delete
        attempts = {"count": 0}

        async def _flaky_delete(storage_path: str) -> None:
            attempts["count"] += 1
            if attempts["count"] == 1:
                raise StorageError("Simulated transient B2 timeout")
            await original_delete(storage_path)

        monkeypatch.setattr(ddve_app.state.storage, "delete", _flaky_delete)

        first = await client.post(
            f"/security/deletions/documents/{doc_id}",
            headers=auth(session),
        )
        assert first.status_code == 200
        job_first = first.json()
        assert job_first["status"] == "PARTIALLY_COMPLETED"
        assert job_first["componentStates"]["storage"]["deletion_status"] == "FAILED"
        assert "Simulated transient B2 timeout" in (job_first["lastError"] or "")

        # Document must already be completely gone / unretrievable from users & hybrid search
        assert (await client.get(f"/documents/{doc_id}", headers=auth(session))).status_code == 404

        # Retry heals storage deletion and verifies everything cleanly
        retried = await client.post(
            f"/security/deletions/jobs/{job_first['id']}/retry",
            headers=auth(session),
        )
        assert retried.status_code == 200
        job_done = retried.json()
        assert job_done["status"] == "VERIFIED_DELETED"
        assert job_done["attempts"] == 2
        assert job_done["componentStates"]["storage"]["verification_status"] == "VERIFIED_ABSENT"
        assert job_done["checksumValid"] is True


async def test_startup_worker_recovers_interrupted_deletion_job_and_isolates_tenants(ddve_app):
    async with make_client(ddve_app) as c_a, make_client(ddve_app) as c_b:
        sess_a = await register(c_a, name="A", email="a-ddve@example.com", org="Org A")
        sess_b = await register(c_b, name="B", email="b-ddve@example.com", org="Org B")

        col_w = await create_collection(c_a, sess_a, name="Worker")
        up = await c_a.post(
            "/documents/upload",
            files={"file": ("worker.txt", b"Recover me on restart.", "text/plain")},
            data={"collection_id": col_w["id"], "classification": "internal"},
            headers=auth(sess_a),
        )
        doc_id = up.json()["id"]

        # Create an interrupted job via worker path
        async with ddve_app.state.session_factory() as db:
            doc_row = await db.get(Document, uuid.UUID(doc_id))
            assert doc_row is not None
            job = DeletionJob(
                tenant_id=uuid.UUID(sess_a["user"]["organizationId"]),
                document_id=doc_row.id,
                source_document_id=doc_id,
                document_name=doc_row.name,
                status="REQUESTED",
                attempts=0,
                max_attempts=5,
                requested_at=utcnow() - timedelta(minutes=2),
                target_summary={"storage_path": doc_row.storage_path},
                component_states={},
                verification_report={},
            )
            doc_row.security_status = "DELETING"
            db.add(job)
            await db.commit()
            job_id = job.id

        # Immediately blocked before worker even runs
        assert (await c_a.get(f"/documents/{doc_id}", headers=auth(sess_a))).status_code == 404

        async with ddve_app.state.session_factory() as db:
            summary = await DeletionCoordinator(
                db,
                settings=ddve_app.state.settings,
                vector_store=ddve_app.state.vector_store,
                storage=ddve_app.state.storage,
                cache=ddve_app.state.rele_cache,
            ).process_pending_jobs()
            assert summary.verified_deleted == 1

            # FTS5 table also clean
            fts_left = (
                await db.execute(
                    text("SELECT COUNT(*) FROM document_chunks_fts WHERE document_id = :d"),
                    {"d": doc_id},
                )
            ).scalar_one()
            assert fts_left == 0

        # Tenant B cannot view or retry Tenant A's deletion job
        assert (
            await c_b.get(f"/security/deletions/jobs/{job_id}", headers=auth(sess_b))
        ).status_code == 404
        assert (
            await c_b.post(f"/security/deletions/jobs/{job_id}/retry", headers=auth(sess_b))
        ).status_code == 404
