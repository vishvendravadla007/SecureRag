"""Phase 4 tests: RELE-gated retrieval + verified non-sensitive answer caching."""

from __future__ import annotations

import json
import uuid

import pytest_asyncio
from sqlalchemy import func, select, update

from app.core.config import Settings
from app.db.database import create_all, drop_all
from app.main import create_app
from app.models import (
    AnswerClaim,
    AnswerEvidenceLineage,
    AuditLog,
    Document,
    DocumentPermission,
    KnowledgeConflict,
)
from app.services.ingestion.vector_store import QdrantVectorStore
from app.services.rag import _LLM_PROVIDERS
from app.services.rag.base import GenerationResult, LLMStreamChunk
from app.services.rele_cache import ReleCacheService
from tests.conftest import auth, create_collection, make_client, register
from tests.test_chat_generation import create_conversation, upload

TEST_JWT = "test-secret-key-phase4-caching-32-bytes"
FAKE_KEY = "sk-test-phase4-key"


def _phase4_settings(tmp_path, **overrides) -> Settings:
    base = dict(
        _env_file=None,
        app_env="test",
        jwt_secret_key=TEST_JWT,
        database_url="sqlite+aiosqlite:///:memory:",
        redis_url="",
        qdrant_url=":memory:",
        storage_dir=str(tmp_path / "uploads"),
        retrieval_mode="hybrid",
        llm_provider="groq",
        llm_model="llama-3.1-8b-instant",
        llm_api_key=FAKE_KEY,
        llm_timeout_seconds=10.0,
    )
    base.update(overrides)
    return Settings(**base)


@pytest_asyncio.fixture
async def cache_app(tmp_path):
    application = create_app(_phase4_settings(tmp_path))
    await create_all(application.state.engine)
    yield application
    await drop_all(application.state.engine)
    await application.state.engine.dispose()


def _parse_sse(raw_text: str) -> list[tuple[str, dict]]:
    events: list[tuple[str, dict]] = []
    for block in raw_text.strip().split("\n\n"):
        if not block.strip():
            continue
        event_name = ""
        data_raw = ""
        for line in block.splitlines():
            if line.startswith("event:"):
                event_name = line[len("event:") :].strip()
            elif line.startswith("data:"):
                data_raw = line[len("data:") :].strip()
        if event_name and data_raw:
            events.append((event_name, json.loads(data_raw)))
    return events


async def _invite_member(
    owner_client, owner_sess: dict, *, email: str, role: str = "member", tmp_app
) -> tuple[object, dict]:
    invite_resp = await owner_client.post(
        "/users/invite",
        json={"email": email, "role": role, "department": "Security"},
        headers=auth(owner_sess),
    )
    assert invite_resp.status_code == 201, invite_resp.text
    token = invite_resp.json()["inviteToken"]
    member_client = make_client(tmp_app)
    await member_client.__aenter__()
    acc = await member_client.post(
        "/auth/accept-invite", json={"token": token, "password": "password123"}
    )
    assert acc.status_code == 200, acc.text
    login = await member_client.post(
        "/auth/login", json={"email": email, "password": "password123"}
    )
    assert login.status_code == 200, login.text
    return member_client, login.json()


# ------------------------------------------------------------------ unit LRU + TTL
async def test_rele_cache_bounded_lru_ttl_and_epochs(monkeypatch):
    import app.services.rele_cache as rele_cache_mod

    now = 1000.0
    monkeypatch.setattr(rele_cache_mod.time, "monotonic", lambda: now)

    cache = ReleCacheService(
        Settings(_env_file=None, jwt_secret_key=TEST_JWT, redis_url=""),
        max_entries=2,
        default_ttl_seconds=60,
    )
    assert cache.stats()["entries"] == 0

    async def allow_all(doc_ids: list[str]) -> set[str]:
        return set(doc_ids)

    await cache.put(tenant_id="t1", user_id="u1", key="k1", value=["v1"], document_ids=["d1"])
    await cache.put(tenant_id="t1", user_id="u1", key="k2", value=["v2"], document_ids=["d2"])
    # Touch k1 so k2 becomes least-recently-used before adding k3
    assert await cache.get_authorized(
        tenant_id="t1", user_id="u1", key="k1", authorize_fn=allow_all
    ) == ["v1"]
    await cache.put(tenant_id="t1", user_id="u1", key="k3", value=["v3"], document_ids=["d3"])

    stats = cache.stats()
    assert stats["entries"] == 2
    assert stats["evictions"] >= 1
    assert await cache.get_authorized(
        tenant_id="t1", user_id="u1", key="k2", authorize_fn=allow_all
    ) is None
    assert await cache.get_authorized(
        tenant_id="t1", user_id="u1", key="k1", authorize_fn=allow_all
    ) == ["v1"]

    # Expired TTL fails closed and returns None
    await cache.put(
        tenant_id="t1",
        user_id="u1",
        key="k_exp",
        value=["expired"],
        document_ids=["d1"],
        ttl_seconds=5,
    )
    now += 6.0
    assert await cache.get_authorized(
        tenant_id="t1", user_id="u1", key="k_exp", authorize_fn=allow_all
    ) is None

    # Tenant and user epoch invalidation immediately clears visibility
    removed_user = await cache.invalidate_user(tenant_id="t1", user_id="u1")
    assert removed_user >= 1
    assert await cache.get_authorized(
        tenant_id="t1", user_id="u1", key="k1", authorize_fn=allow_all
    ) is None

    await cache.put(tenant_id="t2", user_id="u2", key="k4", value=["v4"], document_ids=["d4"])
    removed_tenant = await cache.invalidate_tenant(tenant_id="t2")
    assert removed_tenant == 1
    assert await cache.get_authorized(
        tenant_id="t2", user_id="u2", key="k4", authorize_fn=allow_all
    ) is None


# -------------------------------------------------------- search retrieval cache
async def test_search_retrieval_cache_hit_and_cross_tenant_user_isolation(cache_app, monkeypatch):
    search_calls = 0
    orig_search = QdrantVectorStore.search

    async def spy_search(self, **kwargs):
        nonlocal search_calls
        search_calls += 1
        return await orig_search(self, **kwargs)

    monkeypatch.setattr(QdrantVectorStore, "search", spy_search)

    async with make_client(cache_app) as owner_a, make_client(cache_app) as owner_b:
        sess_a = await register(
            owner_a, name="Alice", email="alice.cache@example.com", org="Tenant Alpha"
        )
        sess_b = await register(
            owner_b, name="Bob", email="bob.cache@example.com", org="Tenant Beta"
        )
        member_a, sess_m = await _invite_member(
            owner_a, sess_a, email="member.cache@example.com", tmp_app=cache_app
        )
        try:
            col_a = await create_collection(owner_a, sess_a, name="HR")
            doc_a = await upload(
                owner_a,
                sess_a,
                collection_id=col_a["id"],
                filename="leave.txt",
                content=b"Annual leave policy grants 20 days of paid annual leave.",
            )
            col_b = await create_collection(owner_b, sess_b, name="Beta Docs")
            await upload(
                owner_b,
                sess_b,
                collection_id=col_b["id"],
                filename="beta.txt",
                content=b"Beta org policy grants 12 days of annual leave.",
            )

            # 1st retrieval for Member A -> cache miss (1 vector search)
            r1 = await member_a.post(
                "/api/v1/search/retrieve",
                json={"query": "annual leave policy", "top_k": 5},
                headers=auth(sess_m),
            )
            assert r1.status_code == 200
            assert {h["documentId"] for h in r1.json()} == {doc_a["id"]}
            assert search_calls == 1

            # 2nd identical retrieval for Member A -> cache hit (vector search skipped!)
            r2 = await member_a.post(
                "/api/v1/search/retrieve",
                json={"query": "  Annual Leave   POLICY ", "top_k": 5},
                headers=auth(sess_m),
            )
            assert r2.status_code == 200
            assert {h["documentId"] for h in r2.json()} == {doc_a["id"]}
            assert search_calls == 1
            assert cache_app.state.rele_cache.stats()["hits"] >= 1

            # Tenant B never sees Tenant A's cached evidence or entry
            rb = await owner_b.post(
                "/api/v1/search/retrieve",
                json={"query": "annual leave policy", "top_k": 5},
                headers=auth(sess_b),
            )
            assert rb.status_code == 200
            assert doc_a["id"] not in {h["documentId"] for h in rb.json()}
            assert search_calls == 2
        finally:
            await member_a.__aexit__(None, None, None)


async def test_search_retrieval_cache_fails_closed_on_revocation_and_direct_db(cache_app):
    async with make_client(cache_app) as owner_c:
        sess_o = await register(
            owner_c, name="Owner", email="own.rev@example.com", org="Rev Org"
        )
        member_c, sess_m = await _invite_member(
            owner_c, sess_o, email="mem.rev@example.com", tmp_app=cache_app
        )
        try:
            col = await create_collection(owner_c, sess_o, name="Secret")
            doc = await upload(
                owner_c,
                sess_o,
                collection_id=col["id"],
                filename="secret.txt",
                content=b"Project falcon secret key rotation every 30 days.",
            )
            # Restrict permissions to owner only, then grant READ explicitly to member
            perm_put = await owner_c.put(
                f"/documents/{doc['id']}/permissions",
                json={"scope": "users", "targets": [sess_o["user"]["id"]]},
                headers=auth(sess_o),
            )
            assert perm_put.status_code == 200
            doc_id = uuid.UUID(doc["id"])

            gr = await owner_c.post(
                f"/api/v1/documents/{doc['id']}/grant-access",
                json={"user_id": sess_m["user"]["id"], "permission_level": "READ"},
                headers=auth(sess_o),
            )
            assert gr.status_code == 200

            # Populate retrieval cache
            r1 = await member_c.post(
                "/api/v1/search/retrieve",
                json={"query": "falcon key rotation", "top_k": 5},
                headers=auth(sess_m),
            )
            assert r1.status_code == 200 and {h["documentId"] for h in r1.json()} == {doc["id"]}

            # Revoke via RELE API -> immediately blocked
            rev = await owner_c.post(
                f"/api/v1/documents/{doc['id']}/revoke-access",
                json={"user_id": sess_m["user"]["id"], "reason": "No longer on project"},
                headers=auth(sess_o),
            )
            assert rev.status_code == 200
            r_after = await member_c.post(
                "/api/v1/search/retrieve",
                json={"query": "falcon key rotation", "top_k": 5},
                headers=auth(sess_m),
            )
            assert r_after.status_code == 200 and r_after.json() == []

            # Re-grant and warm cache again, then revoke DIRECTLY in DB bypassing cache invalidation
            gr2 = await owner_c.post(
                f"/api/v1/documents/{doc['id']}/grant-access",
                json={"user_id": sess_m["user"]["id"], "permission_level": "READ"},
                headers=auth(sess_o),
            )
            assert gr2.status_code == 200
            r2 = await member_c.post(
                "/api/v1/search/retrieve",
                json={"query": "falcon key rotation", "top_k": 5},
                headers=auth(sess_m),
            )
            assert r2.status_code == 200 and {h["documentId"] for h in r2.json()} == {doc["id"]}

            async with cache_app.state.session_factory() as db:
                await db.execute(
                    update(DocumentPermission)
                    .where(
                        DocumentPermission.document_id == doc_id,
                        DocumentPermission.user_id == uuid.UUID(sess_m["user"]["id"]),
                    )
                    .values(status="REVOKED")
                )
                await db.commit()

            # PostgreSQL live check inside get_authorized fails closed even with warm cache entry!
            r_db_rev = await member_c.post(
                "/api/v1/search/retrieve",
                json={"query": "falcon key rotation", "top_k": 5},
                headers=auth(sess_m),
            )
            assert r_db_rev.status_code == 200 and r_db_rev.json() == []
        finally:
            await member_c.__aexit__(None, None, None)


async def test_search_retrieval_cache_never_stores_restricted_classification(cache_app):
    async with make_client(cache_app) as owner_c:
        sess = await register(
            owner_c, name="Alice", email="alice.restricted@example.com", org="Restricted Org"
        )
        col = await create_collection(owner_c, sess, name="Board")
        doc = await upload(
            owner_c,
            sess,
            collection_id=col["id"],
            filename="board_restricted.txt",
            content=b"Restricted acquisition merger terms for Q4.",
            classification="restricted",
        )
        resp = await owner_c.post(
            "/api/v1/search/retrieve",
            json={"query": "acquisition merger terms", "top_k": 5},
            headers=auth(sess),
        )
        assert resp.status_code == 200
        assert {h["documentId"] for h in resp.json()} == {doc["id"]}
        assert cache_app.state.rele_cache.stats()["entries"] == 0


# ----------------------------------------------------------- answer + SSE cache
async def test_chat_verified_answer_cache_skips_llm_and_keeps_lineage(cache_app, monkeypatch):
    llm_calls = 0
    search_calls = 0
    orig_search = QdrantVectorStore.search

    async def spy_search(self, **kwargs):
        nonlocal search_calls
        search_calls += 1
        return await orig_search(self, **kwargs)

    class SpyProvider:
        model = "llama-3.1-8b-instant"

        def __init__(self, settings, **_kwargs):
            self.settings = settings

        async def generate(self, **kwargs):
            nonlocal llm_calls
            llm_calls += 1
            return GenerationResult(
                content="Employees receive 20 days of annual leave [1].",
                model=self.model,
                token_count=16,
                latency_ms=15,
            )

        async def stream(self, **kwargs):
            nonlocal llm_calls
            llm_calls += 1
            yield LLMStreamChunk(
                delta="Employees receive 20 days of annual leave [1].", model=self.model
            )
            yield LLMStreamChunk(done=True, model=self.model, token_count=16, latency_ms=15)

    monkeypatch.setattr(QdrantVectorStore, "search", spy_search)
    monkeypatch.setitem(_LLM_PROVIDERS, "groq", SpyProvider)

    async with make_client(cache_app) as client:
        sess = await register(
            client, name="Alice", email="alice.ans@example.com", org="Answer Org"
        )
        col = await create_collection(client, sess, name="Policies")
        doc = await upload(
            client,
            sess,
            collection_id=col["id"],
            filename="leave.txt",
            content=b"Full-time employees receive 20 days of annual leave each year.",
            classification="internal",
        )
        conv = await create_conversation(client, sess, collection_id=col["id"])

        # 1st question: full retrieval + LLM + CLEVE validation -> populates answer cache
        r1 = await client.post(
            f"/chat/conversations/{conv['id']}/messages",
            json={"role": "user", "content": "How many days of annual leave?"},
            headers=auth(sess),
        )
        assert r1.status_code == 201, r1.text
        b1 = r1.json()
        assert b1["citations"] and b1["citations"][0]["documentId"] == doc["id"]
        assert b1["claims"] and all(c["cleveStatus"] == "SUPPORTED" for c in b1["claims"])
        assert llm_calls == 1
        assert search_calls == 1

        # 2nd identical blocking question -> Answer Cache HIT! (LLM & Qdrant skipped)
        r2 = await client.post(
            f"/chat/conversations/{conv['id']}/messages",
            json={"role": "user", "content": "  how many days of annual leave? "},
            headers=auth(sess),
        )
        assert r2.status_code == 201, r2.text
        b2 = r2.json()
        assert b2["id"] != b1["id"]
        assert b2["content"] == b1["content"]
        assert b2["citations"][0]["documentId"] == doc["id"]
        assert llm_calls == 1
        assert search_calls == 1

        # 3rd identical question via SSE -> Answer Cache HIT on streaming path too!
        r3 = await client.post(
            f"/chat/conversations/{conv['id']}/messages/stream",
            json={"role": "user", "content": "How many days of annual leave?"},
            headers=auth(sess),
        )
        assert r3.status_code == 200
        events = _parse_sse(r3.text)
        assert events[0][0] == "status" and events[0][1]["cached"] is True
        assert any(ev[0] == "token" and ev[1]["provisional"] is False for ev in events)
        done = [ev for ev in events if ev[0] == "done"][0][1]
        assert done["cached"] is True and done["verified"] is True
        assert done["message"]["citations"][0]["documentId"] == doc["id"]
        assert llm_calls == 1
        assert search_calls == 1

    # All 3 assistant answers kept independent RELE lineage + claim records + audit trail
    async with cache_app.state.session_factory() as db:
        lin_cnt = (
            await db.execute(select(func.count()).select_from(AnswerEvidenceLineage))
        ).scalar_one()
        clm_cnt = (
            await db.execute(select(func.count()).select_from(AnswerClaim))
        ).scalar_one()
        audits = (
            await db.execute(select(AuditLog).where(AuditLog.action == "QUERY"))
        ).scalars().all()
    assert lin_cnt >= 3
    assert clm_cnt >= 3
    assert any((a.metadata_ or {}).get("cache_hit") == "answer" for a in audits)


async def test_chat_answer_cache_skips_confidential_and_conflicts(cache_app, monkeypatch):
    llm_calls = 0

    class ConfidentialSpyProvider:
        model = "llama-3.1-8b-instant"

        def __init__(self, settings, **_kwargs):
            self.settings = settings

        async def generate(self, **kwargs):
            nonlocal llm_calls
            llm_calls += 1
            return GenerationResult(
                content="Budget allocation is 50 million [1].",
                model=self.model,
                token_count=12,
                latency_ms=10,
            )

    monkeypatch.setitem(_LLM_PROVIDERS, "groq", ConfidentialSpyProvider)

    async with make_client(cache_app) as client:
        sess = await register(
            client, name="Alice", email="alice.conf@example.com", org="Conf Org"
        )
        col = await create_collection(client, sess, name="Finance")
        doc = await upload(
            client,
            sess,
            collection_id=col["id"],
            filename="budget.txt",
            content=b"Confidential Q4 budget allocation is 50 million dollars.",
            classification="confidential",
        )
        conv = await create_conversation(client, sess, collection_id=col["id"])

        for expected_calls in (1, 2):
            resp = await client.post(
                f"/chat/conversations/{conv['id']}/messages",
                json={"role": "user", "content": "What is the budget allocation?"},
                headers=auth(sess),
            )
            assert resp.status_code == 201
            assert llm_calls == expected_calls

        # Now switch doc to internal, add an OPEN KnowledgeConflict -> must NOT cache answer
        async with cache_app.state.session_factory() as db:
            doc_id = uuid.UUID(doc["id"])
            tenant_row = (
                await db.execute(select(Document.tenant_id).where(Document.id == doc_id))
            ).scalar_one()
            await db.execute(
                update(Document).where(Document.id == doc_id).values(classification="internal")
            )
            db.add(
                KnowledgeConflict(
                    tenant_id=tenant_row,
                    topic_key="budget",
                    claim_topic="budget",
                    doc_a_id=doc_id,
                    doc_b_id=None,
                    statement_a="Budget is 50 million.",
                    statement_b="Budget is 60 million.",
                    value_a="50",
                    value_b="60",
                    severity="HIGH",
                    review_status="OPEN",
                )
            )
            await db.commit()

        await client.post(
            f"/chat/conversations/{conv['id']}/messages",
            json={"role": "user", "content": "What is the budget allocation?"},
            headers=auth(sess),
        )
        await client.post(
            f"/chat/conversations/{conv['id']}/messages",
            json={"role": "user", "content": "What is the budget allocation?"},
            headers=auth(sess),
        )
        assert llm_calls == 4


# ----------------------------------------------------------- lifecycle invalidation
async def test_cache_invalidation_on_reingest_kbpde_update_and_user_removal(cache_app, monkeypatch):
    llm_calls = 0

    class DynamicAnswerProvider:
        model = "llama-3.1-8b-instant"

        def __init__(self, settings, **_kwargs):
            self.settings = settings

        async def generate(self, **kwargs):
            nonlocal llm_calls
            llm_calls += 1
            ctx_text = " ".join(c.text for c in kwargs.get("context", []))
            if "25 days" in ctx_text:
                return GenerationResult(
                    content="Employees receive 25 days of annual leave [1].",
                    model=self.model,
                    token_count=14,
                    latency_ms=10,
                )
            return GenerationResult(
                content="Employees receive 20 days of annual leave [1].",
                model=self.model,
                token_count=14,
                latency_ms=10,
            )

    monkeypatch.setitem(_LLM_PROVIDERS, "groq", DynamicAnswerProvider)

    async with make_client(cache_app) as owner:
        sess_o = await register(
            owner, name="Owner", email="own.inv@example.com", org="Invalidation Org"
        )
        member, sess_m = await _invite_member(
            owner, sess_o, email="mem.inv@example.com", tmp_app=cache_app
        )
        try:
            col = await create_collection(owner, sess_o, name="HR")
            doc = await upload(
                owner,
                sess_o,
                collection_id=col["id"],
                filename="leave.txt",
                content=b"Employees receive 20 days of annual leave.",
            )
            conv_m = await create_conversation(member, sess_m, collection_id=col["id"])

            # 1) Warm member answer + retrieval caches
            r1 = await member.post(
                f"/chat/conversations/{conv_m['id']}/messages",
                json={"role": "user", "content": "How many days of annual leave?"},
                headers=auth(sess_m),
            )
            assert r1.status_code == 201 and "20 days" in r1.json()["content"]
            assert llm_calls == 1

            # 2) Re-ingest v2 -> cache invalidated & fresh v2 answer generated
            re_up = await owner.post(
                f"/documents/{doc['id']}/content",
                files={
                    "file": (
                        "leave.txt",
                        b"Employees receive 25 days of annual leave.",
                        "text/plain",
                    )
                },
                headers=auth(sess_o),
            )
            assert re_up.status_code == 200
            r2 = await member.post(
                f"/chat/conversations/{conv_m['id']}/messages",
                json={"role": "user", "content": "How many days of annual leave?"},
                headers=auth(sess_m),
            )
            assert r2.status_code == 201 and "25 days" in r2.json()["content"]
            assert llm_calls == 2

            # 3) Metadata PATCH invalidates caches cleanly
            before_inv = cache_app.state.rele_cache.stats()["invalidations"]
            patch = await owner.patch(
                f"/documents/{doc['id']}",
                json={"name": "Leave Policy v2"},
                headers=auth(sess_o),
            )
            assert patch.status_code == 200
            assert cache_app.state.rele_cache.stats()["invalidations"] > before_inv

            # 4) KBPDE Quarantine invalidates & excludes document immediately
            q_resp = await owner.post(
                f"/api/v1/security/kb/documents/{doc['id']}/review",
                json={"action": "quarantine", "note": "Suspicious edit"},
                headers=auth(sess_o),
            )
            assert q_resp.status_code == 200
            sr = await member.post(
                "/api/v1/search/retrieve",
                json={"query": "annual leave", "top_k": 5},
                headers=auth(sess_m),
            )
            assert sr.status_code == 200 and sr.json() == []

            # Approve via KBPDE -> tenant invalidated & member retrieves again
            ap_resp = await owner.post(
                f"/api/v1/security/kb/documents/{doc['id']}/review",
                json={"action": "approve", "note": "Verified HR update"},
                headers=auth(sess_o),
            )
            assert ap_resp.status_code == 200
            sr2 = await member.post(
                "/api/v1/search/retrieve",
                json={"query": "annual leave", "top_k": 5},
                headers=auth(sess_m),
            )
            assert sr2.status_code == 200 and {h["documentId"] for h in sr2.json()} == {doc["id"]}

            # 5) Removing user invalidates user's cache and blocks further access
            before_rm = cache_app.state.rele_cache.stats()["invalidations"]
            rm = await owner.delete(
                f"/users/{sess_m['user']['id']}",
                headers=auth(sess_o),
            )
            assert rm.status_code == 204
            assert cache_app.state.rele_cache.stats()["invalidations"] > before_rm
            sr_removed = await member.post(
                "/api/v1/search/retrieve",
                json={"query": "annual leave", "top_k": 5},
                headers=auth(sess_m),
            )
            assert sr_removed.status_code in (401, 403)
        finally:
            await member.__aexit__(None, None, None)
