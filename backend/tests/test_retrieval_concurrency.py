"""Phase 2 concurrency, isolation, and query-reduction regression tests.

Verifies that:
1. Concurrent vector + lexical hybrid search overlaps I/O while preserving
   exact RRF scores and candidate ordering.
2. Simultaneous multi-tenant hybrid retrieval across shared Qdrant and SQL
   lexical storage never leaks chunks or documents across tenant boundaries.
3. Explicit RELE user revocation blocks access even when stale vector and
   lexical candidates are returned concurrently.
4. Mid-generation revocation fails closed before returning a newly generated
   chat message via ``serialize_created_message``.
"""

from __future__ import annotations

import asyncio
import time
import uuid

import pytest
import pytest_asyncio
from sqlalchemy import event, func, select

from app.core.config import Settings
from app.core.exceptions import AppError, AuthorizationError
from app.core.permissions import Role
from app.db.database import create_all, drop_all
from app.main import create_app
from app.models import (
    AnswerClaim,
    AnswerEvidenceLineage,
    ClaimEvidenceLink,
    Conversation,
    Document,
    DocumentPermission,
    Membership,
    Message,
    Tenant,
    User,
)
from app.schemas.chat import MessageCreateIn
from app.services.chat_service import ChatService
from app.services.ingestion.embeddings import HashingEmbeddingProvider
from app.services.rag.base import GenerationResult, RetrievedChunk
from app.services.rag.lexical import SqlLexicalIndex
from app.services.rag.retriever import RRF_K, TenantScopedRetriever
from app.services.rele_service import ReleLineageService
from tests.conftest import register  # noqa: E402
from tests.test_retrieval import retrieve, upload  # noqa: E402

TEST_JWT = "test-secret-key-concurrency-32-bytes-minimum"


@pytest_asyncio.fixture
async def hybrid_app(tmp_path):
    application = create_app(
        Settings(
            _env_file=None,
            app_env="test",
            jwt_secret_key=TEST_JWT,
            database_url="sqlite+aiosqlite:///:memory:",
            redis_url="",
            qdrant_url=":memory:",
            storage_dir=str(tmp_path / "uploads"),
            retrieval_mode="hybrid",
        )
    )
    await create_all(application.state.engine)
    yield application
    await drop_all(application.state.engine)
    await application.state.engine.dispose()


async def test_hybrid_search_overlaps_vector_and_lexical_io(hybrid_app, monkeypatch):
    """Vector + lexical legs run via asyncio.gather rather than strictly serially."""
    delay_s = 0.12

    async def slow_vector(self, **kwargs):
        await asyncio.sleep(delay_s)
        return []

    async def slow_lexical(self, **kwargs):
        await asyncio.sleep(delay_s)
        return []

    monkeypatch.setattr(TenantScopedRetriever, "_vector_search", slow_vector)
    monkeypatch.setattr(TenantScopedRetriever, "_lexical_candidates", slow_lexical)

    async with hybrid_app.state.session_factory() as db:
        tenant = Tenant(id=uuid.uuid4(), name="Concurrency Org", slug="concurrency-org")
        user = User(id=uuid.uuid4(), email="conc@example.test", password_hash="x", name="C")
        db.add_all([tenant, user])
        await db.flush()
        db.add(Membership(tenant_id=tenant.id, user_id=user.id, role=Role.MEMBER))
        await db.commit()

        retriever = TenantScopedRetriever(
            db=db,
            embedder=hybrid_app.state.settings and __import__(
                "app.services.ingestion.embeddings", fromlist=["HashingEmbeddingProvider"]
            ).HashingEmbeddingProvider(dimension=384),
            vector_store=hybrid_app.state.vector_store,
            lexical_index=SqlLexicalIndex(db),
            retrieval_mode="hybrid",
        )

        started = time.perf_counter()
        res = await retriever.retrieve(
            query="parallel hybrid test",
            tenant_id=str(tenant.id),
            user_id=str(user.id),
            role=Role.MEMBER,
            top_k=5,
        )
        elapsed = time.perf_counter() - started

    assert res == []
    # Serial would be >= 0.24s; concurrent asyncio.gather stays well below 2x.
    assert elapsed < (delay_s * 1.85), f"expected concurrent overlap, took {elapsed:.3f}s"


async def test_concurrent_multi_tenant_hybrid_retrieval_isolation(hybrid_app):
    """Concurrent hybrid queries from Tenant A and Tenant B must never leak across tenants."""
    from httpx import ASGITransport, AsyncClient

    from tests.conftest import create_collection

    transport_a = ASGITransport(app=hybrid_app)
    transport_b = ASGITransport(app=hybrid_app)
    async with (
        AsyncClient(transport=transport_a, base_url="http://test") as client_a,
        AsyncClient(transport=transport_b, base_url="http://test") as client_b,
    ):
        sess_a = await register(
            client_a, name="Alice A", email="alice.conc@example.com", org="Tenant A"
        )
        sess_b = await register(
            client_b, name="Bob B", email="bob.conc@example.com", org="Tenant B"
        )
        col_a = await create_collection(client_a, sess_a, name="A Docs")
        col_b = await create_collection(client_b, sess_b, name="B Docs")
        doc_a = await upload(
            client_a,
            sess_a,
            collection_id=col_a["id"],
            filename="alpha_policy.txt",
            content=b"Confidential quarterly compliance budget for Tenant Alpha is 42 million.",
        )
        doc_b = await upload(
            client_b,
            sess_b,
            collection_id=col_b["id"],
            filename="beta_policy.txt",
            content=b"Confidential quarterly compliance budget for Tenant Beta is 99 million.",
        )

        async def query_a():
            return await retrieve(
                client_a,
                sess_a,
                query="confidential quarterly compliance budget",
                top_k=5,
            )

        async def query_b():
            return await retrieve(
                client_b,
                sess_b,
                query="confidential quarterly compliance budget",
                top_k=5,
            )

        res_a_list, res_b_list = await asyncio.gather(
            asyncio.gather(*[query_a() for _ in range(4)]),
            asyncio.gather(*[query_b() for _ in range(4)]),
        )

        for resp in res_a_list:
            assert resp.status_code == 200
            chunks = resp.json()
            assert chunks, "Tenant A should retrieve its own authorized chunks"
            assert {c["documentId"] for c in chunks} == {doc_a["id"]}
            assert all("Tenant Beta" not in c["content"] for c in chunks)

        for resp in res_b_list:
            assert resp.status_code == 200
            chunks = resp.json()
            assert chunks, "Tenant B should retrieve its own authorized chunks"
            assert {c["documentId"] for c in chunks} == {doc_b["id"]}
            assert all("Tenant Alpha" not in c["content"] for c in chunks)


async def test_concurrent_retrieval_blocks_revoked_user_even_with_stale_sources(
    hybrid_app, monkeypatch
):
    """Block revoked user when stale vector & lexical candidates arrive concurrently."""
    async with hybrid_app.state.session_factory() as db:
        tenant = Tenant(id=uuid.uuid4(), name="Revoke Org", slug="revoke-org")
        owner = User(id=uuid.uuid4(), email="owner@rev.test", password_hash="x", name="Owner")
        revoked_user = User(
            id=uuid.uuid4(), email="revoked@rev.test", password_hash="x", name="Revoked"
        )
        other_user = User(
            id=uuid.uuid4(), email="other@rev.test", password_hash="x", name="Other"
        )
        db.add_all([tenant, owner, revoked_user, other_user])
        await db.flush()
        db.add_all(
            [
                Membership(tenant_id=tenant.id, user_id=owner.id, role=Role.OWNER),
                Membership(tenant_id=tenant.id, user_id=revoked_user.id, role=Role.MEMBER),
                Membership(tenant_id=tenant.id, user_id=other_user.id, role=Role.MEMBER),
            ]
        )
        doc = Document(
            id=uuid.uuid4(),
            tenant_id=tenant.id,
            name="Shared Secret.txt",
            file_name="shared_secret.txt",
            file_type="txt",
            file_size=128,
            status="ready",
            security_status="VERIFIED",
            created_by=owner.id,
        )
        db.add(doc)
        await db.flush()
        db.add_all(
            [
                DocumentPermission(
                    tenant_id=tenant.id,
                    document_id=doc.id,
                    user_id=revoked_user.id,
                    permission_level="READ",
                    status="REVOKED",
                ),
                DocumentPermission(
                    tenant_id=tenant.id,
                    document_id=doc.id,
                    user_id=other_user.id,
                    permission_level="READ",
                    status="ACTIVE",
                ),
            ]
        )
        await db.commit()

        stale_chunk = RetrievedChunk(
            text="Secret merger valuation is $500M.",
            score=0.99,
            document_id=str(doc.id),
            chunk_id=str(uuid.uuid4()),
            filename="shared_secret.txt",
            page_number=1,
            quote="Secret merger valuation",
        )

        async def stale_vec(self, **kwargs):
            await asyncio.sleep(0.02)
            return [stale_chunk]

        async def stale_lex(self, **kwargs):
            await asyncio.sleep(0.02)
            return [stale_chunk]

        monkeypatch.setattr(TenantScopedRetriever, "_vector_search", stale_vec)
        monkeypatch.setattr(TenantScopedRetriever, "_lexical_candidates", stale_lex)

        retriever = TenantScopedRetriever(
            db=db,
            embedder=__import__(
                "app.services.ingestion.embeddings", fromlist=["HashingEmbeddingProvider"]
            ).HashingEmbeddingProvider(dimension=384),
            vector_store=hybrid_app.state.vector_store,
            lexical_index=SqlLexicalIndex(db),
            retrieval_mode="hybrid",
        )

        revoked_res = await retriever.retrieve(
            query="merger valuation",
            tenant_id=str(tenant.id),
            user_id=str(revoked_user.id),
            role=Role.MEMBER,
            top_k=5,
        )
        active_res = await retriever.retrieve(
            query="merger valuation",
            tenant_id=str(tenant.id),
            user_id=str(other_user.id),
            role=Role.MEMBER,
            top_k=5,
        )

    assert revoked_res == []
    assert len(active_res) == 1
    assert active_res[0].document_id == str(doc.id)


async def test_mid_generation_revocation_fails_closed_before_response(
    hybrid_app, monkeypatch
):
    """Redact before returning when access is revoked while the LLM is generating."""
    import app.services.chat_service as chat_svc_mod

    async with hybrid_app.state.session_factory() as db:
        tenant = Tenant(id=uuid.uuid4(), name="Race Org", slug="race-org")
        user = User(id=uuid.uuid4(), email="race@rev.test", password_hash="x", name="Race")
        db.add_all([tenant, user])
        await db.flush()
        db.add(Membership(tenant_id=tenant.id, user_id=user.id, role=Role.MEMBER))
        doc = Document(
            id=uuid.uuid4(),
            tenant_id=tenant.id,
            name="Policy.txt",
            file_name="policy.txt",
            file_type="txt",
            file_size=64,
            status="ready",
            security_status="VERIFIED",
            created_by=user.id,
        )
        db.add(doc)
        await db.flush()
        perm = DocumentPermission(
            tenant_id=tenant.id,
            document_id=doc.id,
            user_id=user.id,
            permission_level="READ",
            status="ACTIVE",
        )
        convo = Conversation(id=uuid.uuid4(), tenant_id=tenant.id, user_id=user.id, title="Race")
        db.add_all([perm, convo])
        await db.commit()

        chunk = RetrievedChunk(
            text="Employees receive 25 days of annual leave.",
            score=0.95,
            document_id=str(doc.id),
            chunk_id=str(uuid.uuid4()),
            filename="policy.txt",
            page_number=1,
            quote="Employees receive 25 days of annual leave.",
        )

        async def mock_retrieve(self, **kwargs):
            return [chunk]

        class RevokingLLM:
            async def generate(self, **kwargs):
                # Simulate an admin revoking access in PostgreSQL while LLM runs
                perm.status = "REVOKED"
                await db.flush()
                return GenerationResult(
                    content="Employees receive 25 days of annual leave [1].",
                    model="mock-groq",
                    token_count=12,
                    latency_ms=5,
                )

        monkeypatch.setattr(TenantScopedRetriever, "retrieve", mock_retrieve)
        monkeypatch.setattr(chat_svc_mod, "get_llm_provider", lambda _s: RevokingLLM())

        svc = ChatService(
            db,
            settings=hybrid_app.state.settings,
            vector_store=hybrid_app.state.vector_store,
            cache=hybrid_app.state.rele_cache,
        )
        out = await svc.persist_message(
            tenant=tenant,
            user=user,
            conversation_id=convo.id,
            payload=MessageCreateIn(content="How much annual leave?", role="user"),
            ip_address="127.0.0.1",
            user_agent="pytest",
            role=Role.MEMBER,
        )

    assert out.revalidation_required is True
    assert out.citations == []
    assert "Employees receive 25 days" not in out.content


async def test_persist_message_avoids_n_plus_1_claim_flushes_and_redundant_queries(
    hybrid_app, monkeypatch
):
    """Multi-claim persist_message executes bounded SQL statements (no per-claim flush loop)."""
    import app.services.chat_service as chat_svc_mod

    sql_statements: list[str] = []
    recording = False

    @event.listens_for(hybrid_app.state.engine.sync_engine, "before_cursor_execute")
    def _track_sql(conn, cursor, statement, parameters, context, executemany):
        if recording:
            sql_statements.append(statement.strip().splitlines()[0][:100])

    async with hybrid_app.state.session_factory() as db:
        tenant = Tenant(id=uuid.uuid4(), name="SQL Org", slug="sql-org")
        user = User(id=uuid.uuid4(), email="sql@rev.test", password_hash="x", name="SQL")
        db.add_all([tenant, user])
        await db.flush()
        db.add(Membership(tenant_id=tenant.id, user_id=user.id, role=Role.MEMBER))
        doc = Document(
            id=uuid.uuid4(),
            tenant_id=tenant.id,
            name="Handbook.txt",
            file_name="handbook.txt",
            file_type="txt",
            file_size=128,
            status="ready",
            security_status="VERIFIED",
            created_by=user.id,
        )
        db.add(doc)
        await db.flush()
        db.add(
            DocumentPermission(
                tenant_id=tenant.id,
                document_id=doc.id,
                user_id=user.id,
                permission_level="READ",
                status="ACTIVE",
            )
        )
        convo = Conversation(id=uuid.uuid4(), tenant_id=tenant.id, user_id=user.id, title="SQL")
        db.add(convo)
        await db.commit()

        chunk = RetrievedChunk(
            text=(
                "Employees receive 20 days of leave. Carryover is 5 days. "
                "Incidents report within 24 hours. MFA is mandatory."
            ),
            score=0.95,
            document_id=str(doc.id),
            chunk_id=str(uuid.uuid4()),
            filename="handbook.txt",
            page_number=1,
            quote="Employees receive 20 days of leave.",
        )

        class FourClaimLLM:
            async def generate(self, **kwargs):
                return GenerationResult(
                    content=(
                        "Employees receive 20 days of leave [1]. "
                        "Carryover is 5 days [1]. "
                        "Incidents report within 24 hours [1]. "
                        "MFA is mandatory [1]."
                    ),
                    model="mock-groq",
                    token_count=30,
                    latency_ms=5,
                )

        async def mock_retrieve(self, **kwargs):
            return [chunk]

        monkeypatch.setattr(TenantScopedRetriever, "retrieve", mock_retrieve)
        monkeypatch.setattr(chat_svc_mod, "get_llm_provider", lambda _s: FourClaimLLM())

        svc = ChatService(
            db,
            settings=hybrid_app.state.settings,
            vector_store=hybrid_app.state.vector_store,
            cache=hybrid_app.state.rele_cache,
        )
        recording = True
        out = await svc.persist_message(
            tenant=tenant,
            user=user,
            conversation_id=convo.id,
            payload=MessageCreateIn(content="Summarize policy?", role="user"),
            ip_address="127.0.0.1",
            user_agent="pytest",
            role=Role.MEMBER,
        )
        recording = False

    assert out.claims is not None and len(out.claims) == 4
    # Before Phase 2: 32 statements (including N+1 per-claim flushes, double Membership,
    # double KnowledgeConflict, and post-insert authorize_messages 5-query round-trip).
    assert (
        len(sql_statements) <= 16
    ), f"too many SQL queries ({len(sql_statements)}): {sql_statements}"


async def test_parallel_hybrid_qdrant_failure_fails_closed(hybrid_app, monkeypatch):
    """If Qdrant fails while lexical returns hits, parallel retrieval raises 503 with no leak."""
    async with hybrid_app.state.session_factory() as db:
        tenant = Tenant(id=uuid.uuid4(), name="VecFail Org", slug="vecfail-org")
        user = User(id=uuid.uuid4(), email="vf@rev.test", password_hash="x", name="VF")
        db.add_all([tenant, user])
        await db.flush()
        db.add(Membership(tenant_id=tenant.id, user_id=user.id, role=Role.MEMBER))
        doc = Document(
            id=uuid.uuid4(),
            tenant_id=tenant.id,
            name="Ok.txt",
            file_name="ok.txt",
            file_type="txt",
            file_size=64,
            status="ready",
            security_status="VERIFIED",
            created_by=user.id,
        )
        db.add(doc)
        await db.commit()

        async def broken_vec(self, **kwargs):
            raise AppError("SERVICE_UNAVAILABLE", "Qdrant down", status_code=503)

        async def ok_lex(self, **kwargs):
            return [
                RetrievedChunk(
                    text="Lexical hit should not leak when vector fails.",
                    score=1.0,
                    document_id=str(doc.id),
                    chunk_id=str(uuid.uuid4()),
                )
            ]

        monkeypatch.setattr(TenantScopedRetriever, "_vector_search", broken_vec)
        monkeypatch.setattr(TenantScopedRetriever, "_lexical_candidates", ok_lex)

        retriever = TenantScopedRetriever(
            db=db,
            embedder=HashingEmbeddingProvider(dimension=384),
            vector_store=hybrid_app.state.vector_store,
            lexical_index=SqlLexicalIndex(db),
            retrieval_mode="hybrid",
        )
        with pytest.raises(AppError) as excinfo:
            await retriever.retrieve(
                query="test",
                tenant_id=str(tenant.id),
                user_id=str(user.id),
                role=Role.MEMBER,
                top_k=5,
            )
    assert excinfo.value.status_code == 503
    assert excinfo.value.code == "SERVICE_UNAVAILABLE"


async def test_parallel_hybrid_lexical_failure_fails_closed(hybrid_app, monkeypatch):
    """If lexical fails while Qdrant returns hits, parallel retrieval raises 503 with no leak."""
    async with hybrid_app.state.session_factory() as db:
        tenant = Tenant(id=uuid.uuid4(), name="LexFail Org", slug="lexfail-org")
        user = User(id=uuid.uuid4(), email="lf@rev.test", password_hash="x", name="LF")
        db.add_all([tenant, user])
        await db.flush()
        db.add(Membership(tenant_id=tenant.id, user_id=user.id, role=Role.MEMBER))
        doc = Document(
            id=uuid.uuid4(),
            tenant_id=tenant.id,
            name="Ok2.txt",
            file_name="ok2.txt",
            file_type="txt",
            file_size=64,
            status="ready",
            security_status="VERIFIED",
            created_by=user.id,
        )
        db.add(doc)
        await db.commit()

        async def ok_vec(self, **kwargs):
            return [
                RetrievedChunk(
                    text="Vector hit should not leak when lexical fails.",
                    score=0.9,
                    document_id=str(doc.id),
                    chunk_id=str(uuid.uuid4()),
                )
            ]

        async def broken_lex(self, **kwargs):
            raise RuntimeError("FTS5 failure")

        monkeypatch.setattr(TenantScopedRetriever, "_vector_search", ok_vec)
        monkeypatch.setattr(SqlLexicalIndex, "search", broken_lex)

        retriever = TenantScopedRetriever(
            db=db,
            embedder=HashingEmbeddingProvider(dimension=384),
            vector_store=hybrid_app.state.vector_store,
            lexical_index=SqlLexicalIndex(db),
            retrieval_mode="hybrid",
        )
        with pytest.raises(AppError) as excinfo:
            await retriever.retrieve(
                query="test",
                tenant_id=str(tenant.id),
                user_id=str(user.id),
                role=Role.MEMBER,
                top_k=5,
            )
    assert excinfo.value.status_code == 503
    assert excinfo.value.code == "SERVICE_UNAVAILABLE"


async def test_parallel_hybrid_timeout_fails_closed(hybrid_app, monkeypatch):
    """A hung retrieval leg aborts after retrieval_timeout_seconds with 503."""
    async with hybrid_app.state.session_factory() as db:
        tenant = Tenant(id=uuid.uuid4(), name="Timeout Org", slug="timeout-org")
        user = User(id=uuid.uuid4(), email="to@rev.test", password_hash="x", name="TO")
        db.add_all([tenant, user])
        await db.flush()
        db.add(Membership(tenant_id=tenant.id, user_id=user.id, role=Role.MEMBER))
        await db.commit()

        async def slow_vec(self, **kwargs):
            await asyncio.sleep(0.3)
            return []

        async def fast_lex(self, **kwargs):
            return []

        monkeypatch.setattr(TenantScopedRetriever, "_vector_search", slow_vec)
        monkeypatch.setattr(TenantScopedRetriever, "_lexical_candidates", fast_lex)

        retriever = TenantScopedRetriever(
            db=db,
            embedder=HashingEmbeddingProvider(dimension=384),
            vector_store=hybrid_app.state.vector_store,
            lexical_index=SqlLexicalIndex(db),
            retrieval_mode="hybrid",
            retrieval_timeout_seconds=0.05,
        )
        with pytest.raises(AppError) as excinfo:
            await retriever.retrieve(
                query="hung branch",
                tenant_id=str(tenant.id),
                user_id=str(user.id),
                role=Role.MEMBER,
                top_k=5,
            )
    assert excinfo.value.status_code == 503
    assert excinfo.value.code == "SERVICE_UNAVAILABLE"


async def test_membership_downgrade_and_removal_enforced_immediately(hybrid_app, monkeypatch):
    """Role downgrades and membership deletions take effect immediately in retrieval."""
    async with hybrid_app.state.session_factory() as db:
        tenant = Tenant(id=uuid.uuid4(), name="Role Org", slug="role-org")
        owner = User(id=uuid.uuid4(), email="own@role.test", password_hash="x", name="Owner")
        member = User(id=uuid.uuid4(), email="mem@role.test", password_hash="x", name="Member")
        db.add_all([tenant, owner, member])
        await db.flush()
        db.add(Membership(tenant_id=tenant.id, user_id=owner.id, role=Role.OWNER))
        mem_row = Membership(tenant_id=tenant.id, user_id=member.id, role=Role.ADMIN)
        db.add(mem_row)
        doc = Document(
            id=uuid.uuid4(),
            tenant_id=tenant.id,
            name="Admin Only.txt",
            file_name="admin_only.txt",
            file_type="txt",
            file_size=64,
            status="ready",
            security_status="VERIFIED",
            created_by=owner.id,
        )
        db.add(doc)
        await db.flush()
        db.add(
            DocumentPermission(
                tenant_id=tenant.id,
                document_id=doc.id,
                role=Role.ADMIN.value,
                permission_level="READ",
                status="ACTIVE",
            )
        )
        await db.commit()

        chunk = RetrievedChunk(
            text="Executive compensation plan details.",
            score=0.95,
            document_id=str(doc.id),
            chunk_id=str(uuid.uuid4()),
        )

        async def vec_hit(self, **kwargs):
            return [chunk]

        async def lex_empty(self, **kwargs):
            return []

        monkeypatch.setattr(TenantScopedRetriever, "_vector_search", vec_hit)
        monkeypatch.setattr(TenantScopedRetriever, "_lexical_candidates", lex_empty)

        retriever = TenantScopedRetriever(
            db=db,
            embedder=HashingEmbeddingProvider(dimension=384),
            vector_store=hybrid_app.state.vector_store,
            lexical_index=SqlLexicalIndex(db),
            retrieval_mode="hybrid",
        )

        # Initially ADMIN: can see ADMIN-only document
        res_admin = await retriever.retrieve(
            query="compensation",
            tenant_id=str(tenant.id),
            user_id=str(member.id),
            top_k=5,
        )
        assert len(res_admin) == 1

        # Downgrade ADMIN -> MEMBER in DB: document immediately becomes invisible
        mem_row.role = Role.MEMBER
        await db.commit()
        res_member = await retriever.retrieve(
            query="compensation",
            tenant_id=str(tenant.id),
            user_id=str(member.id),
            top_k=5,
        )
        assert res_member == []

        # Remove membership completely: next search raises TENANT_ACCESS_DENIED
        await db.delete(mem_row)
        await db.commit()
        with pytest.raises(AuthorizationError) as excinfo:
            await retriever.retrieve(
                query="compensation",
                tenant_id=str(tenant.id),
                user_id=str(member.id),
                top_k=5,
            )
        assert excinfo.value.code == "TENANT_ACCESS_DENIED"


async def test_parallel_hybrid_rrf_score_consistency(hybrid_app, monkeypatch):
    """Concurrent hybrid search yields deterministic RRF_K=60 scores and ordering."""
    async with hybrid_app.state.session_factory() as db:
        tenant = Tenant(id=uuid.uuid4(), name="RRF Org", slug="rrf-org")
        user = User(id=uuid.uuid4(), email="rrf@rev.test", password_hash="x", name="RRF")
        db.add_all([tenant, user])
        await db.flush()
        db.add(Membership(tenant_id=tenant.id, user_id=user.id, role=Role.MEMBER))
        doc = Document(
            id=uuid.uuid4(),
            tenant_id=tenant.id,
            name="RRF.txt",
            file_name="rrf.txt",
            file_type="txt",
            file_size=64,
            status="ready",
            security_status="VERIFIED",
            created_by=user.id,
        )
        db.add(doc)
        await db.flush()
        db.add(
            DocumentPermission(
                tenant_id=tenant.id,
                document_id=doc.id,
                user_id=user.id,
                permission_level="READ",
                status="ACTIVE",
            )
        )
        await db.commit()

        c1_id = str(uuid.uuid4())
        c2_id = str(uuid.uuid4())
        c1 = RetrievedChunk(text="first item", score=0.9, document_id=str(doc.id), chunk_id=c1_id)
        c2 = RetrievedChunk(text="second item", score=0.8, document_id=str(doc.id), chunk_id=c2_id)

        async def mock_vec(self, **kwargs):
            return [c1, c2]

        async def mock_lex(self, **kwargs):
            # c2 appears rank 1 in lexical, c1 appears rank 2 -> c1 beats c2 slightly by tie-break
            return [
                RetrievedChunk(
                    text="second item", score=8.0, document_id=str(doc.id), chunk_id=c2_id
                ),
                RetrievedChunk(
                    text="first item", score=4.0, document_id=str(doc.id), chunk_id=c1_id
                ),
            ]

        monkeypatch.setattr(TenantScopedRetriever, "_vector_search", mock_vec)
        monkeypatch.setattr(TenantScopedRetriever, "_lexical_candidates", mock_lex)

        retriever = TenantScopedRetriever(
            db=db,
            embedder=HashingEmbeddingProvider(dimension=384),
            vector_store=hybrid_app.state.vector_store,
            lexical_index=SqlLexicalIndex(db),
            retrieval_mode="hybrid",
        )
        out = await retriever.retrieve(
            query="item",
            tenant_id=str(tenant.id),
            user_id=str(user.id),
            role=Role.MEMBER,
            top_k=5,
        )

    assert [c.chunk_id for c in out] == [c1_id, c2_id]
    expected_both = (1.0 / (RRF_K + 1)) + (1.0 / (RRF_K + 2))
    assert out[0].score == pytest.approx(expected_both)
    assert out[1].score == pytest.approx(expected_both)


async def test_batched_lineage_persistence_transaction_rollback(hybrid_app):
    """Rolling back after batched record_message_lineage leaves zero orphan rows."""
    convo_id = uuid.uuid4()
    msg_id = uuid.uuid4()
    async with hybrid_app.state.session_factory() as db:
        tenant = Tenant(id=uuid.uuid4(), name="Rollback Org", slug="rollback-org")
        user = User(id=uuid.uuid4(), email="rb@rev.test", password_hash="x", name="RB")
        db.add_all([tenant, user])
        await db.flush()
        db.add(Membership(tenant_id=tenant.id, user_id=user.id, role=Role.MEMBER))
        doc = Document(
            id=uuid.uuid4(),
            tenant_id=tenant.id,
            name="RB.txt",
            file_name="rb.txt",
            file_type="txt",
            file_size=64,
            status="ready",
            security_status="VERIFIED",
            created_by=user.id,
        )
        db.add(doc)
        await db.flush()
        convo = Conversation(id=convo_id, tenant_id=tenant.id, user_id=user.id, title="RB")
        db.add(convo)
        await db.commit()

        # Start a transaction, add assistant Message + batched lineage/claims/links, then roll back
        msg = Message(id=msg_id, conversation_id=convo_id, role="assistant", content="Claim A [1].")
        db.add(msg)
        await db.flush()
        lineage_svc = ReleLineageService(db, settings=hybrid_app.state.settings)
        chunk = RetrievedChunk(
            text="Claim A detail.",
            score=0.9,
            document_id=str(doc.id),
            chunk_id=str(uuid.uuid4()),
            filename="rb.txt",
        )
        await lineage_svc.record_message_lineage(
            tenant_id=tenant.id,
            conversation_id=convo_id,
            message_id=msg_id,
            content="Claim A [1]. Claim B [1].",
            context=[chunk],
            citations=[{"index": 1, "chunkId": chunk.chunk_id, "documentId": str(doc.id)}],
        )
        await db.rollback()

    async with hybrid_app.state.session_factory() as verify_db:
        msg_cnt = (
            await verify_db.execute(select(func.count()).select_from(Message))
        ).scalar_one()
        lin_cnt = (
            await verify_db.execute(select(func.count()).select_from(AnswerEvidenceLineage))
        ).scalar_one()
        clm_cnt = (
            await verify_db.execute(select(func.count()).select_from(AnswerClaim))
        ).scalar_one()
        lnk_cnt = (
            await verify_db.execute(select(func.count()).select_from(ClaimEvidenceLink))
        ).scalar_one()

    assert (msg_cnt, lin_cnt, clm_cnt, lnk_cnt) == (0, 0, 0, 0)
