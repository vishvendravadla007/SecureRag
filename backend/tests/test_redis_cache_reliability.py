"""Phase 7D-B regression tests: Redis reliability, distributed epochs & search versions."""

from __future__ import annotations

import asyncio
import logging
import time
import uuid

import pytest_asyncio
from sqlalchemy import delete, update

import app.services.rele_cache as rele_cache_mod
from app.core.config import Settings
from app.db.database import create_all, drop_all
from app.main import create_app
from app.models import Document, DocumentPermission
from app.services.ingestion.vector_store import QdrantVectorStore
from app.services.rag.base import RetrievedChunk
from app.services.rele_cache import ReleCacheService
from tests.conftest import auth, create_collection, make_client, register
from tests.test_chat_generation import upload
from tests.test_safe_caching import _invite_member

TEST_JWT = "test-secret-key-phase7db-redis-32bytes"


class FakeRedisBackend:
    """Shared async in-memory Redis double supporting fault & delay injection."""

    def __init__(self) -> None:
        self.kv: dict[str, int] = {}
        self.mget_calls = 0
        self.incr_calls = 0
        self.closed_count = 0
        self.fail_mode: str | None = None  # "error" | "timeout" | None
        self.delay_seconds: float = 0.0

    async def _maybe_fault(self) -> None:
        if self.delay_seconds > 0:
            await asyncio.sleep(self.delay_seconds)
        if self.fail_mode == "error":
            raise ConnectionError("Simulated Redis outage")
        if self.fail_mode == "timeout":
            raise TimeoutError("Simulated Redis timeout")

    async def mget(self, keys: list[str]) -> list[str | None]:
        self.mget_calls += 1
        await self._maybe_fault()
        return [str(self.kv[k]) if k in self.kv else None for k in keys]

    async def incr(self, key: str) -> int:
        self.incr_calls += 1
        await self._maybe_fault()
        self.kv[key] = self.kv.get(key, 0) + 1
        return self.kv[key]

    async def aclose(self) -> None:
        self.closed_count += 1


def _redis_settings(redis_url: str = "redis://cache.internal:6379/0") -> Settings:
    return Settings(
        _env_file=None,
        app_env="test",
        jwt_secret_key=TEST_JWT,
        database_url="sqlite+aiosqlite:///:memory:",
        redis_url=redis_url,
        qdrant_url=":memory:",
    )


@pytest_asyncio.fixture
async def search_cache_app(tmp_path):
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


async def _allow_all(doc_ids: list[str]) -> set[str]:
    return set(doc_ids)


# ------------------------------------------------------------ Redis reliability
async def test_redis_unavailable_on_connect_enters_cooldown_without_secret_leak(caplog):
    connect_attempts = 0
    secret_url = "redis://default:SUPER_SECRET_PASS_991@private-redis.invalid:6379/0"

    def broken_factory(_url: str):
        nonlocal connect_attempts
        connect_attempts += 1
        raise ConnectionError(f"cannot reach {secret_url}")

    cache = ReleCacheService(
        _redis_settings(secret_url),
        redis_base_cooldown_seconds=5.0,
        redis_max_cooldown_seconds=60.0,
        redis_client_factory=broken_factory,
    )
    with caplog.at_level(logging.DEBUG, logger="securerag.rele.cache"):
        for _ in range(5):
            await cache.invalidate_document(tenant_id="t1", document_id="d1")
            await cache.put(
                tenant_id="t1",
                user_id="u1",
                key="k1",
                value=["v"],
                document_ids=["d1"],
            )

    assert connect_attempts == 1
    stats = cache.stats()
    assert stats["redis_failures"] == 1
    assert stats["redis_skipped_cooldown"] >= 8
    assert stats["entries"] == 0
    assert "SUPER_SECRET_PASS_991" not in caplog.text
    assert "private-redis.invalid" not in caplog.text


async def test_redis_timeout_is_bounded_and_never_hangs():
    backend = FakeRedisBackend()
    backend.delay_seconds = 2.0  # slower than 0.08s socket timeout

    cache = ReleCacheService(
        _redis_settings(),
        redis_connect_timeout_seconds=0.08,
        redis_socket_timeout_seconds=0.08,
        redis_base_cooldown_seconds=5.0,
        redis_client_factory=lambda _u: backend,
    )
    started = time.monotonic()
    await cache.invalidate_tenant(tenant_id="t1")
    elapsed = time.monotonic() - started

    assert elapsed < 0.5
    assert cache.stats()["redis_failures"] == 1
    assert backend.closed_count == 1


async def test_redis_exponential_backoff_and_recovery(monkeypatch):
    now = 1000.0
    monkeypatch.setattr(rele_cache_mod.time, "monotonic", lambda: now)

    backend = FakeRedisBackend()
    backend.fail_mode = "error"
    created_clients = 0

    def factory(_url: str):
        nonlocal created_clients
        created_clients += 1
        return backend

    cache = ReleCacheService(
        _redis_settings(),
        redis_base_cooldown_seconds=2.0,
        redis_max_cooldown_seconds=10.0,
        redis_client_factory=factory,
    )

    # Failure 1 -> cooldown = 2s (2 * 2^0)
    await cache.invalidate_document(tenant_id="t1", document_id="d1")
    assert cache.stats()["redis_failures"] == 1
    assert created_clients == 1

    # During 2s cooldown, operations skip Redis immediately (no new connects)
    now += 1.0
    await cache.put(tenant_id="t1", user_id="u1", key="k", value=["v"], document_ids=["d1"])
    assert cache.stats()["redis_skipped_cooldown"] == 1
    assert created_clients == 1

    # Advance past 2s cooldown -> Failure 2 -> cooldown = 4s (2 * 2^1)
    now += 1.5
    await cache.invalidate_document(tenant_id="t1", document_id="d1")
    assert cache.stats()["redis_failures"] == 2
    assert created_clients == 2

    # Advance 3s (< 4s cooldown) -> still skipped!
    now += 3.0
    await cache.invalidate_document(tenant_id="t1", document_id="d1")
    assert cache.stats()["redis_skipped_cooldown"] == 2
    assert created_clients == 2

    # Advance past 4s cooldown & restore Redis -> clean recovery
    now += 1.5
    backend.fail_mode = None
    await cache.put(tenant_id="t1", user_id="u1", key="k", value=["v"], document_ids=["d1"])
    got = await cache.get_authorized(
        tenant_id="t1", user_id="u1", key="k", authorize_fn=_allow_all
    )
    assert got == ["v"]
    assert created_clients == 3
    await cache.aclose()


# ------------------------------------------- Distributed epoch & fallback checks
async def test_multi_worker_epoch_invalidation_across_tenant_user_and_doc():
    shared_redis = FakeRedisBackend()
    worker_a = ReleCacheService(_redis_settings(), redis_client_factory=lambda _u: shared_redis)
    worker_b = ReleCacheService(_redis_settings(), redis_client_factory=lambda _u: shared_redis)

    # Worker B populates local cache stamped with current Redis epochs
    await worker_b.put(
        tenant_id="t1", user_id="u1", key="k_doc", value=["doc_v1"], document_ids=["d1"]
    )
    assert await worker_b.get_authorized(
        tenant_id="t1", user_id="u1", key="k_doc", authorize_fn=_allow_all
    ) == ["doc_v1"]

    # 1) Document invalidation on Worker A immediately invalidates Worker B's read
    await worker_a.invalidate_document(tenant_id="t1", document_id="d1")
    assert await worker_b.get_authorized(
        tenant_id="t1", user_id="u1", key="k_doc", authorize_fn=_allow_all
    ) is None

    # 2) User invalidation on Worker A invalidates Worker B's read
    await worker_b.put(
        tenant_id="t1", user_id="u1", key="k_user", value=["u_val"], document_ids=["d2"]
    )
    await worker_a.invalidate_user(tenant_id="t1", user_id="u1")
    assert await worker_b.get_authorized(
        tenant_id="t1", user_id="u1", key="k_user", authorize_fn=_allow_all
    ) is None

    # 3) Tenant invalidation on Worker A invalidates Worker B's read
    await worker_b.put(
        tenant_id="t1", user_id="u2", key="k_ten", value=["t_val"], document_ids=["d3"]
    )
    await worker_a.invalidate_tenant(tenant_id="t1")
    assert await worker_b.get_authorized(
        tenant_id="t1", user_id="u2", key="k_ten", authorize_fn=_allow_all
    ) is None


async def test_redis_outage_disables_distributed_reuse_fail_closed(monkeypatch):
    now = 2000.0
    monkeypatch.setattr(rele_cache_mod.time, "monotonic", lambda: now)

    shared_redis = FakeRedisBackend()
    cache = ReleCacheService(
        _redis_settings(),
        redis_base_cooldown_seconds=5.0,
        redis_client_factory=lambda _u: shared_redis,
    )
    await cache.put(
        tenant_id="t1", user_id="u1", key="k1", value=["cached"], document_ids=["d1"]
    )
    assert await cache.get_authorized(
        tenant_id="t1", user_id="u1", key="k1", authorize_fn=_allow_all
    ) == ["cached"]

    # Redis goes down mid-flight -> get_authorized fails closed and clears stale entries
    shared_redis.fail_mode = "error"
    assert await cache.get_authorized(
        tenant_id="t1", user_id="u1", key="k1", authorize_fn=_allow_all
    ) is None
    assert cache.stats()["entries"] == 0

    # Putting during Redis outage does NOT store unverified distributed entries
    await cache.put(
        tenant_id="t1", user_id="u1", key="k2", value=["unsafe"], document_ids=["d1"]
    )
    assert cache.stats()["entries"] == 0
    assert await cache.get_authorized(
        tenant_id="t1", user_id="u1", key="k2", authorize_fn=_allow_all
    ) is None


# -------------------------------------- Search retrieval version & authz checks
async def test_search_retrieval_version_validation_revocation_and_deletion(
    search_cache_app, monkeypatch
):
    search_calls = 0
    orig_search = QdrantVectorStore.search

    async def spy_search(self, **kwargs):
        nonlocal search_calls
        search_calls += 1
        return await orig_search(self, **kwargs)

    monkeypatch.setattr(QdrantVectorStore, "search", spy_search)

    async with make_client(search_cache_app) as owner, make_client(search_cache_app) as outsider:
        sess_o = await register(
            owner, name="Owner", email="own.ver@example.com", org="Version Org"
        )
        sess_out = await register(
            outsider, name="Outsider", email="out.ver@example.com", org="Other Org"
        )
        member, sess_m = await _invite_member(
            owner, sess_o, email="mem.ver@example.com", tmp_app=search_cache_app
        )
        try:
            col = await create_collection(owner, sess_o, name="Policies")
            doc = await upload(
                owner,
                sess_o,
                collection_id=col["id"],
                filename="policy.txt",
                content=b"Travel reimbursement allowance is 75 dollars per day.",
            )
            doc_uuid = uuid.UUID(doc["id"])

            # 1) Cold retrieval -> populates version-stamped cache
            r1 = await member.post(
                "/api/v1/search/retrieve",
                json={"query": "travel reimbursement allowance", "top_k": 5},
                headers=auth(sess_m),
            )
            assert r1.status_code == 200
            assert {h["documentId"] for h in r1.json()} == {doc["id"]}
            assert search_calls == 1

            # 2) Matching DB version -> reuses cache without calling Qdrant
            r2 = await member.post(
                "/api/v1/search/retrieve",
                json={"query": "travel reimbursement allowance", "top_k": 5},
                headers=auth(sess_m),
            )
            assert r2.status_code == 200
            assert {h["documentId"] for h in r2.json()} == {doc["id"]}
            assert search_calls == 1

            # 3) Outsider tenant never sees cached hits
            r_out = await outsider.post(
                "/api/v1/search/retrieve",
                json={"query": "travel reimbursement allowance", "top_k": 5},
                headers=auth(sess_out),
            )
            assert r_out.status_code == 200 and r_out.json() == []
            assert search_calls == 2

            # 4) Bump Document.version_number directly in DB (bypassing cache invalidation)
            #    -> version check inside search.py MUST reject stale cache & re-search!
            async with search_cache_app.state.session_factory() as db:
                await db.execute(
                    update(Document).where(Document.id == doc_uuid).values(version_number=2)
                )
                await db.commit()

            r3 = await member.post(
                "/api/v1/search/retrieve",
                json={"query": "travel reimbursement allowance", "top_k": 5},
                headers=auth(sess_m),
            )
            assert r3.status_code == 200
            assert {h["documentId"] for h in r3.json()} == {doc["id"]}
            assert search_calls == 3

            # 5) Inject an unversioned legacy/raw chunk list directly into cache -> MUST reject!
            from app.services.rag.answer import build_retrieval_cache_key

            s = search_cache_app.state.settings
            raw_key = build_retrieval_cache_key(
                tenant_id=sess_m["user"]["organizationId"],
                user_id=sess_m["user"]["id"],
                role=sess_m["user"]["role"],
                query="travel reimbursement allowance",
                top_k=5,
                retrieval_mode=s.retrieval_mode,
                reranker_provider=getattr(s, "reranker_provider", None),
                rerank_top_k=s.reranker_top_k,
                reranker_max_candidates=s.reranker_max_candidates,
                embedding_provider=s.embedding_provider,
            )
            await search_cache_app.state.rele_cache.put(
                tenant_id=sess_m["user"]["organizationId"],
                user_id=sess_m["user"]["id"],
                key=raw_key,
                value=[
                    RetrievedChunk(
                        text="Unversioned stale",
                        score=0.9,
                        document_id=doc["id"],
                        chunk_id="fake-unversioned",
                    )
                ],
                document_ids=[doc["id"]],
            )
            r_unver = await member.post(
                "/api/v1/search/retrieve",
                json={"query": "travel reimbursement allowance", "top_k": 5},
                headers=auth(sess_m),
            )
            assert r_unver.status_code == 200
            assert search_calls == 4
            assert all(h["chunkId"] != "fake-unversioned" for h in r_unver.json())

            # 6) Revoking permission directly in DB blocks cached search results
            async with search_cache_app.state.session_factory() as db:
                db.add(
                    DocumentPermission(
                        tenant_id=uuid.UUID(sess_m["user"]["organizationId"]),
                        document_id=doc_uuid,
                        user_id=uuid.UUID(sess_m["user"]["id"]),
                        permission_level="READ",
                        status="REVOKED",
                    )
                )
                await db.commit()

            r_rev = await member.post(
                "/api/v1/search/retrieve",
                json={"query": "travel reimbursement allowance", "top_k": 5},
                headers=auth(sess_m),
            )
            assert r_rev.status_code == 200 and r_rev.json() == []

            # 7) Deleting document directly in DB prevents owner from retrieving stale cache
            r_own = await owner.post(
                "/api/v1/search/retrieve",
                json={"query": "travel reimbursement allowance", "top_k": 5},
                headers=auth(sess_o),
            )
            assert r_own.status_code == 200 and {h["documentId"] for h in r_own.json()} == {
                doc["id"]
            }
            async with search_cache_app.state.session_factory() as db:
                await db.execute(delete(Document).where(Document.id == doc_uuid))
                await db.commit()

            r_deleted = await owner.post(
                "/api/v1/search/retrieve",
                json={"query": "travel reimbursement allowance", "top_k": 5},
                headers=auth(sess_o),
            )
            assert r_deleted.status_code == 200 and r_deleted.json() == []
        finally:
            await member.__aexit__(None, None, None)
