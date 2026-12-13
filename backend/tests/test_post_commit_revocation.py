"""Phase 7D-C.1 post-commit revocation & conversation history security tests (Scenarios A-H)."""

from __future__ import annotations

import uuid

import pytest_asyncio
from sqlalchemy import func, select, update

from app.core.config import Settings
from app.db.database import create_all, drop_all
from app.main import create_app
from app.models import (
    AnswerClaim,
    AnswerEvidenceLineage,
    ClaimEvidenceLink,
    Document,
    DocumentChunk,
    Membership,
    Message,
)
from app.services.rag import _LLM_PROVIDERS
from app.services.rag.base import GenerationResult, LLMStreamChunk
from tests.conftest import auth, create_collection, make_client, register


@pytest_asyncio.fixture
async def hist_app(tmp_path):
    application = create_app(
        Settings(
            _env_file=None,
            redis_url="",
            app_env="test",
            jwt_secret_key="phase7dc1-post-commit-secret-32-bytes-key",
            database_url="sqlite+aiosqlite:///:memory:",
            qdrant_url=":memory:",
            storage_dir=str(tmp_path / "uploads"),
            retrieval_mode="hybrid",
            llm_provider="groq",
            llm_api_key="sk-test-phase7dc1",
            llm_model="llama-3.1-8b-instant",
        )
    )
    await create_all(application.state.engine)
    yield application
    await drop_all(application.state.engine)
    await application.state.engine.dispose()


async def _invite_member(owner_client, owner, user_client, *, name: str, email: str):
    invited = await owner_client.post(
        "/users/invite",
        json={"email": email, "role": "member", "department": "Security"},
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


async def _upload_and_grant(
    owner_client,
    owner,
    *,
    collection_id: str,
    filename: str,
    content: bytes,
    grantee_user_id: str | None = None,
    classification: str = "restricted",
):
    uploaded = await owner_client.post(
        "/documents/upload",
        files={"file": (filename, content, "text/plain")},
        data={"collection_id": collection_id, "classification": classification},
        headers=auth(owner),
    )
    assert uploaded.status_code == 201, uploaded.text
    doc = uploaded.json()
    if grantee_user_id:
        grant = await owner_client.post(
            f"/api/v1/documents/{doc['id']}/grant-access",
            json={"user_id": grantee_user_id, "permission_level": "READ"},
            headers=auth(owner),
        )
        assert grant.status_code == 200, grant.text
    return doc


def _mock_provider(answer_text: str, *, empty_fallback: str | None = None):
    class FixedProvider:
        model = "llama-3.1-8b-instant"

        def __init__(self, settings, **_kwargs):
            self.settings = settings

        def _text_for(self, kwargs: dict) -> str:
            if empty_fallback is not None and not (kwargs.get("context") or []):
                return empty_fallback
            return answer_text

        async def generate(self, **kwargs):
            text = self._text_for(kwargs)
            return GenerationResult(
                content=text, model=self.model, token_count=16, latency_ms=3
            )

        async def stream(self, **kwargs):
            text = self._text_for(kwargs)
            yield LLMStreamChunk(delta=text, model=self.model)
            yield LLMStreamChunk(done=True, model=self.model, token_count=16, latency_ms=3)

    return FixedProvider


def _assert_no_secret_in_payload(payload: object, secret: str) -> None:
    assert secret not in str(payload)


async def _seed_member_answer(hist_app, monkeypatch, *, email: str, doc_text: str, answer: str):
    monkeypatch.setitem(_LLM_PROVIDERS, "groq", _mock_provider(answer))
    async with make_client(hist_app) as owner_c, make_client(hist_app) as member_c:
        owner = await register(
            owner_c, name="Owner", email=f"owner+{email}", org=f"Org-{uuid.uuid4().hex[:6]}"
        )
        member = await _invite_member(owner_c, owner, member_c, name="Member", email=email)
        col = await create_collection(owner_c, owner, name="Vault")
        doc = await _upload_and_grant(
            owner_c,
            owner,
            collection_id=col["id"],
            filename="secret.txt",
            content=doc_text.encode("utf-8"),
            grantee_user_id=member["user"]["id"],
            classification="restricted",
        )
        conv = (
            await member_c.post(
                "/chat/conversations",
                json={"title": "Audit", "collectionId": col["id"]},
                headers=auth(member),
            )
        ).json()
        asked = await member_c.post(
            f"/chat/conversations/{conv['id']}/messages",
            json={"role": "user", "content": doc_text[:25]},
            headers=auth(member),
        )
        assert asked.status_code == 201, asked.text
        return owner, member, col, doc, conv, asked.json()


# Scenario A: Permission revoked after commit across all history/lineage/verify/revalidate endpoints
async def test_scenario_a_post_commit_revocation_redacts_all_endpoints(hist_app, monkeypatch):
    secret_phrase = "Project Cobalt budget is 940k"
    owner, member, _col, doc, conv, msg = await _seed_member_answer(
        hist_app,
        monkeypatch,
        email="scen_a@example.com",
        doc_text="Project Cobalt budget is 940k per quarter.",
        answer="Project Cobalt budget is 940k per quarter [1].",
    )

    async with make_client(hist_app) as owner_c, make_client(hist_app) as member_c:
        rev = await owner_c.post(
            f"/api/v1/documents/{doc['id']}/revoke-access",
            json={"user_id": member["user"]["id"], "reason": "Left project"},
            headers=auth(owner),
        )
        assert rev.status_code == 200

        conv_res = await member_c.get(f"/chat/conversations/{conv['id']}", headers=auth(member))
        list_res = await member_c.get("/chat/conversations", headers=auth(member))
        lin_res = await member_c.get(
            f"/chat/messages/{msg['id']}/lineage", headers=auth(member)
        )
        ver_res = await member_c.post(
            f"/chat/messages/{msg['id']}/verify-claims", headers=auth(member)
        )
        reval_res = await member_c.post(
            f"/chat/messages/{msg['id']}/revalidate", headers=auth(member)
        )

    for res in (conv_res, list_res, lin_res, ver_res, reval_res):
        assert res.status_code == 200, res.text
        _assert_no_secret_in_payload(res.json(), secret_phrase)

    ver_body = ver_res.json()
    assert ver_body["revalidationRequired"] is True
    assert ver_body["citations"] == []
    assert ver_body["claims"][0]["validatedText"] is None


# Scenario B: Membership revoked after commit blocks all history/lineage access
async def test_scenario_b_membership_revoked_blocks_history_and_lineage(hist_app, monkeypatch):
    _owner, member, _col, _doc, conv, msg = await _seed_member_answer(
        hist_app,
        monkeypatch,
        email="scen_b@example.com",
        doc_text="Executive bonus multiplier is 3x.",
        answer="Executive bonus multiplier is 3x [1].",
    )
    async with hist_app.state.session_factory() as db:
        m = (
            await db.execute(
                select(Membership).where(Membership.user_id == uuid.UUID(member["user"]["id"]))
            )
        ).scalar_one()
        await db.delete(m)
        await db.commit()

    async with make_client(hist_app) as member_c:
        for method, path in (
            ("GET", "/chat/conversations"),
            ("GET", f"/chat/conversations/{conv['id']}"),
            ("GET", f"/chat/messages/{msg['id']}/lineage"),
            ("POST", f"/chat/messages/{msg['id']}/verify-claims"),
            ("POST", f"/chat/messages/{msg['id']}/revalidate"),
        ):
            r = await member_c.request(method, path, headers=auth(member))
            assert r.status_code == 403, f"{method} {path} returned {r.status_code}"
            assert r.json()["error"]["code"] == "NO_MEMBERSHIP"


# Scenario C: Supporting document deleted after commit
async def test_scenario_c_deleted_document_redacts_history_and_verify(hist_app, monkeypatch):
    secret_phrase = "Merger target code name is Orion"
    _owner, member, _col, doc, conv, msg = await _seed_member_answer(
        hist_app,
        monkeypatch,
        email="scen_c@example.com",
        doc_text="Merger target code name is Orion.",
        answer="Merger target code name is Orion [1].",
    )
    async with hist_app.state.session_factory() as db:
        db_doc = await db.get(Document, uuid.UUID(doc["id"]))
        assert db_doc is not None
        await db.delete(db_doc)
        await db.commit()

    async with make_client(hist_app) as member_c:
        hist = await member_c.get(f"/chat/conversations/{conv['id']}", headers=auth(member))
        ver = await member_c.post(
            f"/chat/messages/{msg['id']}/verify-claims", headers=auth(member)
        )
        lin = await member_c.get(f"/chat/messages/{msg['id']}/lineage", headers=auth(member))

    for res in (hist, ver, lin):
        assert res.status_code == 200
        _assert_no_secret_in_payload(res.json(), secret_phrase)
    assert ver.json()["revalidationRequired"] is True


# Scenario D: Document version changed after commit
async def test_scenario_d_version_change_flags_stale_then_revalidates(hist_app, monkeypatch):
    old_phrase = "Old leave allowance is 12 days"
    _owner, member, _col, doc, conv, msg = await _seed_member_answer(
        hist_app,
        monkeypatch,
        email="scen_d@example.com",
        doc_text="Old leave allowance is 12 days per year.",
        answer="Old leave allowance is 12 days per year [1].",
    )

    # Bump Document version v1 -> v2 (and update stored chunk text to reflect v2)
    doc_uuid = uuid.UUID(doc["id"])
    async with hist_app.state.session_factory() as db:
        await db.execute(
            update(Document).where(Document.id == doc_uuid).values(version_number=2)
        )
        await db.execute(
            update(DocumentChunk)
            .where(DocumentChunk.document_id == doc_uuid)
            .values(text="Updated leave allowance is 24 days per year.")
        )
        await db.commit()

    async with make_client(hist_app) as member_c:
        conv_res = await member_c.get(f"/chat/conversations/{conv['id']}", headers=auth(member))
        list_res = await member_c.get("/chat/conversations", headers=auth(member))
        lin_res = await member_c.get(
            f"/chat/messages/{msg['id']}/lineage", headers=auth(member)
        )

    assert conv_res.status_code == 200
    a_msg = [m for m in conv_res.json()["messages"] if m["role"] == "assistant"][0]
    assert a_msg["revalidationRequired"] is True
    assert a_msg["citations"] == []
    assert old_phrase not in a_msg["content"]
    assert a_msg["claims"][0]["verificationStatus"] == "REVALIDATION_REQUIRED"
    assert a_msg["claims"][0]["validatedText"] is None
    _assert_no_secret_in_payload(list_res.json(), old_phrase)
    assert lin_res.json()["revalidationRequired"] is True


# Scenario E: KBPDE quarantine and SUSPICIOUS trust downgrade post-commit
async def test_scenario_e_kbpde_quarantine_and_suspicious_block_history(hist_app, monkeypatch):
    secret_phrase = "Vendor payout goes to account 7741"
    _owner, member, _col, doc, conv, msg = await _seed_member_answer(
        hist_app,
        monkeypatch,
        email="scen_e@example.com",
        doc_text="Vendor payout goes to account 7741 immediately.",
        answer="Vendor payout goes to account 7741 immediately [1].",
    )
    doc_uuid = uuid.UUID(doc["id"])

    # First downgrade to SUSPICIOUS (unblocked clause, but downgraded trust!)
    async with hist_app.state.session_factory() as db:
        await db.execute(
            update(Document).where(Document.id == doc_uuid).values(security_status="SUSPICIOUS")
        )
        await db.commit()

    async with make_client(hist_app) as member_c:
        sus_res = await member_c.get(f"/chat/conversations/{conv['id']}", headers=auth(member))
        sus_msg = [m for m in sus_res.json()["messages"] if m["role"] == "assistant"][0]
        assert sus_msg["revalidationRequired"] is True
        assert secret_phrase not in sus_msg["content"]

    # Now escalate to QUARANTINED -> all endpoints block completely
    async with hist_app.state.session_factory() as db:
        await db.execute(
            update(Document).where(Document.id == doc_uuid).values(security_status="QUARANTINED")
        )
        await db.commit()

    async with make_client(hist_app) as member_c:
        q_hist = await member_c.get(f"/chat/conversations/{conv['id']}", headers=auth(member))
        q_ver = await member_c.post(
            f"/chat/messages/{msg['id']}/verify-claims", headers=auth(member)
        )
        _assert_no_secret_in_payload(q_hist.json(), secret_phrase)
        _assert_no_secret_in_payload(q_ver.json(), secret_phrase)


# Scenario F: Other member or other tenant loses / lacks conversation access
async def test_scenario_f_conversation_access_isolated_across_users_and_tenants(
    hist_app, monkeypatch
):
    owner, _member, _col, _doc, conv, msg = await _seed_member_answer(
        hist_app,
        monkeypatch,
        email="scen_f1@example.com",
        doc_text="Disaster key rotation runs weekly.",
        answer="Disaster key rotation runs weekly [1].",
    )
    async with make_client(hist_app) as owner_c, make_client(hist_app) as outsider_c:
        outsider = await register(
            outsider_c, name="Outsider", email="outsider@example.com", org="OtherOrg"
        )
        # Even the tenant OWNER cannot read a member's private conversation history/lineage
        for client, sess in ((owner_c, owner), (outsider_c, outsider)):
            r1 = await client.get(f"/chat/conversations/{conv['id']}", headers=auth(sess))
            r2 = await client.get(f"/chat/messages/{msg['id']}/lineage", headers=auth(sess))
            r3 = await client.post(
                f"/chat/messages/{msg['id']}/verify-claims", headers=auth(sess)
            )
            assert r1.status_code == 404
            assert r2.status_code == 404
            assert r3.status_code == 404


# Scenario G: Multi-doc partial revocation, combined multi-doc claim, and zero-link fail closed
async def test_scenario_g_multidoc_partial_combined_and_unlinked_claims(hist_app, monkeypatch):
    answer = "Executive salary ceiling is 900k [1]. Standard holiday window starts January [2]."
    monkeypatch.setitem(_LLM_PROVIDERS, "groq", _mock_provider(answer))

    async with make_client(hist_app) as owner_c, make_client(hist_app) as member_c:
        owner = await register(
            owner_c, name="OwnerG", email="ownerg@example.com", org="MultiOrg"
        )
        member = await _invite_member(
            owner_c, owner, member_c, name="MemberG", email="memg@example.com"
        )
        col = await create_collection(owner_c, owner, name="Mixed")
        doc_secret = await _upload_and_grant(
            owner_c,
            owner,
            collection_id=col["id"],
            filename="exec.txt",
            content=b"Executive salary ceiling is 900k per board policy.",
            grantee_user_id=member["user"]["id"],
            classification="restricted",
        )
        doc_public = await _upload_and_grant(
            owner_c,
            owner,
            collection_id=col["id"],
            filename="holidays.txt",
            content=b"Standard holiday window starts January for every region.",
            classification="internal",
        )
        conv = (
            await member_c.post(
                "/chat/conversations",
                json={"title": "MixedQ", "collectionId": col["id"]},
                headers=auth(member),
            )
        ).json()
        asked = await member_c.post(
            f"/chat/conversations/{conv['id']}/messages",
            json={"role": "user", "content": "Executive salary ceiling and holiday window?"},
            headers=auth(member),
        )
        assert asked.status_code == 201, asked.text
        msg_id = uuid.UUID(asked.json()["id"])

        # Add a synthetic combined 2-doc claim linking BOTH doc_secret and doc_public, plus
        # verify zero-link fail-closed behavior if ClaimEvidenceLink rows are missing.
        async with hist_app.state.session_factory() as db:
            lins = (
                await db.execute(
                    select(AnswerEvidenceLineage).where(AnswerEvidenceLineage.message_id == msg_id)
                )
            ).scalars().all()
            by_doc = {lin.source_document_id: lin for lin in lins}
            comb_claim = AnswerClaim(
                id=uuid.uuid4(),
                tenant_id=uuid.UUID(owner["organizations"][0]["id"]),
                conversation_id=uuid.UUID(conv["id"]),
                message_id=msg_id,
                claim_index=3,
                claim_text="Combined bonus caps at 900k during January [1][2].",
                verification_status="VERIFIED",
                cleve_status="SUPPORTED",
                validated_text="Combined bonus caps at 900k during January [1][2].",
            )
            unlinked_claim = AnswerClaim(
                id=uuid.uuid4(),
                tenant_id=uuid.UUID(owner["organizations"][0]["id"]),
                conversation_id=uuid.UUID(conv["id"]),
                message_id=msg_id,
                claim_index=4,
                claim_text="Unlinked summary mentions secret 900k cap.",
                verification_status="VERIFIED",
                cleve_status="SUPPORTED",
                validated_text="Unlinked summary mentions secret 900k cap.",
            )
            db.add_all([comb_claim, unlinked_claim])
            await db.flush()
            db.add_all(
                [
                    ClaimEvidenceLink(
                        tenant_id=comb_claim.tenant_id,
                        claim_id=comb_claim.id,
                        lineage_id=by_doc[doc_secret["id"]].id,
                        document_id=uuid.UUID(doc_secret["id"]),
                        chunk_id=by_doc[doc_secret["id"]].chunk_id,
                    ),
                    ClaimEvidenceLink(
                        tenant_id=comb_claim.tenant_id,
                        claim_id=comb_claim.id,
                        lineage_id=by_doc[doc_public["id"]].id,
                        document_id=uuid.UUID(doc_public["id"]),
                        chunk_id=by_doc[doc_public["id"]].chunk_id,
                    ),
                ]
            )
            await db.commit()

        rev = await owner_c.post(
            f"/api/v1/documents/{doc_secret['id']}/revoke-access",
            json={"user_id": member["user"]["id"], "reason": "Audit"},
            headers=auth(owner),
        )
        assert rev.status_code == 200

        hist = await member_c.get(f"/chat/conversations/{conv['id']}", headers=auth(member))
        assistant = [m for m in hist.json()["messages"] if m["role"] == "assistant"][0]
        assert assistant["revalidationRequired"] is True
        # Secret claim, combined 2-doc claim, and zero-link claim are ALL redacted:
        assert "900k" not in assistant["content"]
        _assert_no_secret_in_payload(assistant["claims"], "900k")
        # Independent verified claim from doc_public remains intact:
        assert "Standard holiday window starts January" in assistant["content"]


# Scenario H: Cached answer blocked across both POST /messages and POST /messages/stream
async def test_scenario_h_cached_answer_blocked_after_revocation_or_version_change(
    hist_app, monkeypatch
):
    from app.services.rele_cache import ReleCacheService

    hist_app.state.rele_cache = ReleCacheService()
    secret_phrase = "Core backup runs at midnight"
    monkeypatch.setitem(
        _LLM_PROVIDERS,
        "groq",
        _mock_provider(
            f"{secret_phrase} [1].",
            empty_fallback="No authorized evidence is available for this question.",
        ),
    )

    async with make_client(hist_app) as owner_c, make_client(hist_app) as member_c:
        owner = await register(
            owner_c, name="OwnerH", email="ownerh@example.com", org="CacheOrg"
        )
        member = await _invite_member(
            owner_c, owner, member_c, name="MemberH", email="memh@example.com"
        )
        col = await create_collection(owner_c, owner, name="Docs")
        doc = await _upload_and_grant(
            owner_c,
            owner,
            collection_id=col["id"],
            filename="ops.txt",
            content=b"Core backup runs at midnight daily.",
            classification="internal",
        )
        conv = (
            await member_c.post(
                "/chat/conversations",
                json={"title": "Ops", "collectionId": col["id"]},
                headers=auth(member),
            )
        ).json()
        # First query populates ReleCacheService answer cache
        q1 = await member_c.post(
            f"/chat/conversations/{conv['id']}/messages",
            json={"role": "user", "content": "When does core backup run?"},
            headers=auth(member),
        )
        assert q1.status_code == 201

        # Now revoke member's access and bump doc version directly in DB without calling cache API
        doc_uuid = uuid.UUID(doc["id"])
        async with hist_app.state.session_factory() as db:
            await db.execute(
                update(Document).where(Document.id == doc_uuid).values(version_number=2)
            )
            await db.commit()
        rev = await owner_c.post(
            f"/api/v1/documents/{doc['id']}/revoke-access",
            json={"user_id": member["user"]["id"], "reason": "Revoked"},
            headers=auth(owner),
        )
        assert rev.status_code == 200

        # Neither blocking nor SSE streaming endpoint may return the cached answer
        q2 = await member_c.post(
            f"/chat/conversations/{conv['id']}/messages",
            json={"role": "user", "content": "When does core backup run?"},
            headers=auth(member),
        )
        assert q2.status_code == 201
        assert secret_phrase not in q2.json()["content"]
        assert q2.json()["citations"] == []

        s2 = await member_c.post(
            f"/chat/conversations/{conv['id']}/messages/stream",
            json={"role": "user", "content": "When does core backup run?"},
            headers=auth(member),
        )
        assert s2.status_code == 200
        assert secret_phrase not in s2.text


# Transaction atomicity: failed lineage write rolls back assistant AND user message
async def test_persistence_atomicity_lineage_failure_rolls_back_message(hist_app, monkeypatch):
    from app.services.rele_service import ReleLineageService

    monkeypatch.setitem(
        _LLM_PROVIDERS, "groq", _mock_provider("Internal SLA is 99.9 percent [1].")
    )

    async def fail_lineage(*args, **kwargs):
        raise RuntimeError("Simulated lineage persistence failure")

    monkeypatch.setattr(ReleLineageService, "record_message_lineage", fail_lineage)

    async with make_client(hist_app) as client:
        owner = await register(
            client, name="Atom", email="atom@example.com", org="AtomOrg"
        )
        col = await create_collection(client, owner, name="SLA")
        await _upload_and_grant(
            client,
            owner,
            collection_id=col["id"],
            filename="sla.txt",
            content=b"Internal SLA is 99.9 percent uptime.",
            classification="internal",
        )
        conv = (
            await client.post(
                "/chat/conversations",
                json={"title": "SLA", "collectionId": col["id"]},
                headers=auth(owner),
            )
        ).json()
        res = await client.post(
            f"/chat/conversations/{conv['id']}/messages/stream",
            json={"role": "user", "content": "What is the SLA?"},
            headers=auth(owner),
        )
        assert res.status_code == 200
        assert "SERVICE_UNAVAILABLE" in res.text

    async with hist_app.state.session_factory() as verify_db:
        msg_cnt = (await verify_db.execute(select(func.count()).select_from(Message))).scalar_one()
        lin_cnt = (
            await verify_db.execute(select(func.count()).select_from(AnswerEvidenceLineage))
        ).scalar_one()
    assert msg_cnt == 0 and lin_cnt == 0
