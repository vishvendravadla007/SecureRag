"""Comprehensive RELE security, reliability, lineage, and performance tests."""

from __future__ import annotations

import time
import uuid

import pytest
import pytest_asyncio
from sqlalchemy import func, select

from app.core.config import Settings
from app.db.database import create_all, drop_all
from app.main import create_app
from app.models import (
    AnswerClaim,
    AnswerEvidenceLineage,
    AuditLog,
    ClaimEvidenceLink,
    DocumentPermission,
    RevocationEvent,
)
from app.services.rag import _LLM_PROVIDERS
from app.services.rag.base import GenerationResult
from app.services.rele_cache import ReleCacheService
from app.services.rele_worker import RevocationOutboxProcessor
from tests.conftest import (
    auth,
    create_collection,
    make_client,
    register,
)


@pytest_asyncio.fixture
async def rele_app(tmp_path):
    application = create_app(
        Settings(
            _env_file=None,
            app_env="test",
            jwt_secret_key="rele-test-secret-key-not-for-production",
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


async def _invite_and_accept(
    user_client,
    owner_client,
    owner_session,
    *,
    name: str,
    email: str,
    role: str = "member",
):
    invited = await owner_client.post(
        "/users/invite",
        json={"email": email, "role": role, "department": "Engineering"},
        headers=auth(owner_session),
    )
    assert invited.status_code == 201, invited.text
    token = invited.json()["inviteToken"]
    res = await user_client.post(
        "/auth/accept-invite",
        json={"token": token, "name": name, "password": "password123"},
    )
    assert res.status_code == 200, res.text
    return res.json()


async def _upload(
    client, session, *, collection_id, filename, content: bytes, classification="restricted"
):
    res = await client.post(
        "/documents/upload",
        files={"file": (filename, content, "text/plain")},
        data={"collection_id": collection_id, "classification": classification},
        headers=auth(session),
    )
    assert res.status_code == 201, res.text
    assert res.json()["status"] == "ready"
    return res.json()


def _install_fake_llm(monkeypatch):
    class ScriptedLLM:
        def __init__(self, settings):
            self.settings = settings

        async def generate(self, *, system, prompt, context, max_tokens=1024):
            secret_idx = next(
                (
                    i
                    for i, c in enumerate(context, start=1)
                    if "finance_secret" in (c.filename or "")
                ),
                1,
            )
            public_idx = next(
                (i for i, c in enumerate(context, start=1) if "public_hr" in (c.filename or "")),
                2 if len(context) > 1 else 1,
            )
            if "revalidate this statement" in prompt.lower():
                has_apollo = any("apollo" in (c.text or "").lower() for c in context)
                if not has_apollo:
                    return GenerationResult(
                        content="INSUFFICIENT_EVIDENCE",
                        model="test-rele-llm",
                        latency_ms=5,
                        token_count=8,
                    )
            if "apollo" in prompt.lower() and "holiday" in prompt.lower():
                return GenerationResult(
                    content=(
                        f"Apollo retention is 7 years under Finance Policy [{secret_idx}]. "
                        f"Public holiday schedule resets every January [{public_idx}]."
                    ),
                    model="test-rele-llm",
                    latency_ms=12,
                    token_count=30,
                )
            text = " ".join(c.text for c in context[:2])[:180]
            return GenerationResult(
                content=f"Supported summary: {text} [1]" if text else "Insufficient evidence.",
                model="test-rele-llm",
                latency_ms=10,
                token_count=20,
            )

    monkeypatch.setitem(_LLM_PROVIDERS, "fake_rele", ScriptedLLM)
    return "fake_rele"


# ---------------------------------------------------------------------------
# 1. End-to-End Authorization, Multi-Channel Blocking & Shared Preservation
# ---------------------------------------------------------------------------
async def test_rele_revocation_blocks_all_retrieval_channels_and_preserves_other_users(rele_app):
    async with (
        make_client(rele_app) as owner_client,
        make_client(rele_app) as user_a_client,
        make_client(rele_app) as user_b_client,
        make_client(rele_app) as user_c_client,
    ):
        owner_session = await register(
            owner_client, name="Alice Admin", email="alice-rel@example.com", org="AcmeSec"
        )
        user_a_session = await _invite_and_accept(
            user_a_client,
            owner_client,
            owner_session,
            name="User A",
            email="usera@example.com",
            role="member",
        )
        user_b_session = await _invite_and_accept(
            user_b_client,
            owner_client,
            owner_session,
            name="User B",
            email="userb@example.com",
            role="member",
        )
        user_c_session = await _invite_and_accept(
            user_c_client,
            owner_client,
            owner_session,
            name="User C",
            email="userc@example.com",
            role="member",
        )

        col = await create_collection(owner_client, owner_session, name="Confidential")
        secret_text = (
            b"Project Helios confidential blueprint uses quantum lattice encryption protocol X99."
        )
        doc = await _upload(
            owner_client,
            owner_session,
            collection_id=col["id"],
            filename="helios_blueprint.txt",
            content=secret_text,
            classification="restricted",
        )
        doc_id = doc["id"]
        user_a_id = user_a_session["user"]["id"]
        user_b_id = user_b_session["user"]["id"]

        # Unauthorized User C starts blocked everywhere
        assert (
            await user_c_client.get(f"/documents/{doc_id}", headers=auth(user_c_session))
        ).status_code == 404
        assert (
            await user_c_client.get(f"/documents/{doc_id}/download", headers=auth(user_c_session))
        ).status_code == 404
        assert (
            await user_c_client.get(f"/documents/{doc_id}/pages", headers=auth(user_c_session))
        ).status_code == 404
        vec_c = await user_c_client.post(
            "/api/v1/search/retrieve",
            json={"query": "quantum lattice encryption", "top_k": 5},
            headers=auth(user_c_session),
        )
        assert vec_c.status_code == 200 and vec_c.json() == []

        # Grant READ access to both User A and User B
        for uid in (user_a_id, user_b_id):
            gr = await owner_client.post(
                f"/api/v1/documents/{doc_id}/grant-access",
                json={"user_id": uid, "permission_level": "READ"},
                headers=auth(owner_session),
            )
            assert gr.status_code == 200, gr.text
            assert gr.json()["permissionStatus"] == "ACTIVE"

        # User A can view, download, read pages, lexical search, vector & hybrid retrieve
        assert (
            await user_a_client.get(f"/documents/{doc_id}", headers=auth(user_a_session))
        ).status_code == 200
        dl_a = await user_a_client.get(
            f"/documents/{doc_id}/download", headers=auth(user_a_session)
        )
        assert dl_a.status_code == 200 and secret_text in dl_a.content
        pg_a = await user_a_client.get(f"/documents/{doc_id}/pages", headers=auth(user_a_session))
        assert (
            pg_a.status_code == 200 and "quantum lattice" in pg_a.json()[0]["paragraphs"][0]["text"]
        )
        hyb_a = await user_a_client.post(
            "/api/v1/search/retrieve",
            json={"query": "quantum lattice encryption", "top_k": 5},
            headers=auth(user_a_session),
        )
        assert hyb_a.status_code == 200 and {c["documentId"] for c in hyb_a.json()} == {doc_id}

        # Admin revokes ONLY User A's access
        rev = await owner_client.post(
            f"/api/v1/documents/{doc_id}/revoke-access",
            json={"user_id": user_a_id, "reason": "Transferred off Project Helios"},
            headers=auth(owner_session),
        )
        assert rev.status_code == 200, rev.text
        rev_body = rev.json()
        assert rev_body["permissionStatus"] == "REVOKED"
        assert rev_body["idempotent"] is False
        assert rev_body["event"]["status"] == "COMPLETED"

        # Revoked User A is blocked on ALL endpoints & retrieval modes immediately
        assert (
            await user_a_client.get(f"/documents/{doc_id}", headers=auth(user_a_session))
        ).status_code == 404
        assert (
            await user_a_client.get(f"/documents/{doc_id}/download", headers=auth(user_a_session))
        ).status_code == 404
        assert (
            await user_a_client.get(f"/documents/{doc_id}/pages", headers=auth(user_a_session))
        ).status_code == 404
        assert (
            await user_a_client.get(
                f"/documents/{doc_id}/permissions", headers=auth(user_a_session)
            )
        ).status_code == 404
        assert (
            await user_a_client.get(
                f"/api/v1/documents/{doc_id}/revocations", headers=auth(user_a_session)
            )
        ).status_code == 404
        assert (
            await user_a_client.get("/search", params={"q": "helios"}, headers=auth(user_a_session))
        ).json() == []

        # Block hybrid retrieval
        hyb_after = await user_a_client.post(
            "/api/v1/search/retrieve",
            json={"query": "quantum lattice encryption", "top_k": 5},
            headers=auth(user_a_session),
        )
        assert hyb_after.status_code == 200 and hyb_after.json() == []

        # Block pure vector mode too
        rele_app.state.settings.retrieval_mode = "vector"
        vec_after = await user_a_client.post(
            "/api/v1/search/retrieve",
            json={"query": "quantum lattice encryption", "top_k": 5},
            headers=auth(user_a_session),
        )
        assert vec_after.status_code == 200 and vec_after.json() == []

        # Shared document preservation: User B STILL retains full access, bytes & vectors!
        rele_app.state.settings.retrieval_mode = "hybrid"
        assert (
            await user_b_client.get(f"/documents/{doc_id}", headers=auth(user_b_session))
        ).status_code == 200
        dl_b = await user_b_client.get(
            f"/documents/{doc_id}/download", headers=auth(user_b_session)
        )
        assert dl_b.status_code == 200 and secret_text in dl_b.content
        hyb_b = await user_b_client.post(
            "/api/v1/search/retrieve",
            json={"query": "quantum lattice encryption", "top_k": 5},
            headers=auth(user_b_session),
        )
        assert hyb_b.status_code == 200 and {c["documentId"] for c in hyb_b.json()} == {doc_id}

        # Duplicate revocation is safe and idempotent
        dup = await owner_client.post(
            f"/api/v1/documents/{doc_id}/revoke-access",
            json={"user_id": user_a_id, "reason": "Duplicate call"},
            headers=auth(owner_session),
        )
        assert dup.status_code == 200 and dup.json()["idempotent"] is True


# ---------------------------------------------------------------------------
# 2. Explicit Revocation Overrides Org-Wide / Role Grants & Cross-Tenant Rules
# ---------------------------------------------------------------------------
async def test_revocation_overrides_org_wide_grant_and_blocks_cross_tenant_or_unauthorized(
    rele_app,
):
    async with (
        make_client(rele_app) as owner_a_client,
        make_client(rele_app) as owner_b_client,
        make_client(rele_app) as member_a_client,
    ):
        owner_a = await register(
            owner_a_client, name="Owner A", email="ownera@example.com", org="Tenant1"
        )
        owner_b = await register(
            owner_b_client, name="Owner B", email="ownerb@example.com", org="Tenant2"
        )
        member_a = await _invite_and_accept(
            member_a_client,
            owner_a_client,
            owner_a,
            name="Mem A",
            email="mema@example.com",
            role="member",
        )
        col = await create_collection(owner_a_client, owner_a, name="General")
        doc = await _upload(
            owner_a_client,
            owner_a,
            collection_id=col["id"],
            filename="orgwide.txt",
            content=b"Internal company travel policy states hotel limit is 250 dollars.",
            classification="internal",
        )
        doc_id = doc["id"]

        # Unauthorized member cannot revoke another member or self without privilege
        forbidden = await member_a_client.post(
            f"/api/v1/documents/{doc_id}/revoke-access",
            json={"user_id": owner_a["user"]["id"], "reason": "Attempt escalation"},
            headers=auth(member_a),
        )
        assert forbidden.status_code == 403

        # Cross-tenant owner cannot revoke Tenant1 document
        cross_doc = await owner_b_client.post(
            f"/api/v1/documents/{doc_id}/revoke-access",
            json={"user_id": member_a["user"]["id"]},
            headers=auth(owner_b),
        )
        assert cross_doc.status_code == 404

        # Cross-tenant target user in same-tenant doc is rejected cleanly
        cross_user = await owner_a_client.post(
            f"/api/v1/documents/{doc_id}/revoke-access",
            json={"user_id": owner_b["user"]["id"]},
            headers=auth(owner_a),
        )
        assert cross_user.status_code == 422

        # Admin explicitly revokes member_a on org-wide doc -> overrides org-wide grant
        rev = await owner_a_client.post(
            f"/api/v1/documents/{doc_id}/revoke-access",
            json={"user_id": member_a["user"]["id"], "reason": "Role-bypass guard"},
            headers=auth(owner_a),
        )
        assert rev.status_code == 200
        assert (
            await member_a_client.get(f"/documents/{doc_id}", headers=auth(member_a))
        ).status_code == 404
        ret = await member_a_client.post(
            "/api/v1/search/retrieve",
            json={"query": "hotel limit", "top_k": 5},
            headers=auth(member_a),
        )
        assert ret.status_code == 200 and ret.json() == []


# ---------------------------------------------------------------------------
# 3. Transactional Outbox Failure Recovery, Retry, Restart Sweep & Cache Guard
# ---------------------------------------------------------------------------
async def test_outbox_retry_recovery_and_fail_closed_behavior(rele_app, monkeypatch):
    async with make_client(rele_app) as owner_client, make_client(rele_app) as mem_client:
        owner = await register(
            owner_client, name="Admin", email="admin-sync@example.com", org="SyncOrg"
        )
        mem = await _invite_and_accept(
            mem_client, owner_client, owner, name="Mem", email="mem-sync@example.com", role="member"
        )
        col = await create_collection(owner_client, owner, name="SecDocs")
        doc = await _upload(
            owner_client,
            owner,
            collection_id=col["id"],
            filename="sync.txt",
            content=b"Outbox resilient revocation synchronization token zebra42.",
            classification="internal",
        )
        doc_id = doc["id"]
        mem_id = mem["user"]["id"]

        # Seed fail-closed RELE cache entry before revocation
        tenant_id = owner["organizations"][0]["id"]
        cache: ReleCacheService = rele_app.state.rele_cache
        await cache.put(
            tenant_id=tenant_id,
            user_id=mem_id,
            key="query:zebra42",
            value={"snippet": "zebra42"},
            document_ids=[doc_id],
        )

        # Simulate Qdrant outage during initial revocation sync
        orig_sync = rele_app.state.vector_store.sync_document_access

        async def broken_sync(**kwargs):
            raise RuntimeError("Simulated Qdrant network timeout")

        monkeypatch.setattr(rele_app.state.vector_store, "sync_document_access", broken_sync)

        rev = await owner_client.post(
            f"/api/v1/documents/{doc_id}/revoke-access",
            json={"user_id": mem_id, "reason": "Immediate block even during Qdrant outage"},
            headers=auth(owner),
        )
        assert rev.status_code == 200
        ev = rev.json()["event"]
        assert ev["status"] == "FAILED"
        assert ev["attempts"] == 1
        assert "Simulated Qdrant network timeout" in (ev["lastError"] or "")

        # CRITICAL: Even while outbox sync fails, PostgreSQL blocks Mem & invalidates cache.
        blocked = await mem_client.post(
            "/api/v1/search/retrieve",
            json={"query": "zebra42", "top_k": 5},
            headers=auth(mem),
        )
        assert blocked.status_code == 200 and blocked.json() == []
        cached = await cache.get_authorized(
            tenant_id=tenant_id,
            user_id=mem_id,
            key="query:zebra42",
            authorize_fn=lambda ids: _async_set(set()),
        )
        assert cached is None

        # Restore Qdrant and retry failed outbox event via Admin API
        monkeypatch.setattr(rele_app.state.vector_store, "sync_document_access", orig_sync)
        retried = await owner_client.post(
            f"/api/v1/revocations/events/{ev['id']}/retry",
            headers=auth(owner),
        )
        assert retried.status_code == 200, retried.text
        assert retried.json()["status"] == "COMPLETED"
        assert retried.json()["attempts"] == 2

        # Verify restart recovery: insert a PENDING event directly and sweep once
        async with rele_app.state.session_factory() as db:
            pending = RevocationEvent(
                tenant_id=uuid.UUID(tenant_id),
                document_id=uuid.UUID(doc_id),
                affected_user_id=uuid.UUID(mem_id),
                actor_user_id=uuid.UUID(owner["user"]["id"]),
                event_type="ACCESS_REVOKED",
                status="PENDING",
                payload={"simulated_restart": True},
            )
            db.add(pending)
            await db.commit()
            summary = await RevocationOutboxProcessor(
                db, vector_store=rele_app.state.vector_store, cache=cache
            ).process_pending_batch(tenant_id=uuid.UUID(tenant_id))
            assert summary.completed == 1
            # Re-running batch does not duplicate processing
            second = await RevocationOutboxProcessor(
                db, vector_store=rele_app.state.vector_store, cache=cache
            ).process_pending_batch(tenant_id=uuid.UUID(tenant_id))
            assert second.processed == 0

        # Audit log records grant/revoke/fail/complete outcomes
        audits = await owner_client.get("/audit", headers=auth(owner))
        actions = {row["action"] for row in audits.json()}
        assert {
            "DOCUMENT_ACCESS_REVOKED",
            "REVOCATION_SYNC_FAILED",
            "REVOCATION_EVENT_PROCESSED",
        }.issubset(actions)


async def _async_set(val: set[str]) -> set[str]:
    return val


# ---------------------------------------------------------------------------
# 4. Evidence Lineage & Claim-Level Revalidation (Alternative + Insufficient)
# ---------------------------------------------------------------------------
async def test_evidence_lineage_redacts_history_and_revalidates_claims(rele_app, monkeypatch):
    provider_name = _install_fake_llm(monkeypatch)
    rele_app.state.settings.llm_provider = provider_name

    async with make_client(rele_app) as owner_client, make_client(rele_app) as user_client:
        owner = await register(
            owner_client, name="Admin", email="adm-lin@example.com", org="LineageOrg"
        )
        user_session = await _invite_and_accept(
            user_client,
            owner_client,
            owner,
            name="Analyst",
            email="analyst-lin@example.com",
            role="member",
        )
        col = await create_collection(owner_client, owner, name="Policies")

        # Doc 1 (Secret Finance) & Doc 2 (Public HR)
        doc_secret = await _upload(
            owner_client,
            owner,
            collection_id=col["id"],
            filename="finance_secret.txt",
            content=b"Apollo finance retention period is 7 years for audit records.",
            classification="restricted",
        )
        doc_public = await _upload(
            owner_client,
            owner,
            collection_id=col["id"],
            filename="public_hr.txt",
            content=b"Public holiday schedule resets every January across regional teams.",
            classification="internal",
        )
        await owner_client.post(
            f"/api/v1/documents/{doc_secret['id']}/grant-access",
            json={"user_id": user_session["user"]["id"], "permission_level": "READ"},
            headers=auth(owner),
        )

        # User creates conversation & asks question combining both docs
        conv_res = await user_client.post(
            "/chat/conversations",
            json={"title": "Compliance check"},
            headers=auth(user_session),
        )
        assert conv_res.status_code == 201
        conv_id = conv_res.json()["id"]

        msg_res = await user_client.post(
            f"/chat/conversations/{conv_id}/messages",
            json={
                "role": "user",
                "content": "What are Apollo retention and holiday schedule rules?",
            },
            headers=auth(user_session),
        )
        assert msg_res.status_code == 201, msg_res.text
        assistant_msg_id = msg_res.json()["id"]
        assert len(msg_res.json()["citations"]) == 2

        # Verify lineage & claim rows persisted in DB
        async with rele_app.state.session_factory() as db:
            lin_count = await db.scalar(
                select(func.count())
                .select_from(AnswerEvidenceLineage)
                .where(AnswerEvidenceLineage.message_id == uuid.UUID(assistant_msg_id))
            )
            claim_count = await db.scalar(
                select(func.count())
                .select_from(AnswerClaim)
                .where(AnswerClaim.message_id == uuid.UUID(assistant_msg_id))
            )
            link_count = await db.scalar(select(func.count()).select_from(ClaimEvidenceLink))
            assert lin_count >= 2
            assert claim_count == 2
            assert link_count >= 2

        # Now REVOKE doc_secret from User
        rev = await owner_client.post(
            f"/api/v1/documents/{doc_secret['id']}/revoke-access",
            json={"user_id": user_session["user"]["id"], "reason": "Finance audit closed"},
            headers=auth(owner),
        )
        assert rev.status_code == 200

        # Old conversation immediately blocks unvalidated revoked claim & redacts citation
        hist = await user_client.get(f"/chat/conversations/{conv_id}", headers=auth(user_session))
        assert hist.status_code == 200
        assistant = [m for m in hist.json()["messages"] if m["role"] == "assistant"][0]
        assert assistant["revalidationRequired"] is True
        assert assistant["revokedCitationCount"] >= 1
        assert "7 years" not in assistant["content"]
        assert "Public holiday schedule resets every January" in assistant["content"]
        assert all(c["documentId"] != doc_secret["id"] for c in assistant["citations"])

        # Lineage endpoint hides revoked document metadata
        lin = await user_client.get(
            f"/chat/messages/{assistant_msg_id}/lineage",
            headers=auth(user_session),
        )
        assert lin.status_code == 200
        assert lin.json()["revalidationRequired"] is True
        assert any(
            item["documentName"] == "[Revoked document]" for item in lin.json()["lineage"]
        )
        assert any(item["documentId"] == doc_public["id"] for item in lin.json()["lineage"])

        # Revalidate before alternative evidence exists -> claim 1 UNSUPPORTED, claim 2 VERIFIED
        reval_insuff = await user_client.post(
            f"/chat/messages/{assistant_msg_id}/revalidate",
            headers=auth(user_session),
        )
        assert reval_insuff.status_code == 200, reval_insuff.text
        body1 = reval_insuff.json()
        assert body1["unsupportedClaimsCount"] == 1
        assert body1["claims"][0]["verificationStatus"] == "UNSUPPORTED"
        assert body1["claims"][1]["verificationStatus"] == "VERIFIED"
        assert "7 years" not in body1["content"]


async def test_claim_revalidation_uses_alternative_authorized_evidence(rele_app, monkeypatch):
    class ExactLLM:
        def __init__(self, settings):
            self.settings = settings

        async def generate(self, *, system, prompt, context, max_tokens=1024):
            if "Revalidate this statement" in prompt:
                return GenerationResult(
                    content=(
                        "Revalidated against public handbook: backup keys rotate every 30 days [1]."
                    ),
                    model="exact-llm",
                    latency_ms=5,
                    token_count=15,
                )
            return GenerationResult(
                content="Backup keys rotate every 14 days per vault spec [1].",
                model="exact-llm",
                latency_ms=8,
                token_count=15,
            )

    monkeypatch.setitem(_LLM_PROVIDERS, "exact_rele", ExactLLM)
    rele_app.state.settings.llm_provider = "exact_rele"

    async with make_client(rele_app) as owner_client, make_client(rele_app) as u_client:
        owner = await register(
            owner_client, name="Admin", email="adm-alt@example.com", org="AltOrg"
        )
        u_session = await _invite_and_accept(
            u_client, owner_client, owner, name="Bob", email="bob-alt@example.com", role="member"
        )
        col = await create_collection(owner_client, owner, name="Security")
        vault_doc = await _upload(
            owner_client,
            owner,
            collection_id=col["id"],
            filename="vault_secret.txt",
            content=b"Backup keys rotate every 14 days in high-security vaults.",
            classification="restricted",
        )
        await owner_client.post(
            f"/api/v1/documents/{vault_doc['id']}/grant-access",
            json={"user_id": u_session["user"]["id"], "permission_level": "READ"},
            headers=auth(owner),
        )

        conv = (
            await u_client.post(
                "/chat/conversations", json={"title": "Vault"}, headers=auth(u_session)
            )
        ).json()
        ask = await u_client.post(
            f"/chat/conversations/{conv['id']}/messages",
            json={"role": "user", "content": "How often do backup keys rotate?"},
            headers=auth(u_session),
        )
        assert ask.status_code == 201
        msg_id = ask.json()["id"]

        # Revoke restricted vault doc
        await owner_client.post(
            f"/api/v1/documents/{vault_doc['id']}/revoke-access",
            json={"user_id": u_session["user"]["id"]},
            headers=auth(owner),
        )
        # Upload public alternative handbook
        alt_doc = await _upload(
            owner_client,
            owner,
            collection_id=col["id"],
            filename="public_key_rotation.txt",
            content=b"Standard compliance handbook: backup keys rotate every 30 days.",
            classification="internal",
        )

        reval = await u_client.post(
            f"/chat/messages/{msg_id}/revalidate",
            headers=auth(u_session),
        )
        assert reval.status_code == 200, reval.text
        data = reval.json()
        assert data["revalidatedClaimsCount"] == 1
        assert data["unsupportedClaimsCount"] == 0
        assert data["claims"][0]["verificationStatus"] == "VERIFIED"
        assert "30 days" in data["content"]
        assert any(c["documentId"] == alt_doc["id"] for c in data["citations"])
        assert all(c["documentId"] != vault_doc["id"] for c in data["citations"])


# ---------------------------------------------------------------------------
# 5. Performance & Query-Batching Verification Benchmark
# ---------------------------------------------------------------------------
async def test_rele_performance_and_batched_authz_queries(rele_app):
    async with make_client(rele_app) as owner_client, make_client(rele_app) as u_client:
        owner = await register(
            owner_client, name="PerfOwner", email="perf@example.com", org="PerfOrg"
        )
        u_session = await _invite_and_accept(
            u_client,
            owner_client,
            owner,
            name="PerfMem",
            email="perfmem@example.com",
            role="member",
        )
        col = await create_collection(owner_client, owner, name="Bench")

        doc_ids = []
        for i in range(10):
            doc = await _upload(
                owner_client,
                owner,
                collection_id=col["id"],
                filename=f"bench_{i}.txt",
                content=f"Benchmark specification record {i} token alpha77".encode(),
                classification="internal",
            )
            doc_ids.append(doc["id"])

        # Revoke half the documents and measure latencies
        t0 = time.perf_counter()
        for did in doc_ids[:5]:
            res = await owner_client.post(
                f"/api/v1/documents/{did}/revoke-access",
                json={"user_id": u_session["user"]["id"], "reason": "Benchmark revoke"},
                headers=auth(owner),
            )
            assert res.status_code == 200
        revoke_avg_ms = ((time.perf_counter() - t0) / 5.0) * 1000.0

        t1 = time.perf_counter()
        ret = await u_client.post(
            "/api/v1/search/retrieve",
            json={"query": "Benchmark specification alpha77", "top_k": 10},
            headers=auth(u_session),
        )
        retrieval_ms = (time.perf_counter() - t1) * 1000.0
        assert ret.status_code == 200
        returned_doc_ids = {c["documentId"] for c in ret.json()}
        assert returned_doc_ids.isdisjoint(set(doc_ids[:5]))
        assert returned_doc_ids.issubset(set(doc_ids[5:]))
        # Sanity bounds and measurable timing output for benchmark reporting
        assert revoke_avg_ms < 2000.0
        assert retrieval_ms < 2000.0
        print(
            f"RELE_BENCHMARK revoke_avg_ms={revoke_avg_ms:.2f} "
            f"hybrid_retrieve_ms={retrieval_ms:.2f}"
        )

        async with rele_app.state.session_factory() as db:
            ev_count = await db.scalar(select(func.count()).select_from(RevocationEvent))
            audit_count = await db.scalar(select(func.count()).select_from(AuditLog))
            perm_count = await db.scalar(select(func.count()).select_from(DocumentPermission))
            assert ev_count == 5
            assert audit_count >= 5
            assert perm_count >= 10


# ---------------------------------------------------------------------------
# 6. Fail-Closed Guarantee When DB Authorization Service Fails
# ---------------------------------------------------------------------------
async def test_fail_closed_when_authorization_check_fails(rele_app, monkeypatch):
    from sqlalchemy.ext.asyncio import AsyncSession

    async with make_client(rele_app) as owner_client:
        owner = await register(
            owner_client, name="FailOwner", email="failc@example.com", org="FailOrg"
        )
        col = await create_collection(owner_client, owner, name="Restricted")
        await _upload(
            owner_client,
            owner,
            collection_id=col["id"],
            filename="fail_closed.txt",
            content=b"Confidential failsafe verification content delta99.",
            classification="restricted",
        )

        # Simulate DB authorization check throwing during retrieval
        from app.core.exceptions import AppError
        from app.services.rag.retriever import TenantScopedRetriever

        async def _broken_execute_wrapped(self, *args, **kwargs):
            raise AppError(
                "AUTHORIZATION_CHECK_FAILED",
                "Unable to verify document permissions.",
                status_code=503,
            )

        monkeypatch.setattr(TenantScopedRetriever, "_visible_document_ids", _broken_execute_wrapped)
        res = await owner_client.post(
            "/api/v1/search/retrieve",
            json={"query": "delta99", "top_k": 5},
            headers=auth(owner),
        )
        assert res.status_code == 503
        assert res.json()["error"]["code"] == "AUTHORIZATION_CHECK_FAILED"

        # Also test actual DB execute exception inside ReleLineageService.authorized_document_ids
        async with rele_app.state.session_factory() as db:
            from app.core.permissions import Role
            from app.services.rele_service import ReleLineageService

            async def db_down(*args, **kwargs):
                raise RuntimeError("Simulated connection drop")

            monkeypatch.setattr(AsyncSession, "execute", db_down)
            svc = ReleLineageService(db)
            with pytest.raises(Exception) as exc_info:
                await svc.authorized_document_ids(
                    tenant_id=uuid.UUID(owner["organizations"][0]["id"]),
                    user_id=uuid.UUID(owner["user"]["id"]),
                    role=Role.OWNER,
                    candidate_doc_ids=[str(uuid.uuid4())],
                )
            assert getattr(exc_info.value, "status_code", None) == 503
