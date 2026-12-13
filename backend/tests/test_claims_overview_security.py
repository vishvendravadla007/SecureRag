"""Phase 7D-C.2: Security audit regression tests for GET /security/claims/overview."""

from __future__ import annotations

import uuid

import pytest_asyncio
from sqlalchemy import select, update

from app.core.config import Settings
from app.db.database import create_all, drop_all
from app.main import create_app
from app.models import (
    AnswerClaim,
    AnswerEvidenceLineage,
    ClaimEvidenceLink,
    Document,
    DocumentPermission,
    KnowledgeConflict,
)
from app.services.rag import _LLM_PROVIDERS
from app.services.rag.base import GenerationResult
from tests.conftest import auth, create_collection, make_client, register


@pytest_asyncio.fixture
async def overview_app(tmp_path):
    application = create_app(
        Settings(
            _env_file=None,
            redis_url="",
            app_env="test",
            jwt_secret_key="phase7dc2-claims-overview-32-bytes-key",
            database_url="sqlite+aiosqlite:///:memory:",
            qdrant_url=":memory:",
            storage_dir=str(tmp_path / "uploads"),
            retrieval_mode="hybrid",
            llm_provider="groq",
            llm_api_key="sk-test-phase7dc2",
            llm_model="llama-3.1-8b-instant",
        )
    )
    await create_all(application.state.engine)
    yield application
    await drop_all(application.state.engine)
    await application.state.engine.dispose()


def _mock_provider(answer_text: str):
    class FixedProvider:
        model = "llama-3.1-8b-instant"

        def __init__(self, settings, **_kwargs):
            self.settings = settings

        async def generate(self, **kwargs):
            return GenerationResult(
                content=answer_text, model=self.model, token_count=16, latency_ms=2
            )

    return FixedProvider


async def _invite_with_role(owner_client, owner, user_client, *, name: str, email: str, role: str):
    invited = await owner_client.post(
        "/users/invite",
        json={"email": email, "role": role, "department": "Audit"},
        headers=auth(owner),
    )
    assert invited.status_code == 201, invited.text
    token = invited.json()["inviteToken"]
    accepted = await user_client.post(
        "/auth/accept-invite",
        json={"token": token, "name": name, "password": "password123"},
    )
    assert accepted.status_code == 200, accepted.text
    return accepted.json()


async def _seed_owner_claim(
    overview_app,
    monkeypatch,
    *,
    email: str,
    doc_text: str,
    answer_text: str,
    classification: str = "internal",
):
    monkeypatch.setitem(_LLM_PROVIDERS, "groq", _mock_provider(answer_text))
    async with make_client(overview_app) as owner_c:
        owner = await register(
            owner_c,
            name="Owner",
            email=email,
            org=f"Org-{uuid.uuid4().hex[:6]}",
        )
        col = await create_collection(owner_c, owner, name="Policy")
        doc_res = await owner_c.post(
            "/documents/upload",
            files={"file": ("policy.txt", doc_text.encode("utf-8"), "text/plain")},
            data={"collection_id": col["id"], "classification": classification},
            headers=auth(owner),
        )
        assert doc_res.status_code == 201, doc_res.text
        doc = doc_res.json()

        conv = (
            await owner_c.post(
                "/chat/conversations",
                json={"title": "Audit", "collectionId": col["id"]},
                headers=auth(owner),
            )
        ).json()
        msg_res = await owner_c.post(
            f"/chat/conversations/{conv['id']}/messages",
            json={"role": "user", "content": doc_text[:30]},
            headers=auth(owner),
        )
        assert msg_res.status_code == 201, msg_res.text
        return owner, col, doc, conv, msg_res.json()


# Scenario A: Tenant Isolation
async def test_scenario_a_tenant_isolation_and_header_tampering(overview_app, monkeypatch):
    secret_b = "Tenant B secret merger value is 880M"
    owner_a, _col_a, _doc_a, _conv_a, _msg_a = await _seed_owner_claim(
        overview_app,
        monkeypatch,
        email="tenanta@example.com",
        doc_text="Tenant A uptime target is 99.95 percent.",
        answer_text="Tenant A uptime target is 99.95 percent [1].",
    )
    owner_b, _col_b, _doc_b, _conv_b, _msg_b = await _seed_owner_claim(
        overview_app,
        monkeypatch,
        email="tenantb@example.com",
        doc_text="Tenant B secret merger value is 880M dollars.",
        answer_text="Tenant B secret merger value is 880M dollars [1].",
    )

    async with make_client(overview_app) as client:
        res_a = await client.get(
            f"/security/claims/overview?tenant_id={owner_b['organizations'][0]['id']}",
            headers=auth(owner_a),
        )
        assert res_a.status_code == 200
        body_a = res_a.json()
        assert secret_b not in str(body_a)
        assert body_a["totalClaims"] == 1
        assert "99.95 percent" in str(body_a["recentClaims"][0]["claimText"])

        tamper_headers = {
            **auth(owner_a),
            "X-Tenant-Id": owner_b["organizations"][0]["id"],
        }
        res_tamper = await client.get("/security/claims/overview", headers=tamper_headers)
        assert res_tamper.status_code == 403
        assert res_tamper.json()["error"]["code"] == "TENANT_ACCESS_DENIED"


# Scenario B: Revoked Evidence (user-level revocation & admin self-revocation)
async def test_scenario_b_revoked_evidence_redacted_in_overview(overview_app, monkeypatch):
    secret = "Secret salary ceiling is 720k"
    monkeypatch.setitem(_LLM_PROVIDERS, "groq", _mock_provider(f"{secret} [1]."))

    async with make_client(overview_app) as owner_c, make_client(overview_app) as admin_c:
        owner = await register(
            owner_c, name="OwnerB", email="ownerb@example.com", org="RevOverviewOrg"
        )
        admin = await _invite_with_role(
            owner_c, owner, admin_c, name="SecAdmin", email="secadmin@example.com", role="admin"
        )
        col = await create_collection(owner_c, owner, name="HR")
        doc = (
            await owner_c.post(
                "/documents/upload",
                files={"file": ("sal.txt", f"{secret} annually.".encode(), "text/plain")},
                data={"collection_id": col["id"], "classification": "restricted"},
                headers=auth(owner),
            )
        ).json()
        await owner_c.post(
            f"/api/v1/documents/{doc['id']}/grant-access",
            json={"user_id": admin["user"]["id"], "permission_level": "READ"},
            headers=auth(owner),
        )

        # Admin asks a question citing the restricted doc
        conv = (
            await admin_c.post(
                "/chat/conversations",
                json={"title": "Sal", "collectionId": col["id"]},
                headers=auth(admin),
            )
        ).json()
        asked = await admin_c.post(
            f"/chat/conversations/{conv['id']}/messages",
            json={"role": "user", "content": "What is the salary ceiling?"},
            headers=auth(admin),
        )
        assert asked.status_code == 201

        # Owner revokes SecAdmin's access to the doc
        rev = await owner_c.post(
            f"/api/v1/documents/{doc['id']}/revoke-access",
            json={"user_id": admin["user"]["id"], "reason": "Audit completed"},
            headers=auth(owner),
        )
        assert rev.status_code == 200

        ov = await admin_c.get("/security/claims/overview", headers=auth(admin))
        assert ov.status_code == 200
        data = ov.json()
        assert data["totalClaims"] == 1
        assert data["supportedClaims"] == 0
        assert data["insufficientClaims"] == 1
        claim = data["recentClaims"][0]
        assert secret not in str(data)
        assert claim["verificationStatus"] == "REVOKED_EVIDENCE"
        assert claim["cleveStatus"] == "INSUFFICIENT_EVIDENCE"
        assert claim["evidenceTrustStatus"] == "REVOKED"
        assert claim["validatedText"] is None
        assert claim["supportingDocumentIds"] == []
        assert claim["supportingChunkIds"] == []


# Scenario C: Deleted Evidence
async def test_scenario_c_deleted_document_redacts_overview(overview_app, monkeypatch):
    secret = "Divestiture code name is Silverline"
    owner, _col, doc, _conv, _msg = await _seed_owner_claim(
        overview_app,
        monkeypatch,
        email="scenc_ov@example.com",
        doc_text=f"{secret} per board memo.",
        answer_text=f"{secret} per board memo [1].",
    )

    async with overview_app.state.session_factory() as db:
        db_doc = await db.get(Document, uuid.UUID(doc["id"]))
        assert db_doc is not None
        await db.delete(db_doc)
        await db.commit()

    async with make_client(overview_app) as client:
        ov = await client.get("/security/claims/overview", headers=auth(owner))
    assert ov.status_code == 200
    body = ov.json()
    assert secret not in str(body)
    assert body["supportedClaims"] == 0
    assert body["recentClaims"][0]["evidenceTrustStatus"] == "DELETED"
    assert body["recentClaims"][0]["validatedText"] is None
    assert body["recentClaims"][0]["supportingDocumentIds"] == []


# Scenario D: Stale Document Version
async def test_scenario_d_stale_document_version_flagged_and_redacted(overview_app, monkeypatch):
    old_secret = "Legacy severance cap is 6 weeks"
    owner, _col, doc, _conv, _msg = await _seed_owner_claim(
        overview_app,
        monkeypatch,
        email="scend_ov@example.com",
        doc_text=f"{old_secret} under old contract.",
        answer_text=f"{old_secret} under old contract [1].",
    )

    async with overview_app.state.session_factory() as db:
        await db.execute(
            update(Document)
            .where(Document.id == uuid.UUID(doc["id"]))
            .values(version_number=2)
        )
        await db.commit()

    async with make_client(overview_app) as client:
        ov = await client.get("/security/claims/overview", headers=auth(owner))
    assert ov.status_code == 200
    body = ov.json()
    assert old_secret not in str(body)
    assert body["supportedClaims"] == 0
    assert body["insufficientClaims"] == 1
    claim = body["recentClaims"][0]
    assert claim["verificationStatus"] == "REVALIDATION_REQUIRED"
    assert claim["cleveStatus"] == "INSUFFICIENT_EVIDENCE"
    assert claim["evidenceTrustStatus"] == "OUTDATED"
    assert claim["validatedText"] is None


# Scenario E: Trust Downgrade (SUSPICIOUS, RESTRICTED, QUARANTINED)
async def test_scenario_e_trust_downgrade_never_presented_as_verified(overview_app, monkeypatch):
    secret = "Wire instructions route to bank 5542"
    owner, _col, doc, _conv, _msg = await _seed_owner_claim(
        overview_app,
        monkeypatch,
        email="scene_ov@example.com",
        doc_text=f"{secret} effective today.",
        answer_text=f"{secret} effective today [1].",
    )
    doc_uuid = uuid.UUID(doc["id"])

    for status_value, expected_verif in (
        ("SUSPICIOUS", "REVALIDATION_REQUIRED"),
        ("RESTRICTED", "REVALIDATION_REQUIRED"),
        ("QUARANTINED", "REVOKED_EVIDENCE"),
    ):
        async with overview_app.state.session_factory() as db:
            await db.execute(
                update(Document)
                .where(Document.id == doc_uuid)
                .values(security_status=status_value)
            )
            await db.commit()

        async with make_client(overview_app) as client:
            ov = await client.get("/security/claims/overview", headers=auth(owner))
        assert ov.status_code == 200
        body = ov.json()
        assert secret not in str(body), f"Secret leaked under {status_value}"
        assert body["supportedClaims"] == 0
        claim = body["recentClaims"][0]
        assert claim["verificationStatus"] == expected_verif
        assert claim["cleveStatus"] != "SUPPORTED"


# Scenario F: Zero Evidence Links -> fail closed
async def test_scenario_f_zero_evidence_links_fail_closed(overview_app, monkeypatch):
    unlinked_secret = "Zero-link phantom claim says payout is 900k"
    owner, _col, _doc, conv, msg = await _seed_owner_claim(
        overview_app,
        monkeypatch,
        email="scenf_ov@example.com",
        doc_text="Baseline public policy allows 15 days PTO.",
        answer_text="Baseline public policy allows 15 days PTO [1].",
    )
    async with overview_app.state.session_factory() as db:
        db.add(
            AnswerClaim(
                id=uuid.uuid4(),
                tenant_id=uuid.UUID(owner["organizations"][0]["id"]),
                conversation_id=uuid.UUID(conv["id"]),
                message_id=uuid.UUID(msg["id"]),
                claim_index=99,
                claim_text=unlinked_secret,
                verification_status="VERIFIED",
                cleve_status="SUPPORTED",
                verification_score=1.0,
                evidence_trust_status="VERIFIED",
                validated_text=unlinked_secret,
            )
        )
        await db.commit()

    async with make_client(overview_app) as client:
        ov = await client.get("/security/claims/overview", headers=auth(owner))
    assert ov.status_code == 200
    body = ov.json()
    assert unlinked_secret not in str(body)
    assert body["notVerifiableClaims"] >= 1
    zero_claim = next(c for c in body["recentClaims"] if c["claimIndex"] == 99)
    assert zero_claim["cleveStatus"] == "NOT_VERIFIABLE"
    assert zero_claim["verificationStatus"] == "UNSUPPORTED"
    assert zero_claim["evidenceTrustStatus"] == "UNVERIFIED"
    assert zero_claim["validatedText"] is None


# Scenario G: Mixed Evidence (revoked dependency redacted, independent valid claim preserved)
async def test_scenario_g_mixed_evidence_preserves_only_independent_valid_claims(
    overview_app, monkeypatch
):
    secret_claim = "Secret acquisition floor is 410M"
    public_claim = "Standard work week is 40 hours"

    class ContextAwareMixedProvider:
        model = "llama-3.1-8b-instant"

        def __init__(self, settings, **_kwargs):
            self.settings = settings

        async def generate(self, **kwargs):
            chunks = kwargs.get("context") or []
            sec_idx = next(
                (i for i, ch in enumerate(chunks, 1) if "sec.txt" in (ch.filename or "")),
                1,
            )
            pub_idx = next(
                (i for i, ch in enumerate(chunks, 1) if "pub.txt" in (ch.filename or "")),
                2,
            )
            return GenerationResult(
                content=f"{secret_claim} [{sec_idx}]. {public_claim} [{pub_idx}].",
                model=self.model,
                token_count=16,
                latency_ms=2,
            )

    monkeypatch.setitem(_LLM_PROVIDERS, "groq", ContextAwareMixedProvider)

    async with make_client(overview_app) as owner_c, make_client(overview_app) as admin_c:
        owner = await register(
            owner_c, name="OwnerG", email="ownerg_ov@example.com", org="MixedOverviewOrg"
        )
        admin = await _invite_with_role(
            owner_c, owner, admin_c, name="AdminG", email="adming_ov@example.com", role="admin"
        )
        col = await create_collection(owner_c, owner, name="Mixed")
        doc_secret = (
            await owner_c.post(
                "/documents/upload",
                files={"file": ("sec.txt", f"{secret_claim}.".encode(), "text/plain")},
                data={"collection_id": col["id"], "classification": "restricted"},
                headers=auth(owner),
            )
        ).json()
        await owner_c.post(
            f"/api/v1/documents/{doc_secret['id']}/grant-access",
            json={"user_id": admin["user"]["id"], "permission_level": "READ"},
            headers=auth(owner),
        )
        doc_public = (
            await owner_c.post(
                "/documents/upload",
                files={"file": ("pub.txt", f"{public_claim}.".encode(), "text/plain")},
                data={"collection_id": col["id"], "classification": "internal"},
                headers=auth(owner),
            )
        ).json()

        conv = (
            await admin_c.post(
                "/chat/conversations",
                json={"title": "Mixed", "collectionId": col["id"]},
                headers=auth(admin),
            )
        ).json()
        asked = await admin_c.post(
            f"/chat/conversations/{conv['id']}/messages",
            json={"role": "user", "content": "Acquisition floor and standard work week?"},
            headers=auth(admin),
        )
        assert asked.status_code == 201
        msg_id = uuid.UUID(asked.json()["id"])

        # Add a combined multi-doc claim dependent on BOTH doc_secret and doc_public
        async with overview_app.state.session_factory() as db:
            lins = (
                await db.execute(
                    select(AnswerEvidenceLineage).where(
                        AnswerEvidenceLineage.message_id == msg_id
                    )
                )
            ).scalars().all()
            by_doc = {lin.source_document_id: lin for lin in lins}
            comb_id = uuid.uuid4()
            tenant_uuid = uuid.UUID(owner["organizations"][0]["id"])
            db.add(
                AnswerClaim(
                    id=comb_id,
                    tenant_id=tenant_uuid,
                    conversation_id=uuid.UUID(conv["id"]),
                    message_id=msg_id,
                    claim_index=3,
                    claim_text=f"Combined memo notes {secret_claim} and {public_claim} [1][2].",
                    verification_status="VERIFIED",
                    cleve_status="SUPPORTED",
                    validated_text=f"Combined memo notes {secret_claim} [1][2].",
                )
            )
            await db.flush()
            db.add_all(
                [
                    ClaimEvidenceLink(
                        tenant_id=tenant_uuid,
                        claim_id=comb_id,
                        lineage_id=by_doc[doc_secret["id"]].id,
                        document_id=uuid.UUID(doc_secret["id"]),
                        chunk_id=by_doc[doc_secret["id"]].chunk_id,
                    ),
                    ClaimEvidenceLink(
                        tenant_id=tenant_uuid,
                        claim_id=comb_id,
                        lineage_id=by_doc[doc_public["id"]].id,
                        document_id=uuid.UUID(doc_public["id"]),
                        chunk_id=by_doc[doc_public["id"]].chunk_id,
                    ),
                ]
            )
            await db.commit()

        # Revoke doc_secret from AdminG while doc_public stays authorized
        rev = await owner_c.post(
            f"/api/v1/documents/{doc_secret['id']}/revoke-access",
            json={"user_id": admin["user"]["id"], "reason": "Restrict to owner"},
            headers=auth(owner),
        )
        assert rev.status_code == 200

        ov = await admin_c.get("/security/claims/overview", headers=auth(admin))

    assert ov.status_code == 200
    data = ov.json()
    # Both single-doc secret claim and combined 2-doc claim are redacted
    assert secret_claim not in str(data)
    assert data["supportedClaims"] == 1
    assert data["insufficientClaims"] == 2
    by_idx = {c["claimIndex"]: c for c in data["recentClaims"]}
    assert by_idx[1]["verificationStatus"] == "REVOKED_EVIDENCE"
    assert by_idx[3]["verificationStatus"] == "REVOKED_EVIDENCE"
    # Independent claim referencing only doc_public remains intact
    assert by_idx[2]["verificationStatus"] == "VERIFIED"
    assert by_idx[2]["cleveStatus"] == "SUPPORTED"
    assert public_claim in by_idx[2]["claimText"]
    assert by_idx[2]["supportingDocumentIds"] == [doc_public["id"]]


# Scenario H: Role Authorization (unauthenticated, viewer, member, manager, admin, owner)
async def test_scenario_h_role_authorization_enforced(overview_app):
    async with (
        make_client(overview_app) as anon_c,
        make_client(overview_app) as owner_c,
        make_client(overview_app) as user_c,
    ):
        anon_res = await anon_c.get("/security/claims/overview")
        assert anon_res.status_code == 401

        owner = await register(
            owner_c, name="OwnerR", email="ownerr@example.com", org="RoleOrg"
        )
        owner_res = await owner_c.get("/security/claims/overview", headers=auth(owner))
        assert owner_res.status_code == 200

        for idx, role in enumerate(("viewer", "member", "manager")):
            sess = await _invite_with_role(
                owner_c,
                owner,
                user_c,
                name=f"User-{role}",
                email=f"role_{idx}_{role}@example.com",
                role=role,
            )
            res = await user_c.get("/security/claims/overview", headers=auth(sess))
            assert res.status_code == 403, f"Expected 403 for role={role}"
            assert res.json()["error"]["code"] == "INSUFFICIENT_ROLE"

        admin_sess = await _invite_with_role(
            owner_c, owner, user_c, name="AdminUser", email="role_admin@example.com", role="admin"
        )
        admin_res = await user_c.get("/security/claims/overview", headers=auth(admin_sess))
        assert admin_res.status_code == 200


# Scenario I: Sensitive Field Redaction, Conflicted distinction, & Fail-Closed DB failure
async def test_scenario_i_sensitive_fields_conflict_and_fail_closed_db(
    overview_app, monkeypatch
):
    from app.services.rele_service import ReleLineageService

    fact = "Quarterly vendor rebate is 8 percent"
    owner, _col, doc, _conv, _msg = await _seed_owner_claim(
        overview_app,
        monkeypatch,
        email="sceni_ov@example.com",
        doc_text=f"{fact} across all tiers.",
        answer_text=f"{fact} across all tiers [1].",
    )

    # Inject sensitive explanation & validatedText, plus open KnowledgeConflict -> CONFLICTED
    async with overview_app.state.session_factory() as db:
        tenant_uuid = uuid.UUID(owner["organizations"][0]["id"])
        await db.execute(
            update(AnswerClaim)
            .where(AnswerClaim.tenant_id == tenant_uuid)
            .values(
                verification_explanation="Sensitive excerpt: rebate is 8 percent.",
                validated_text=f"Validated sensitive: {fact}.",
            )
        )
        db.add(
            KnowledgeConflict(
                id=uuid.uuid4(),
                tenant_id=tenant_uuid,
                topic_key="vendor_rebate",
                claim_topic="vendor rebate",
                doc_a_id=uuid.UUID(doc["id"]),
                statement_a=f"{fact}.",
                statement_b="Quarterly vendor rebate is 12 percent.",
                value_a="8 percent",
                value_b="12 percent",
                severity="HIGH",
                review_status="OPEN",
            )
        )
        await db.commit()

    async with make_client(overview_app) as client:
        ov_conflict = await client.get("/security/claims/overview", headers=auth(owner))
    assert ov_conflict.status_code == 200
    c_body = ov_conflict.json()
    assert c_body["conflictingClaims"] == 1
    assert c_body["recentClaims"][0]["cleveStatus"] == "CONFLICTING_EVIDENCE"
    assert c_body["recentClaims"][0]["evidenceTrustStatus"] == "CONFLICTED"
    assert c_body["recentClaims"][0]["verificationStatus"] == "REVALIDATION_REQUIRED"

    # Now add explicit revocation against owner -> ALL sensitive fields must be scrubbed
    async with overview_app.state.session_factory() as db:
        db.add(
            DocumentPermission(
                tenant_id=uuid.UUID(owner["organizations"][0]["id"]),
                document_id=uuid.UUID(doc["id"]),
                user_id=uuid.UUID(owner["user"]["id"]),
                permission_level="READ",
                status="REVOKED",
            )
        )
        await db.commit()

    async with make_client(overview_app) as client:
        ov_rev = await client.get("/security/claims/overview", headers=auth(owner))
    assert ov_rev.status_code == 200
    r_claim = ov_rev.json()["recentClaims"][0]
    for disallowed in ("8 percent", "Sensitive excerpt", "Validated sensitive", doc["id"]):
        assert disallowed not in str(r_claim)
    assert r_claim["verificationScore"] == 0.0
    assert r_claim["validatedText"] is None
    assert r_claim["supportingDocumentIds"] == []
    assert r_claim["supportingChunkIds"] == []

    # Simulate authorization DB error -> fail closed 503
    from app.core.exceptions import AppError

    async def broken_auth(*args, **kwargs):
        raise AppError("AUTHORIZATION_CHECK_FAILED", "DB unavailable", status_code=503)

    monkeypatch.setattr(ReleLineageService, "_authorized_document_states", broken_auth)
    async with make_client(overview_app) as client:
        ov_fail = await client.get("/security/claims/overview", headers=auth(owner))
    assert ov_fail.status_code == 503
    assert ov_fail.json()["error"]["code"] == "AUTHORIZATION_CHECK_FAILED"
