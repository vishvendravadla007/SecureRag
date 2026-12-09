"""Comprehensive automated tests for Cross-Tenant Information Leakage Detection (CTILD)."""

from __future__ import annotations

import time
import uuid

import pytest_asyncio

from app.core.config import Settings
from app.db.database import create_all, drop_all
from app.main import create_app
from app.services.ingestion.vector_store import QdrantVectorStore
from app.services.rag import get_embedding_service
from tests.conftest import auth, create_collection, make_client, register


@pytest_asyncio.fixture
async def ctild_app(tmp_path):
    application = create_app(
        Settings(
            _env_file=None,
            app_env="test",
            jwt_secret_key="ctild-test-secret-key-not-for-production",
            database_url="sqlite+aiosqlite:///:memory:",
            qdrant_url=":memory:",
            storage_dir=str(tmp_path / "uploads"),
            retrieval_mode="hybrid",
            llm_provider="",
            llm_api_key="",
            llm_model="",
            ctild_alert_threshold=3,
            platform_admin_emails="platform-sec@example.com",
        )
    )
    await create_all(application.state.engine)
    yield application
    await drop_all(application.state.engine)
    await application.state.engine.dispose()


async def test_cross_tenant_probe_detection_and_escalation_alert(ctild_app):
    async with make_client(ctild_app) as c_a, make_client(ctild_app) as c_b:
        sess_a = await register(
            c_a, name="Alice", email="alice-a@example.com", org="Tenant A"
        )
        sess_b = await register(
            c_b, name="Bob", email="bob-b@example.com", org="Tenant B"
        )
        tenant_b_id = sess_b["user"]["organizationId"]

        # Create confidential assets inside Tenant B
        col_b = await create_collection(c_b, sess_b, name="B Secrets")
        up_b = await c_b.post(
            "/documents/upload",
            files={"file": ("secret-b.txt", b"Tenant B proprietary payroll data.", "text/plain")},
            data={"collection_id": col_b["id"], "classification": "restricted"},
            headers=auth(sess_b),
        )
        doc_b_id = up_b.json()["id"]
        convo_b = await c_b.post(
            "/chat/conversations",
            json={"title": "B Chat"},
            headers=auth(sess_b),
        )
        convo_b_id = convo_b.json()["id"]

        # Probe 1: spoof X-Tenant-Id header to Tenant B
        h_spoof = {**auth(sess_a), "X-Tenant-Id": tenant_b_id}
        p1 = await c_a.get("/documents", headers=h_spoof)
        assert p1.status_code == 403

        # Probe 2: enumerate foreign document UUID (must return generic 404, identical to missing)
        p2 = await c_a.get(f"/documents/{doc_b_id}", headers=auth(sess_a))
        p_missing = await c_a.get(f"/documents/{uuid.uuid4()}", headers=auth(sess_a))
        assert p2.status_code == 404
        assert p2.json()["detail"] == p_missing.json()["detail"]

        # Probe 3: enumerate foreign conversation UUID -> triggers REPEATED_ENUMERATION_ALERT (>=3)
        p3 = await c_a.get(f"/chat/conversations/{convo_b_id}", headers=auth(sess_a))
        assert p3.status_code == 404

        # Tenant A admin sees Tenant A's outbound probe log + critical escalation alert
        ov_a = await c_a.get("/security/isolation/overview", headers=auth(sess_a))
        assert ov_a.status_code == 200
        body_a = ov_a.json()
        event_types = {ev["eventType"] for ev in body_a["events"]}
        assert "TENANT_HEADER_DENIED" in event_types
        assert "FOREIGN_RESOURCE_PROBE" in event_types
        assert "REPEATED_ENUMERATION_ALERT" in event_types
        assert body_a["alertCount"] >= 1

        # Tenant B sees inbound probes against Tenant B WITHOUT harvesting Tenant A email
        ov_b = await c_b.get("/security/isolation/overview", headers=auth(sess_b))
        assert ov_b.status_code == 200
        body_b = ov_b.json()
        assert body_b["totalEvents"] >= 1
        for ev in body_b["events"]:
            if ev["tenantId"] != tenant_b_id:
                assert ev["userEmail"] == "[external principal]"
                assert ev["userId"] is None


async def test_qdrant_vector_store_drops_mismatched_tenant_payload():
    """Defense-in-depth: even if Qdrant returns a mismatched payload, CTILD drops it."""
    from qdrant_client import models

    store = QdrantVectorStore(url=":memory:", collection="ctild-leak-check")
    vec = [0.25] * 16
    doc_b_id = str(uuid.uuid4())
    chunk_b_id = str(uuid.uuid4())
    await store.upsert_chunks(
        vectors=[vec],
        payloads=[
            {
                "tenant_id": "tenant-b",
                "document_id": doc_b_id,
                "chunk_id": chunk_b_id,
                "chunk_index": 0,
                "page": 1,
                "filename": "b.txt",
                "text": "Cross-tenant secret text",
            }
        ],
        vector_size=16,
    )

    class _LeakClient:
        """Simulates a buggy vector backend ignoring tenant_id filter."""

        def __init__(self, inner):
            self._inner = inner

        def collection_exists(self, name):
            return self._inner.collection_exists(name)

        def query_points(self, *, collection_name, query, limit, query_filter, with_payload):
            # Ignore filter intentionally to test CTILD post-filter guard!
            return self._inner.query_points(
                collection_name=collection_name,
                query=query,
                limit=limit,
                query_filter=models.Filter(must=[]),
                with_payload=with_payload,
            )

    leaky_store = QdrantVectorStore(url=":memory:", collection=store._collection)
    leaky_store._client = _LeakClient(store._client)
    hits = await leaky_store.search(vector=vec, tenant_id="tenant-a", top_k=5)
    assert hits == []


async def test_platform_admin_scope_vs_tenant_admin_and_full_4engine_pipeline(ctild_app):
    async with (
        make_client(ctild_app) as c_a,
        make_client(ctild_app) as c_plat,
    ):
        sess_a = await register(c_a, name="Admin A", email="admin-a@example.com", org="Org A")
        sess_plat = await register(
            c_plat,
            name="Platform Sec",
            email="platform-sec@example.com",
            org="Platform Ops",
        )

        # Non-platform tenant admin CANNOT request global cross-tenant telemetry
        denied = await c_a.get(
            "/security/isolation/overview?scope=global", headers=auth(sess_a)
        )
        assert denied.status_code == 403

        # Trigger cross-tenant probe from Admin A toward Platform Ops
        await c_a.get(
            "/documents",
            headers={**auth(sess_a), "X-Tenant-Id": sess_plat["user"]["organizationId"]},
        )

        # Platform admin CAN read global telemetry unmasked
        allowed = await c_plat.get(
            "/security/isolation/overview?scope=global", headers=auth(sess_plat)
        )
        assert allowed.status_code == 200
        assert allowed.json()["scopeApplied"] == "global"
        assert allowed.json()["isPlatformAdmin"] is True
        assert allowed.json()["totalEvents"] >= 1

        # Live CTILD boundary self-check passes
        self_check = await c_a.post("/security/isolation/self-check", headers=auth(sess_a))
        assert self_check.status_code == 200
        assert self_check.json()["status"] == "PASS"
        assert self_check.json()["checksPassed"] == self_check.json()["checksRun"]

        # End-to-end timed multi-engine security pipeline (KBPDE -> Search -> Self-check -> DDVE)
        started = time.perf_counter()
        col_a = await create_collection(c_a, sess_a, name="E2E")
        up = await c_a.post(
            "/documents/upload",
            files={
                "file": (
                    "policy-e2e.txt",
                    b"Remote work stipend is 500 USD per year across engineering.",
                    "text/plain",
                )
            },
            data={"collection_id": col_a["id"], "classification": "internal"},
            headers=auth(sess_a),
        )
        assert up.status_code == 201
        doc_id = up.json()["id"]

        embedder = get_embedding_service(ctild_app.state.settings)
        qvec = await embedder.embed_query("remote work stipend")
        vec_hits = await ctild_app.state.vector_store.search(
            vector=qvec, tenant_id=sess_a["user"]["organizationId"], top_k=5
        )
        assert any(h.document_id == doc_id for h in vec_hits)

        ddve_res = await c_a.post(
            f"/security/deletions/documents/{doc_id}", headers=auth(sess_a)
        )
        assert ddve_res.status_code == 200
        assert ddve_res.json()["status"] == "VERIFIED_DELETED"
        elapsed_ms = (time.perf_counter() - started) * 1000.0
        assert elapsed_ms < 5000.0
