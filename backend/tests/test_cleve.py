"""Comprehensive automated tests for Claim-Level Evidence Verification Engine (CLEVE)."""

from __future__ import annotations

import uuid

import pytest_asyncio

from app.core.config import Settings
from app.db.database import create_all, drop_all
from app.main import create_app
from app.services.cleve_service import verify_claim_against_chunks
from app.services.rag import _LLM_PROVIDERS
from app.services.rag.base import GenerationResult, RetrievedChunk
from tests.conftest import auth, create_collection, make_client, register


@pytest_asyncio.fixture
async def cleve_app(tmp_path):
    application = create_app(
        Settings(
            _env_file=None,
            app_env="test",
            jwt_secret_key="cleve-test-secret-key-not-for-production",
            database_url="sqlite+aiosqlite:///:memory:",
            qdrant_url=":memory:",
            storage_dir=str(tmp_path / "uploads"),
            retrieval_mode="hybrid",
            llm_provider="",
            llm_api_key="",
            llm_model="",
            cleve_max_regenerations=1,
        )
    )
    await create_all(application.state.engine)
    yield application
    await drop_all(application.state.engine)
    await application.state.engine.dispose()


def test_semantic_similarity_alone_does_not_grant_supported():
    """High vector similarity score MUST NOT mark an unentailed claim as SUPPORTED."""
    chunk = RetrievedChunk(
        text="Office kitchen supplies include coffee beans and herbal tea.",
        score=0.99,
        rerank_score=0.99,
        document_id=str(uuid.uuid4()),
        chunk_id="c1",
        filename="facilities.txt",
    )
    res = verify_claim_against_chunks(
        claim_index=1,
        claim_text="Employees receive 45 days of paid sabbatical leave [1].",
        markers=[1],
        chunks=[chunk],
    )
    assert res.cleve_status == "INSUFFICIENT_EVIDENCE"


def test_supported_contradicted_partial_and_conflicting_statuses():
    doc_a = str(uuid.uuid4())
    doc_b = str(uuid.uuid4())
    chunk_a = RetrievedChunk(
        text="Employees receive 20 days of annual paid vacation leave per year.",
        score=0.82,
        document_id=doc_a,
        chunk_id="c-a",
        filename="hr-a.txt",
    )
    supported = verify_claim_against_chunks(
        claim_index=1,
        claim_text="Employees receive 20 days of annual paid vacation leave [1].",
        markers=[1],
        chunks=[chunk_a],
    )
    assert supported.cleve_status == "SUPPORTED"

    contradicted = verify_claim_against_chunks(
        claim_index=2,
        claim_text="Employees receive 45 days of annual paid vacation leave [1].",
        markers=[1],
        chunks=[chunk_a],
    )
    assert contradicted.cleve_status == "CONTRADICTED"

    partial = verify_claim_against_chunks(
        claim_index=3,
        claim_text=(
            "Employees receive 20 days annual vacation leave plus free helicopter "
            "commuter passes [1]."
        ),
        markers=[1],
        chunks=[chunk_a],
    )
    assert partial.cleve_status == "PARTIALLY_SUPPORTED"

    chunk_b = RetrievedChunk(
        text="Employees receive 30 days of annual paid vacation leave per year.",
        score=0.80,
        document_id=doc_b,
        chunk_id="c-b",
        filename="hr-b.txt",
    )
    conflicting = verify_claim_against_chunks(
        claim_index=4,
        claim_text="Employees receive 20 days annual paid vacation leave.",
        markers=[],
        chunks=[chunk_a, chunk_b],
    )
    assert conflicting.cleve_status == "CONFLICTING_EVIDENCE"


async def test_bounded_regeneration_prevents_infinite_loops(cleve_app, monkeypatch):
    """If draft contradicts retrieved facts, CLEVE runs AT MOST ONE regeneration."""
    calls: list[dict] = []

    class _StubProvider:
        def __init__(self, _settings):
            pass

        async def generate(self, *, system, prompt, context, max_tokens=1024):
            calls.append({"prompt": prompt})
            # Intentionally still wrong on call #1 AND #2 so CLEVE must qualify, not loop
            return GenerationResult(
                content="Annual paid leave is 99 days per year [1].",
                model="cleve-stub",
                latency_ms=10,
                token_count=20,
            )

    monkeypatch.setitem(_LLM_PROVIDERS, "cleve_stub", _StubProvider)
    cleve_app.state.settings.llm_provider = "cleve_stub"
    cleve_app.state.settings.llm_api_key = "test-key"

    async with make_client(cleve_app) as client:
        session = await register(
            client, name="Alice", email="alice@example.com", org="Cleve Org"
        )
        col = await create_collection(client, session, name="HR")
        up = await client.post(
            "/documents/upload",
            files={
                "file": (
                    "leave.txt",
                    b"Standard policy: employees get 20 days of annual paid leave per year.",
                    "text/plain",
                )
            },
            data={"collection_id": col["id"], "classification": "internal"},
            headers=auth(session),
        )
        assert up.status_code == 201

        convo = await client.post(
            "/chat/conversations",
            json={"title": "Leave", "collectionId": col["id"]},
            headers=auth(session),
        )
        assert convo.status_code == 201
        cid = convo.json()["id"]

        msg = await client.post(
            f"/chat/conversations/{cid}/messages",
            json={"role": "user", "content": "How many annual paid leave days do employees get?"},
            headers=auth(session),
        )
        assert msg.status_code == 201, msg.text
        data = msg.json()
        # 1 initial generation + max 1 CLEVE correction = 2 total provider calls
        assert len(calls) == 2
        assert "contradicted" in data["content"].lower()
        assert data["claims"]
        assert data["claims"][0]["cleveStatus"] == "CONTRADICTED"
        assert data["claims"][0]["regenerationAttempts"] == 1


async def test_live_message_verification_and_revocation_integration(cleve_app, monkeypatch):
    class _GroundedProvider:
        def __init__(self, _settings):
            pass

        async def generate(self, *, system, prompt, context, max_tokens=1024):
            return GenerationResult(
                content="Data backups must be encrypted and retained for 90 days [1].",
                model="cleve-grounded",
                latency_ms=12,
                token_count=24,
            )

    monkeypatch.setitem(_LLM_PROVIDERS, "cleve_grounded", _GroundedProvider)
    cleve_app.state.settings.llm_provider = "cleve_grounded"
    cleve_app.state.settings.llm_api_key = "test-key"

    async with make_client(cleve_app) as owner_c, make_client(cleve_app) as member_c:
        owner = await register(
            owner_c, name="Owner", email="owner@example.com", org="Cleve Sec"
        )
        inv = await owner_c.post(
            "/users/invite",
            json={"email": "member@example.com", "role": "member", "department": "Eng"},
            headers=auth(owner),
        )
        assert inv.status_code == 201
        acc = await member_c.post(
            "/auth/accept-invite",
            json={
                "token": inv.json()["inviteToken"],
                "name": "Member",
                "password": "password123",
            },
        )
        member = acc.json()

        col = await create_collection(owner_c, owner, name="Security")
        up = await owner_c.post(
            "/documents/upload",
            files={
                "file": (
                    "backups.txt",
                    b"All database backups must be encrypted and retained for 90 days.",
                    "text/plain",
                )
            },
            data={"collection_id": col["id"], "classification": "restricted"},
            headers=auth(owner),
        )
        assert up.status_code == 201
        doc_id = up.json()["id"]

        grant = await owner_c.post(
            f"/documents/{doc_id}/grant-access",
            json={"userId": member["user"]["id"], "permissionLevel": "READ"},
            headers=auth(owner),
        )
        assert grant.status_code == 200

        convo = await member_c.post(
            "/chat/conversations",
            json={"title": "Backups", "collectionId": col["id"]},
            headers=auth(member),
        )
        cid = convo.json()["id"]

        asked = await member_c.post(
            f"/chat/conversations/{cid}/messages",
            json={"role": "user", "content": "How long are backups retained?"},
            headers=auth(member),
        )
        assert asked.status_code == 201, asked.text
        msg_data = asked.json()
        assert msg_data["claims"][0]["cleveStatus"] == "SUPPORTED"

        # Verify endpoint confirms SUPPORTED pre-revocation
        verified = await member_c.post(
            f"/chat/messages/{msg_data['id']}/verify-claims",
            headers=auth(member),
        )
        assert verified.status_code == 200
        assert verified.json()["overallStatus"] == "SUPPORTED"
        assert verified.json()["supportedCount"] == 1

        # Admin overview shows verified claim metrics
        overview = await owner_c.get("/security/claims/overview", headers=auth(owner))
        assert overview.status_code == 200
        assert overview.json()["totalClaims"] >= 1
        assert overview.json()["supportedClaims"] >= 1

        # Revoke member access -> live verification downgrades claim fail-closed
        rev = await owner_c.post(
            f"/documents/{doc_id}/revoke-access",
            json={"userId": member["user"]["id"], "reason": "Left team"},
            headers=auth(owner),
        )
        assert rev.status_code == 200

        after_rev = await member_c.post(
            f"/chat/messages/{msg_data['id']}/verify-claims",
            headers=auth(member),
        )
        assert after_rev.status_code == 200
        rev_body = after_rev.json()
        assert rev_body["revalidationRequired"] is True
        assert rev_body["claims"][0]["cleveStatus"] == "INSUFFICIENT_EVIDENCE"
        assert rev_body["claims"][0]["supportingDocumentIds"] == []


def test_cleve_sentence_level_polarity_and_cross_leave_specificity():
    """Live regression: adjacent conditional bullets must not self-contradict."""
    sick_chunk = RetrievedChunk(
        text=(
            "All full-time employees receive 12 paid sick leave days per calendar year, "
            "credited on January 1. "
            "No medical certificate is required for absences of 1 to 2 consecutive working days. "
            "A licensed physician's note (medical certificate) is mandatory for sick leave "
            "lasting 3 or more consecutive working days."
        ),
        score=0.92,
        document_id=str(uuid.uuid4()),
        chunk_id="sick-1",
        filename="02-sick-leave-policy.txt",
    )
    annual_chunk = RetrievedChunk(
        text=(
            "Full-time employees receive 20 paid annual leave days per calendar year. "
            "Requests of 4 or more consecutive days require 14 calendar days advance notice."
        ),
        score=0.70,
        document_id=str(uuid.uuid4()),
        chunk_id="annual-1",
        filename="01-annual-leave-policy.txt",
    )

    c1 = verify_claim_against_chunks(
        claim_index=1,
        claim_text="Full-time employees receive 12 paid sick leave days per calendar year [1].",
        markers=[1],
        chunks=[sick_chunk, annual_chunk],
    )
    assert c1.cleve_status == "SUPPORTED", c1

    c2 = verify_claim_against_chunks(
        claim_index=2,
        claim_text=(
            "A licensed physician's note is mandatory for sick leave lasting 3 or more "
            "consecutive working days [1]."
        ),
        markers=[1],
        chunks=[sick_chunk, annual_chunk],
    )
    assert c2.cleve_status == "SUPPORTED", c2

    # Claiming the opposite polarity for 3+ days MUST still be contradicted.
    wrong = verify_claim_against_chunks(
        claim_index=3,
        claim_text=(
            "No medical certificate is required for sick leave lasting 3 or more "
            "consecutive working days [1]."
        ),
        markers=[1],
        chunks=[sick_chunk],
    )
    assert wrong.cleve_status == "CONTRADICTED", wrong
