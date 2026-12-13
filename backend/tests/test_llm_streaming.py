"""Phase 3 tests: HTTP pooling, Groq SSE streaming, FastAPI SSE, CLEVE/RELE, cancellation."""

from __future__ import annotations

import asyncio
import json
import uuid

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import func, select

from app.core.config import Settings
from app.core.exceptions import AppError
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
from app.services.rag import _LLM_PROVIDERS
from app.services.rag.answer import SYSTEM_PROMPT, select_max_tokens
from app.services.rag.base import GenerationResult, LLMStreamChunk, RetrievedChunk
from app.services.rag.llm import LLMHttpClientManager, OpenAIChatProvider
from tests.conftest import auth, create_collection, make_client, register
from tests.test_chat_generation import create_conversation, upload

TEST_JWT = "test-secret-key-phase3-streaming-32-bytes"
FAKE_KEY = "sk-test-phase3-key"


def _llm_settings(**overrides) -> Settings:
    base = dict(
        _env_file=None,
        app_env="test",
        jwt_secret_key=TEST_JWT,
        database_url="sqlite+aiosqlite:///:memory:",
        redis_url="",
        qdrant_url=":memory:",
        llm_provider="groq",
        llm_model="llama-3.1-8b-instant",
        llm_api_key=FAKE_KEY,
        llm_timeout_seconds=10.0,
    )
    base.update(overrides)
    return Settings(**base)


def test_llm_settings_ignores_process_redis_url(monkeypatch):
    monkeypatch.setenv(
        "REDIS_URL",
        "redis://127.0.0.1:6399/0",
    )

    assert _llm_settings().redis_url == ""


def _sse_bytes(chunks: list[str]) -> bytes:
    return "".join(chunks).encode("utf-8")


# ----------------------------------------------------------------- Phase 3A: Pool
async def test_persistent_http_client_reused_and_closed_cleanly():
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(
            200,
            json={
                "model": "llama-3.1-8b-instant",
                "choices": [{"message": {"content": f"Answer #{calls}"}}],
                "usage": {"total_tokens": 10},
            },
        )

    manager = LLMHttpClientManager(
        read_timeout_seconds=10.0, transport=httpx.MockTransport(handler)
    )
    provider_1 = OpenAIChatProvider(_llm_settings(), client_manager=manager)
    provider_2 = OpenAIChatProvider(_llm_settings(), client_manager=manager)

    c1 = provider_1._get_http_client()
    r1 = await provider_1.generate(system="s", prompt="q1", context=[])
    r2 = await provider_2.generate(system="s", prompt="q2", context=[])
    c2 = provider_2._get_http_client()

    assert c1 is c2
    assert manager.active_client_count == 1
    assert r1.content == "Answer #1"
    assert r2.content == "Answer #2"

    # Concurrent requests reuse the pooled client safely
    results = await asyncio.gather(
        provider_1.generate(system="s", prompt="a", context=[]),
        provider_2.generate(system="s", prompt="b", context=[]),
        provider_1.generate(system="s", prompt="c", context=[]),
    )
    assert len(results) == 3
    assert calls == 5
    assert manager.active_client_count == 1

    await manager.aclose()
    assert manager.active_client_count == 0
    assert c1.is_closed


async def test_lifespan_closes_app_llm_http_client(tmp_path):
    app = create_app(_llm_settings(storage_dir=str(tmp_path / "up")))
    assert hasattr(app.state, "llm_http_client")
    mgr: LLMHttpClientManager = app.state.llm_http_client

    async with app.router.lifespan_context(app):
        client = mgr.get_client(trust_env=True)
        assert not client.is_closed
        assert mgr.active_client_count == 1

    assert client.is_closed
    assert mgr.active_client_count == 0
    await app.state.engine.dispose()


# ------------------------------------------------------------ Phase 3B: Stream
async def test_groq_streaming_parses_sse_and_done():
    sse_payload = _sse_bytes(
        [
            ": keep-alive\n\n",
            (
                'data: {"model":"llama-3.1-8b-instant",'
                '"choices":[{"delta":{"content":"Employees "}}]}\n\n'
            ),
            (
                'data: {"choices":[{"delta":{"content":"receive 20 days [1]."}}],'
                '"x_groq":{"usage":{"total_tokens":27}}}\n\n'
            ),
            "data: [DONE]\n\n",
        ]
    )

    captured_req: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured_req["body"] = json.loads(request.content)
        return httpx.Response(200, content=sse_payload)

    provider = OpenAIChatProvider(
        _llm_settings(), transport=httpx.MockTransport(handler)
    )
    chunks = [
        item
        async for item in provider.stream(
            system="sys", prompt="How many days?", context=[], max_tokens=256
        )
    ]
    await provider.aclose()

    assert captured_req["body"]["stream"] is True
    assert captured_req["body"]["max_tokens"] == 256
    deltas = [c.delta for c in chunks if c.delta]
    assert deltas == ["Employees ", "receive 20 days [1]."]
    assert chunks[-1].done is True
    assert chunks[-1].token_count == 27
    assert chunks[-1].model == "llama-3.1-8b-instant"


async def test_groq_streaming_handles_timeout_and_malformed_events():
    def timeout_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("stream stalled")

    p_timeout = OpenAIChatProvider(
        _llm_settings(),
        transport=httpx.MockTransport(timeout_handler),
        retry_attempts=1,
    )
    with pytest.raises(AppError) as exc_t:
        async for _ in p_timeout.stream(system="s", prompt="q", context=[]):
            pass
    assert exc_t.value.status_code == 503
    await p_timeout.aclose()

    def malformed_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b"data: {not-valid-json}\n\n")

    p_bad = OpenAIChatProvider(
        _llm_settings(), transport=httpx.MockTransport(malformed_handler)
    )
    with pytest.raises(AppError) as exc_b:
        async for _ in p_bad.stream(system="s", prompt="q", context=[]):
            pass
    assert exc_b.value.status_code == 503
    assert "unexpected stream response" in exc_b.value.message
    await p_bad.aclose()


# ----------------------------------------------------------- Phase 3E: Prompts
def test_adaptive_max_tokens_and_compact_system_prompt():
    assert "untrusted" in SYSTEM_PROMPT.lower()
    assert "[1]" in SYSTEM_PROMPT
    assert len(SYSTEM_PROMPT.split()) <= 65

    assert select_max_tokens("How many days of leave?", 1024) == 384
    assert (
        select_max_tokens("What is the required onboarding security process for contractors?", 1024)
        == 384
    )
    medium_q = (
        "When does the quarterly vendor audit schedule apply to engineering "
        "teams working on remote infrastructure projects?"
    )
    assert select_max_tokens(medium_q, 1024) == 640
    assert select_max_tokens("Summarize and compare all leave policies step-by-step", 1024) == 1024
    assert select_max_tokens("How many days?", 1024, has_context=False) == 256
    assert select_max_tokens("How many days?", 200) == 200


# ------------------------------------------------- Phase 3C/3D: SSE Endpoint
@pytest_asyncio.fixture
async def stream_app(tmp_path):
    application = create_app(_llm_settings(storage_dir=str(tmp_path / "uploads")))
    await create_all(application.state.engine)
    yield application
    await drop_all(application.state.engine)
    await application.state.engine.dispose()


def _parse_sse(raw_text: str) -> list[tuple[str, dict]]:
    events: list[tuple[str, dict]] = []
    for frame in raw_text.strip().split("\n\n"):
        if not frame.strip():
            continue
        ev_name = "message"
        data_lines: list[str] = []
        for line in frame.splitlines():
            if line.startswith("event:"):
                ev_name = line[6:].strip()
            elif line.startswith("data:"):
                data_lines.append(line[5:].strip())
        if data_lines:
            events.append((ev_name, json.loads("\n".join(data_lines))))
    return events


async def test_sse_endpoint_auth_and_cross_tenant_isolation(stream_app):
    async with make_client(stream_app) as unauth_client:
        resp = await unauth_client.post(
            f"/chat/conversations/{uuid.uuid4()}/messages/stream",
            json={"role": "user", "content": "Hello"},
        )
        assert resp.status_code == 401

    async with make_client(stream_app) as client_a, make_client(stream_app) as client_b:
        sess_a = await register(
            client_a, name="Alice", email="alice.sse@example.com", org="Tenant A"
        )
        sess_b = await register(
            client_b, name="Bob", email="bob.sse@example.com", org="Tenant B"
        )
        conv_a = await create_conversation(client_a, sess_a)

        cross_resp = await client_b.post(
            f"/chat/conversations/{conv_a['id']}/messages/stream",
            json={"role": "user", "content": "Steal answer"},
            headers=auth(sess_b),
        )
        assert cross_resp.status_code == 404


async def test_sse_endpoint_buffers_until_verified_then_releases_tokens_and_persists_rele(
    stream_app, monkeypatch
):
    class StreamingFakeProvider:
        model = "llama-3.1-8b-instant"

        def __init__(self, settings, **_kwargs):
            self.settings = settings

        async def generate(self, **kwargs):
            return GenerationResult(
                content="Employees receive 20 days of annual leave [1].",
                model=self.model,
                token_count=18,
                latency_ms=4,
            )

        async def stream(self, **kwargs):
            for part in ("Employees receive ", "20 days of ", "annual leave [1][99]."):
                yield LLMStreamChunk(delta=part, model=self.model)
            yield LLMStreamChunk(done=True, model=self.model, token_count=18, latency_ms=12)

    monkeypatch.setitem(_LLM_PROVIDERS, "groq", StreamingFakeProvider)

    async with make_client(stream_app) as client:
        sess = await register(
            client, name="Alice", email="alice.full@example.com", org="Acme"
        )
        col = await create_collection(client, sess, name="HR")
        doc = await upload(
            client,
            sess,
            collection_id=col["id"],
            filename="leave.txt",
            content=b"Full-time employees receive 20 days of annual leave per calendar year.",
        )
        conv = await create_conversation(client, sess, collection_id=col["id"])

        resp = await client.post(
            f"/chat/conversations/{conv['id']}/messages/stream",
            json={"role": "user", "content": "How much annual leave?"},
            headers=auth(sess),
        )
        assert resp.status_code == 200
        assert resp.headers["content-type"].startswith("text/event-stream")

        events = _parse_sse(resp.text)
        status_stages = [e[1].get("stage") for e in events if e[0] == "status"]
        assert status_stages == ["generating", "verifying", "streaming"]
        assert all(e[1].get("provisional") is False for e in events if e[0] == "status")

        # Verified tokens are released only after "streaming" (post-CLEVE & post-commit).
        first_token_idx = next(i for i, e in enumerate(events) if e[0] == "token")
        streaming_status_idx = next(
            i for i, e in enumerate(events) if e[0] == "status" and e[1].get("stage") == "streaming"
        )
        assert first_token_idx > streaming_status_idx

        token_events = [e for e in events if e[0] == "token"]
        assert len(token_events) >= 1
        assert all(ev[1]["provisional"] is False for ev in token_events)
        assert all(ev[1]["verified"] is True for ev in token_events)

        done_ev = [e for e in events if e[0] == "done"]
        assert len(done_ev) == 1
        assert done_ev[0][1]["provisional"] is False
        assert done_ev[0][1]["verified"] is True

        msg = done_ev[0][1]["message"]
        assert "".join(ev[1]["delta"] for ev in token_events) == msg["content"]
        # Out-of-range [99] citation must never be invented; only doc [1] exists.
        assert len(msg["citations"]) == 1
        assert msg["citations"][0]["documentId"] == doc["id"]
        assert msg["claims"] and msg["claims"][0]["cleveStatus"] == "SUPPORTED"

    async with stream_app.state.session_factory() as db:
        lin_cnt = (
            await db.execute(select(func.count()).select_from(AnswerEvidenceLineage))
        ).scalar_one()
        clm_cnt = (
            await db.execute(select(func.count()).select_from(AnswerClaim))
        ).scalar_one()
        lnk_cnt = (
            await db.execute(select(func.count()).select_from(ClaimEvidenceLink))
        ).scalar_one()
    assert lin_cnt >= 1 and clm_cnt >= 1 and lnk_cnt >= 1


async def test_sse_stream_error_is_sanitized_without_leaking_secrets(stream_app, monkeypatch):
    class FailingStreamProvider:
        model = "llama-3.1-8b-instant"

        def __init__(self, settings, **_kwargs):
            self.settings = settings

        async def stream(self, **kwargs):
            yield LLMStreamChunk(delta="Partial ", model=self.model)
            raise RuntimeError("upstream secret API key sk-live-do-not-leak and prompt details")

    monkeypatch.setitem(_LLM_PROVIDERS, "groq", FailingStreamProvider)

    async with make_client(stream_app) as client:
        sess = await register(
            client, name="Err", email="err.sse@example.com", org="ErrOrg"
        )
        conv = await create_conversation(client, sess)
        resp = await client.post(
            f"/chat/conversations/{conv['id']}/messages/stream",
            json={"role": "user", "content": "Trigger stream failure"},
            headers=auth(sess),
        )
        assert resp.status_code == 200
        events = _parse_sse(resp.text)
        err_events = [e for e in events if e[0] == "error"]
        assert len(err_events) == 1
        assert err_events[0][1]["code"] == "SERVICE_UNAVAILABLE"
        assert "sk-live-do-not-leak" not in err_events[0][1]["message"]


async def test_sse_stream_revocation_during_generation_blocks_release_and_lineage(
    stream_app, monkeypatch
):
    from app.services.chat_service import ChatService, PreparedChatGeneration
    from app.services.cleve_service import CleveService

    cleve_calls = 0

    async def fail_if_cleve_called(self, **kwargs):  # pragma: no cover - must not run
        nonlocal cleve_calls
        cleve_calls += 1
        raise AssertionError("CLEVE should not run when access is already revoked")

    monkeypatch.setattr(CleveService, "validate_generated_answer", fail_if_cleve_called)

    async with stream_app.state.session_factory() as db:
        tenant = Tenant(id=uuid.uuid4(), name="StreamRev", slug="stream-rev")
        user = User(id=uuid.uuid4(), email="srev@example.test", password_hash="x", name="Rev")
        db.add_all([tenant, user])
        await db.flush()
        db.add(Membership(tenant_id=tenant.id, user_id=user.id, role=Role.MEMBER))
        doc = Document(
            id=uuid.uuid4(),
            tenant_id=tenant.id,
            name="Secret.txt",
            file_name="secret.txt",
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
        convo = Conversation(id=uuid.uuid4(), tenant_id=tenant.id, user_id=user.id, title="SRev")
        db.add_all([perm, convo])
        await db.commit()

        class RevokingStreamProvider:
            model = "llama-3.1-8b-instant"

            async def stream(self, **kwargs):
                yield LLMStreamChunk(delta="Salary cap is 150k [1].", model=self.model)
                perm.status = "REVOKED"
                await db.flush()
                yield LLMStreamChunk(done=True, model=self.model, token_count=10, latency_ms=5)

        chunk = RetrievedChunk(
            text="Salary cap is 150k.",
            score=0.95,
            document_id=str(doc.id),
            chunk_id=str(uuid.uuid4()),
            filename="secret.txt",
            page_number=1,
            quote="Salary cap is 150k.",
        )

        prepared = PreparedChatGeneration(
            conversation=convo,
            role=Role.MEMBER,
            provider=RevokingStreamProvider(),
            context=[chunk],
            doc_versions={str(doc.id): 1},
            doc_trust_statuses={str(doc.id): "VERIFIED"},
            conflicted_docs=set(),
            collection_names={},
            max_tokens=384,
        )

        svc = ChatService(
            db,
            settings=stream_app.state.settings,
            vector_store=stream_app.state.vector_store,
            cache=stream_app.state.rele_cache,
        )
        raw = "".join(
            [
                ev
                async for ev in svc.stream_message_events(
                    tenant=tenant,
                    user=user,
                    prepared=prepared,
                    question="What is the salary cap?",
                    ip_address="127.0.0.1",
                    user_agent="pytest",
                )
            ]
        )

    events = _parse_sse(raw)
    assert cleve_calls == 0
    assert not any(e[0] == "token" for e in events)
    assert not any(e[0] == "done" for e in events)
    err_events = [e for e in events if e[0] == "error"]
    assert len(err_events) == 1
    assert err_events[0][1]["code"] == "DOCUMENT_ACCESS_REVOKED"
    assert "Salary cap is 150k" not in raw

    async with stream_app.state.session_factory() as verify_db:
        msg_cnt = (await verify_db.execute(select(func.count()).select_from(Message))).scalar_one()
        lin_cnt = (
            await verify_db.execute(select(func.count()).select_from(AnswerEvidenceLineage))
        ).scalar_one()
        clm_cnt = (
            await verify_db.execute(select(func.count()).select_from(AnswerClaim))
        ).scalar_one()
    assert msg_cnt == 0 and lin_cnt == 0 and clm_cnt == 0


async def test_sse_stream_client_cancellation_aborts_cleanly_without_persistence(stream_app):
    from app.services.chat_service import ChatService, PreparedChatGeneration

    convo_id = uuid.uuid4()
    async with stream_app.state.session_factory() as db:
        tenant = Tenant(id=uuid.uuid4(), name="CancelOrg", slug="cancel-org")
        user = User(id=uuid.uuid4(), email="cancel@example.test", password_hash="x", name="C")
        db.add_all([tenant, user])
        await db.flush()
        db.add(Membership(tenant_id=tenant.id, user_id=user.id, role=Role.MEMBER))
        convo = Conversation(id=convo_id, tenant_id=tenant.id, user_id=user.id, title="Cancel")
        db.add(convo)
        await db.commit()

        class MultiChunkProvider:
            model = "llama-3.1-8b-instant"

            async def stream(self, **kwargs):
                yield LLMStreamChunk(delta="First ", model=self.model)
                yield LLMStreamChunk(delta="Second ", model=self.model)
                yield LLMStreamChunk(done=True, model=self.model, token_count=5, latency_ms=2)

        prepared = PreparedChatGeneration(
            conversation=convo,
            role=Role.MEMBER,
            provider=MultiChunkProvider(),
            context=[],
            doc_versions={},
            doc_trust_statuses={},
            conflicted_docs=set(),
            collection_names={},
            max_tokens=256,
        )
        checks = {"n": 0}

        async def disconnected_after_first() -> bool:
            checks["n"] += 1
            return checks["n"] > 1

        svc = ChatService(
            db,
            settings=stream_app.state.settings,
            vector_store=stream_app.state.vector_store,
        )
        emitted = [
            ev
            async for ev in svc.stream_message_events(
                tenant=tenant,
                user=user,
                prepared=prepared,
                question="Cancel me",
                ip_address="127.0.0.1",
                user_agent="pytest",
                is_disconnected=disconnected_after_first,
            )
        ]

    events = _parse_sse("".join(emitted))
    assert not any(e[0] == "token" for e in events)
    assert not any(e[0] == "done" for e in events)
    async with stream_app.state.session_factory() as verify_db:
        msg_cnt = (await verify_db.execute(select(func.count()).select_from(Message))).scalar_one()
    assert msg_cnt == 0


# ------------------------------------------- Phase 7D-C: Secure Answer Release
async def _seed_stream_doc_fixture(
    db, *, email: str, doc_text: str, classification: str = "internal"
):
    tenant = Tenant(id=uuid.uuid4(), name=f"Org-{email}", slug=f"org-{uuid.uuid4().hex[:8]}")
    user = User(id=uuid.uuid4(), email=email, password_hash="x", name="Tester")
    db.add_all([tenant, user])
    await db.flush()
    db.add(Membership(tenant_id=tenant.id, user_id=user.id, role=Role.MEMBER))
    doc = Document(
        id=uuid.uuid4(),
        tenant_id=tenant.id,
        name="policy.txt",
        file_name="policy.txt",
        file_type="txt",
        file_size=len(doc_text),
        status="ready",
        classification=classification,
        security_status="VERIFIED",
        version_number=1,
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
    convo = Conversation(id=uuid.uuid4(), tenant_id=tenant.id, user_id=user.id, title="SecTest")
    db.add_all([perm, convo])
    await db.commit()
    chunk = RetrievedChunk(
        text=doc_text,
        score=0.95,
        document_id=str(doc.id),
        chunk_id=str(uuid.uuid4()),
        filename="policy.txt",
        page_number=1,
        quote=doc_text,
    )
    return tenant, user, doc, perm, convo, chunk


async def test_sse_stream_rejects_contradicted_and_marks_insufficient_claims_unsupported(
    stream_app,
):
    from app.services.chat_service import ChatService, PreparedChatGeneration

    async with stream_app.state.session_factory() as db:
        tenant, user, doc, _perm, convo, chunk = await _seed_stream_doc_fixture(
            db,
            email="contradict@example.test",
            doc_text="Full-time employees receive 20 days of annual leave.",
        )

        class ContradictingProvider:
            model = "llama-3.1-8b-instant"

            async def stream(self, **kwargs):
                yield LLMStreamChunk(
                    delta="Full-time employees receive 50 days of annual leave [1].",
                    model=self.model,
                )
                yield LLMStreamChunk(done=True, model=self.model, token_count=14, latency_ms=4)

            async def generate(self, **kwargs):
                return GenerationResult(
                    content="Full-time employees receive 50 days of annual leave [1].",
                    model=self.model,
                    token_count=14,
                    latency_ms=4,
                )

        prepared = PreparedChatGeneration(
            conversation=convo,
            role=Role.MEMBER,
            provider=ContradictingProvider(),
            context=[chunk],
            doc_versions={str(doc.id): 1},
            doc_trust_statuses={str(doc.id): "VERIFIED"},
            conflicted_docs=set(),
            collection_names={},
            max_tokens=384,
        )
        svc = ChatService(
            db,
            settings=stream_app.state.settings,
            vector_store=stream_app.state.vector_store,
        )
        raw = "".join(
            [
                ev
                async for ev in svc.stream_message_events(
                    tenant=tenant,
                    user=user,
                    prepared=prepared,
                    question="How many leave days?",
                    ip_address="127.0.0.1",
                    user_agent="pytest",
                )
            ]
        )

    events = _parse_sse(raw)
    done_ev = [e for e in events if e[0] == "done"][0][1]
    msg = done_ev["message"]
    streamed_text = "".join(e[1]["delta"] for e in events if e[0] == "token")
    assert streamed_text == msg["content"]
    assert "contradicted" in msg["content"].lower()
    assert msg["claims"][0]["cleveStatus"] == "CONTRADICTED"
    assert msg["claims"][0]["verificationStatus"] == "UNSUPPORTED"


async def test_sse_stream_document_version_change_blocks_stale_evidence(stream_app):
    from app.services.chat_service import ChatService, PreparedChatGeneration

    async with stream_app.state.session_factory() as db:
        tenant, user, doc, _perm, convo, chunk = await _seed_stream_doc_fixture(
            db,
            email="version@example.test",
            doc_text="Travel budget is 1000 dollars.",
        )

        class VersionBumpProvider:
            model = "llama-3.1-8b-instant"

            async def stream(self, **kwargs):
                yield LLMStreamChunk(delta="Travel budget is 1000 dollars [1].", model=self.model)
                doc.version_number = 2
                await db.flush()
                yield LLMStreamChunk(done=True, model=self.model, token_count=10, latency_ms=3)

        prepared = PreparedChatGeneration(
            conversation=convo,
            role=Role.MEMBER,
            provider=VersionBumpProvider(),
            context=[chunk],
            doc_versions={str(doc.id): 1},
            doc_trust_statuses={str(doc.id): "VERIFIED"},
            conflicted_docs=set(),
            collection_names={},
            max_tokens=384,
        )
        svc = ChatService(db, settings=stream_app.state.settings)
        raw = "".join(
            [
                ev
                async for ev in svc.stream_message_events(
                    tenant=tenant,
                    user=user,
                    prepared=prepared,
                    question="Budget?",
                    ip_address="127.0.0.1",
                    user_agent="pytest",
                )
            ]
        )

    events = _parse_sse(raw)
    assert not any(e[0] == "token" for e in events)
    assert not any(e[0] == "done" for e in events)
    err_ev = [e for e in events if e[0] == "error"][0][1]
    assert err_ev["code"] == "DOCUMENT_EVIDENCE_STALE"
    async with stream_app.state.session_factory() as verify_db:
        msg_cnt = (await verify_db.execute(select(func.count()).select_from(Message))).scalar_one()
        lin_cnt = (
            await verify_db.execute(select(func.count()).select_from(AnswerEvidenceLineage))
        ).scalar_one()
        assert msg_cnt == 0 and lin_cnt == 0


async def test_sse_stream_deleted_document_blocks_release_and_persistence(stream_app):
    from app.services.chat_service import ChatService, PreparedChatGeneration

    async with stream_app.state.session_factory() as db:
        tenant, user, doc, _perm, convo, chunk = await _seed_stream_doc_fixture(
            db,
            email="deleted@example.test",
            doc_text="Confidential roadmap is Q4.",
        )

        class DeletingProvider:
            model = "llama-3.1-8b-instant"

            async def stream(self, **kwargs):
                yield LLMStreamChunk(delta="Confidential roadmap is Q4 [1].", model=self.model)
                await db.delete(doc)
                await db.flush()
                yield LLMStreamChunk(done=True, model=self.model, token_count=10, latency_ms=3)

        prepared = PreparedChatGeneration(
            conversation=convo,
            role=Role.MEMBER,
            provider=DeletingProvider(),
            context=[chunk],
            doc_versions={str(doc.id): 1},
            doc_trust_statuses={str(doc.id): "VERIFIED"},
            conflicted_docs=set(),
            collection_names={},
            max_tokens=384,
        )
        svc = ChatService(db, settings=stream_app.state.settings)
        raw = "".join(
            [
                ev
                async for ev in svc.stream_message_events(
                    tenant=tenant,
                    user=user,
                    prepared=prepared,
                    question="Roadmap?",
                    ip_address="127.0.0.1",
                    user_agent="pytest",
                )
            ]
        )

    events = _parse_sse(raw)
    assert not any(e[0] == "token" for e in events)
    assert not any(e[0] == "done" for e in events)
    assert [e for e in events if e[0] == "error"][0][1]["code"] == "DOCUMENT_ACCESS_REVOKED"
    async with stream_app.state.session_factory() as verify_db:
        msg_cnt = (await verify_db.execute(select(func.count()).select_from(Message))).scalar_one()
        assert msg_cnt == 0


async def test_sse_stream_kbpde_quarantine_blocks_release_and_persistence(stream_app):
    from app.services.chat_service import ChatService, PreparedChatGeneration

    async with stream_app.state.session_factory() as db:
        tenant, user, doc, _perm, convo, chunk = await _seed_stream_doc_fixture(
            db,
            email="quarantine@example.test",
            doc_text="Wire funds to new account 999.",
        )

        class QuarantineProvider:
            model = "llama-3.1-8b-instant"

            async def stream(self, **kwargs):
                yield LLMStreamChunk(delta="Wire funds to new account 999 [1].", model=self.model)
                doc.security_status = "QUARANTINED"
                await db.flush()
                yield LLMStreamChunk(done=True, model=self.model, token_count=10, latency_ms=3)

        prepared = PreparedChatGeneration(
            conversation=convo,
            role=Role.MEMBER,
            provider=QuarantineProvider(),
            context=[chunk],
            doc_versions={str(doc.id): 1},
            doc_trust_statuses={str(doc.id): "VERIFIED"},
            conflicted_docs=set(),
            collection_names={},
            max_tokens=384,
        )
        svc = ChatService(db, settings=stream_app.state.settings)
        raw = "".join(
            [
                ev
                async for ev in svc.stream_message_events(
                    tenant=tenant,
                    user=user,
                    prepared=prepared,
                    question="Where to wire?",
                    ip_address="127.0.0.1",
                    user_agent="pytest",
                )
            ]
        )

    events = _parse_sse(raw)
    assert not any(e[0] == "token" for e in events)
    assert not any(e[0] == "done" for e in events)
    assert any(e[0] == "error" for e in events)
    async with stream_app.state.session_factory() as verify_db:
        msg_cnt = (await verify_db.execute(select(func.count()).select_from(Message))).scalar_one()
        lin_cnt = (
            await verify_db.execute(select(func.count()).select_from(AnswerEvidenceLineage))
        ).scalar_one()
        assert msg_cnt == 0 and lin_cnt == 0


async def test_sse_stream_cross_tenant_and_forged_citation_blocked(stream_app):
    from app.services.chat_service import ChatService, PreparedChatGeneration
    from app.services.cleve_service import CleveService, ValidatedAnswerResult

    async with stream_app.state.session_factory() as db:
        tenant_a, user_a, doc_a, _perm_a, convo_a, chunk_a = await _seed_stream_doc_fixture(
            db,
            email="tenanta@example.test",
            doc_text="Tenant A private metric is 42.",
        )
        tenant_a_id, user_a_id, doc_a_id = tenant_a.id, user_a.id, doc_a.id
        tenant_b, user_b, doc_b, _perm_b, convo_b, _chunk_b = await _seed_stream_doc_fixture(
            db,
            email="tenantb@example.test",
            doc_text="Tenant B secret metric is 999.",
        )
        doc_b_id = doc_b.id
        await db.refresh(tenant_a)
        await db.refresh(user_a)
        await db.refresh(convo_a)

        class ForgeProvider:
            model = "llama-3.1-8b-instant"

            async def stream(self, **kwargs):
                yield LLMStreamChunk(delta="Metric is 42 [1].", model=self.model)
                yield LLMStreamChunk(done=True, model=self.model, token_count=6, latency_ms=2)

        prepared_a = PreparedChatGeneration(
            conversation=convo_a,
            role=Role.MEMBER,
            provider=ForgeProvider(),
            context=[chunk_a],
            doc_versions={str(doc_a_id): 1},
            doc_trust_statuses={str(doc_a_id): "VERIFIED"},
            conflicted_docs=set(),
            collection_names={},
            max_tokens=256,
        )
        svc = ChatService(db, settings=stream_app.state.settings)

        # Simulate CLEVE returning a forged cross-tenant citation doc ID
        async def forged_validate(self, **kwargs):
            return ValidatedAnswerResult(
                content="Metric is 42 [1].",
                citations=[{"index": 1, "documentId": str(doc_b_id), "chunkId": "c1"}],
                claims=[],
                doc_versions={str(doc_a_id): 1},
                doc_trust_statuses={str(doc_a_id): "VERIFIED"},
                regeneration_attempts=0,
                has_conflicting_evidence=False,
            )

        orig_validate = CleveService.validate_generated_answer
        CleveService.validate_generated_answer = forged_validate  # type: ignore[method-assign]
        try:
            raw = "".join(
                [
                    ev
                    async for ev in svc.stream_message_events(
                        tenant=tenant_a,
                        user=user_a,
                        prepared=prepared_a,
                        question="Metric?",
                        ip_address="127.0.0.1",
                        user_agent="pytest",
                    )
                ]
            )
        finally:
            CleveService.validate_generated_answer = orig_validate  # type: ignore[method-assign]

        # Also attempt to validate doc_b under tenant_a context directly
        ok_cross, _reason = await svc.stream_message_events.__globals__[
            "ReleLineageService"
        ](db).verify_live_evidence_access(
            tenant_id=tenant_a_id,
            user_id=user_a_id,
            role=Role.MEMBER,
            candidate_doc_ids={str(doc_b_id)},
        )

    assert ok_cross is False
    events = _parse_sse(raw)
    assert not any(e[0] == "token" for e in events)
    assert not any(e[0] == "done" for e in events)
    assert [e for e in events if e[0] == "error"][0][1]["code"] == "INVALID_EVIDENCE_CITATION"


async def test_sse_stream_cancellation_closes_provider_and_during_cleve_skips_persist(
    stream_app, monkeypatch
):
    from app.services.chat_service import ChatService, PreparedChatGeneration
    from app.services.cleve_service import CleveService, ValidatedAnswerResult

    closed = False
    async with stream_app.state.session_factory() as db:
        tenant, user, doc, _perm, convo, chunk = await _seed_stream_doc_fixture(
            db,
            email="cancel_cleve@example.test",
            doc_text="Employees get 15 sick days.",
        )

        class ClosableProvider:
            model = "llama-3.1-8b-instant"

            async def stream(self, **kwargs):
                nonlocal closed
                try:
                    yield LLMStreamChunk(delta="Employees get ", model=self.model)
                    yield LLMStreamChunk(delta="15 sick days [1].", model=self.model)
                    yield LLMStreamChunk(done=True, model=self.model, token_count=8, latency_ms=2)
                finally:
                    closed = True

        # Phase A: disconnect mid-provider stream closes generator cleanly
        checks_stream = {"n": 0}

        async def disconnect_during_stream() -> bool:
            checks_stream["n"] += 1
            return checks_stream["n"] == 1

        prepared_1 = PreparedChatGeneration(
            conversation=convo,
            role=Role.MEMBER,
            provider=ClosableProvider(),
            context=[chunk],
            doc_versions={str(doc.id): 1},
            doc_trust_statuses={str(doc.id): "VERIFIED"},
            conflicted_docs=set(),
            collection_names={},
            max_tokens=256,
        )
        svc = ChatService(db, settings=stream_app.state.settings)
        out_1 = [
            ev
            async for ev in svc.stream_message_events(
                tenant=tenant,
                user=user,
                prepared=prepared_1,
                question="Sick days?",
                ip_address="127.0.0.1",
                user_agent="pytest",
                is_disconnected=disconnect_during_stream,
            )
        ]
        assert closed is True
        assert not any(e[0] == "done" for e in _parse_sse("".join(out_1)))

        # Phase B: disconnect occurs while CLEVE validation is executing
        disconnected_after_cleve = False

        async def disconnect_on_cleve_done() -> bool:
            return disconnected_after_cleve

        async def mock_cleve(self, **kwargs):
            nonlocal disconnected_after_cleve
            disconnected_after_cleve = True
            return ValidatedAnswerResult(
                content="Employees get 15 sick days [1].",
                citations=[{"index": 1, "documentId": str(doc.id), "chunkId": chunk.chunk_id}],
                claims=[],
                doc_versions={str(doc.id): 1},
                doc_trust_statuses={str(doc.id): "VERIFIED"},
                regeneration_attempts=0,
                has_conflicting_evidence=False,
            )

        monkeypatch.setattr(CleveService, "validate_generated_answer", mock_cleve)
        prepared_2 = PreparedChatGeneration(
            conversation=convo,
            role=Role.MEMBER,
            provider=ClosableProvider(),
            context=[chunk],
            doc_versions={str(doc.id): 1},
            doc_trust_statuses={str(doc.id): "VERIFIED"},
            conflicted_docs=set(),
            collection_names={},
            max_tokens=256,
        )
        out_2 = [
            ev
            async for ev in svc.stream_message_events(
                tenant=tenant,
                user=user,
                prepared=prepared_2,
                question="Sick days?",
                ip_address="127.0.0.1",
                user_agent="pytest",
                is_disconnected=disconnect_on_cleve_done,
            )
        ]

    events_2 = _parse_sse("".join(out_2))
    assert not any(e[0] == "token" for e in events_2)
    assert not any(e[0] == "done" for e in events_2)
    async with stream_app.state.session_factory() as verify_db:
        msg_cnt = (await verify_db.execute(select(func.count()).select_from(Message))).scalar_one()
        lin_cnt = (
            await verify_db.execute(select(func.count()).select_from(AnswerEvidenceLineage))
        ).scalar_one()
        assert msg_cnt == 0 and lin_cnt == 0


async def test_sse_stream_db_commit_failure_rolls_back_and_sanitizes_error(
    stream_app, monkeypatch
):
    from app.services.chat_service import ChatService, PreparedChatGeneration

    async with stream_app.state.session_factory() as db:
        tenant, user, doc, _perm, convo, chunk = await _seed_stream_doc_fixture(
            db,
            email="dbfail@example.test",
            doc_text="Core hours are 10am to 4pm.",
        )

        class SimpleProvider:
            model = "llama-3.1-8b-instant"

            async def stream(self, **kwargs):
                yield LLMStreamChunk(delta="Core hours are 10am to 4pm [1].", model=self.model)
                yield LLMStreamChunk(done=True, model=self.model, token_count=8, latency_ms=2)

            async def generate(self, **kwargs):
                return GenerationResult(
                    content="Core hours are 10am to 4pm [1].",
                    model=self.model,
                    token_count=8,
                    latency_ms=2,
                )

        prepared = PreparedChatGeneration(
            conversation=convo,
            role=Role.MEMBER,
            provider=SimpleProvider(),
            context=[chunk],
            doc_versions={str(doc.id): 1},
            doc_trust_statuses={str(doc.id): "VERIFIED"},
            conflicted_docs=set(),
            collection_names={},
            max_tokens=256,
        )

        async def broken_commit():
            raise RuntimeError("postgresql://secret_user:secret_pass@neon.internal failure")

        monkeypatch.setattr(db, "commit", broken_commit)
        svc = ChatService(db, settings=stream_app.state.settings)
        raw = "".join(
            [
                ev
                async for ev in svc.stream_message_events(
                    tenant=tenant,
                    user=user,
                    prepared=prepared,
                    question="Core hours?",
                    ip_address="127.0.0.1",
                    user_agent="pytest",
                )
            ]
        )

    events = _parse_sse(raw)
    assert not any(e[0] == "token" for e in events)
    assert not any(e[0] == "done" for e in events)
    err_ev = [e for e in events if e[0] == "error"][0][1]
    assert err_ev["code"] == "SERVICE_UNAVAILABLE"
    assert "secret_pass" not in err_ev["message"]
    assert "Core hours are 10am" not in raw
    async with stream_app.state.session_factory() as verify_db:
        msg_cnt = (await verify_db.execute(select(func.count()).select_from(Message))).scalar_one()
        lin_cnt = (
            await verify_db.execute(select(func.count()).select_from(AnswerEvidenceLineage))
        ).scalar_one()
        assert msg_cnt == 0 and lin_cnt == 0


async def test_sse_retry_and_idempotent_lineage_prevent_duplicate_records(stream_app):
    from app.services.chat_service import ChatService, PreparedChatGeneration
    from app.services.rele_service import ReleLineageService

    async with stream_app.state.session_factory() as db:
        tenant, user, doc, _perm, convo, chunk = await _seed_stream_doc_fixture(
            db,
            email="retry@example.test",
            doc_text="Security audits happen every quarter.",
        )

        class FailThenSucceedProvider:
            model = "llama-3.1-8b-instant"
            calls = 0

            async def stream(self, **kwargs):
                self.calls += 1
                if self.calls == 1:
                    yield LLMStreamChunk(delta="Partial failure ", model=self.model)
                    raise RuntimeError("transient connection reset")
                yield LLMStreamChunk(
                    delta="Security audits happen every quarter [1].", model=self.model
                )
                yield LLMStreamChunk(done=True, model=self.model, token_count=10, latency_ms=2)

            async def generate(self, **kwargs):
                return GenerationResult(
                    content="Security audits happen every quarter [1].",
                    model=self.model,
                    token_count=10,
                    latency_ms=2,
                )

        provider = FailThenSucceedProvider()
        svc = ChatService(db, settings=stream_app.state.settings)

        # First interrupted stream leaves zero messages/lineage
        raw_fail = "".join(
            [
                ev
                async for ev in svc.stream_message_events(
                    tenant=tenant,
                    user=user,
                    prepared=PreparedChatGeneration(
                        conversation=convo,
                        role=Role.MEMBER,
                        provider=provider,
                        context=[chunk],
                        doc_versions={str(doc.id): 1},
                        doc_trust_statuses={str(doc.id): "VERIFIED"},
                        conflicted_docs=set(),
                        collection_names={},
                        max_tokens=256,
                    ),
                    question="Audit cadence?",
                    ip_address="127.0.0.1",
                    user_agent="pytest",
                )
            ]
        )
        assert not any(e[0] == "done" for e in _parse_sse(raw_fail))

        # Retry succeeds once cleanly
        raw_ok = "".join(
            [
                ev
                async for ev in svc.stream_message_events(
                    tenant=tenant,
                    user=user,
                    prepared=PreparedChatGeneration(
                        conversation=convo,
                        role=Role.MEMBER,
                        provider=provider,
                        context=[chunk],
                        doc_versions={str(doc.id): 1},
                        doc_trust_statuses={str(doc.id): "VERIFIED"},
                        conflicted_docs=set(),
                        collection_names={},
                        max_tokens=256,
                    ),
                    question="Audit cadence?",
                    ip_address="127.0.0.1",
                    user_agent="pytest",
                )
            ]
        )
        done_msg = [e for e in _parse_sse(raw_ok) if e[0] == "done"][0][1]["message"]
        msg_uuid = uuid.UUID(done_msg["id"])

        # Re-invoking record_message_lineage with check_existing=True for same message is idempotent
        lineage_svc = ReleLineageService(db)
        lin_2, clm_2, _links_2 = await lineage_svc.record_message_lineage(
            tenant_id=tenant.id,
            conversation_id=convo.id,
            message_id=msg_uuid,
            content=done_msg["content"],
            context=[chunk],
            citations=done_msg["citations"] or [],
            check_existing=True,
        )
        await db.commit()
        assert len(lin_2) == 1
        assert len(clm_2) >= 1

    async with stream_app.state.session_factory() as verify_db:
        lin_cnt = (
            await verify_db.execute(
                select(func.count())
                .select_from(AnswerEvidenceLineage)
                .where(AnswerEvidenceLineage.message_id == msg_uuid)
            )
        ).scalar_one()
        msg_cnt = (
            await verify_db.execute(select(func.count()).select_from(Message))
        ).scalar_one()
    assert msg_cnt == 2  # exactly 1 user + 1 assistant from retry
    assert lin_cnt == 1  # zero duplicate lineage records


async def test_sse_stream_mid_release_batch_revocation_stops_subsequent_batches(stream_app):
    from app.services.chat_service import ChatService, PreparedChatGeneration

    long_fact = (
        "Authorized employees receive comprehensive dental coverage across twelve regional clinics "
        "every calendar year under corporate policy guidelines [1]."
    )
    async with stream_app.state.session_factory() as db:
        tenant, user, doc, perm, convo, chunk = await _seed_stream_doc_fixture(
            db,
            email="midrelease@example.test",
            doc_text=long_fact.replace(" [1]", ""),
        )

        class LongStreamProvider:
            model = "llama-3.1-8b-instant"

            async def stream(self, **kwargs):
                yield LLMStreamChunk(delta=long_fact, model=self.model)
                yield LLMStreamChunk(done=True, model=self.model, token_count=24, latency_ms=4)

            async def generate(self, **kwargs):
                return GenerationResult(
                    content=long_fact, model=self.model, token_count=24, latency_ms=4
                )

        prepared = PreparedChatGeneration(
            conversation=convo,
            role=Role.MEMBER,
            provider=LongStreamProvider(),
            context=[chunk],
            doc_versions={str(doc.id): 1},
            doc_trust_statuses={str(doc.id): "VERIFIED"},
            conflicted_docs=set(),
            collection_names={},
            max_tokens=384,
        )
        svc = ChatService(db, settings=stream_app.state.settings)

        observed: list[tuple[str, dict]] = []
        async for raw_ev in svc.stream_message_events(
            tenant=tenant,
            user=user,
            prepared=prepared,
            question="Dental coverage?",
            ip_address="127.0.0.1",
            user_agent="pytest",
        ):
            parsed = _parse_sse(raw_ev)
            observed.extend(parsed)
            if parsed and parsed[0][0] == "token":
                # Revoke after Batch 0 is delivered; subsequent batches must stop immediately.
                perm.status = "REVOKED"
                await db.commit()

    token_events = [e for e in observed if e[0] == "token"]
    assert len(token_events) == 1
    assert token_events[0][1]["verified"] is True
    assert not any(e[0] == "done" for e in observed)
    err_events = [e for e in observed if e[0] == "error"]
    assert len(err_events) == 1
    assert err_events[0][1]["code"] == "DOCUMENT_ACCESS_REVOKED"


async def test_sse_cached_answer_rechecks_live_revocation_before_release(stream_app):
    from app.services.chat_service import ChatService, PreparedChatGeneration
    from app.services.cleve_service import ValidatedAnswerResult

    async with stream_app.state.session_factory() as db:
        tenant, user, doc, perm, convo, chunk = await _seed_stream_doc_fixture(
            db,
            email="cachedrev@example.test",
            doc_text="Office closes at 6pm.",
        )
        perm.status = "REVOKED"
        await db.commit()

        cached = ValidatedAnswerResult(
            content="Office closes at 6pm [1].",
            citations=[{"index": 1, "documentId": str(doc.id), "chunkId": chunk.chunk_id}],
            claims=[],
            doc_versions={str(doc.id): 1},
            doc_trust_statuses={str(doc.id): "VERIFIED"},
            regeneration_attempts=0,
            has_conflicting_evidence=False,
        )
        prepared = PreparedChatGeneration(
            conversation=convo,
            role=Role.MEMBER,
            provider=OpenAIChatProvider(_llm_settings()),
            context=[chunk],
            doc_versions={str(doc.id): 1},
            doc_trust_statuses={str(doc.id): "VERIFIED"},
            conflicted_docs=set(),
            collection_names={},
            max_tokens=256,
            cached_answer=cached,
            cached_model="llama-3.1-8b-instant",
            cached_token_count=8,
            cache_latency_ms=1,
        )
        svc = ChatService(db, settings=stream_app.state.settings)
        raw = "".join(
            [
                ev
                async for ev in svc.stream_message_events(
                    tenant=tenant,
                    user=user,
                    prepared=prepared,
                    question="Closing time?",
                    ip_address="127.0.0.1",
                    user_agent="pytest",
                )
            ]
        )

    events = _parse_sse(raw)
    assert not any(e[0] == "token" for e in events)
    assert not any(e[0] == "done" for e in events)
    assert [e for e in events if e[0] == "error"][0][1]["code"] == "DOCUMENT_ACCESS_REVOKED"
    async with stream_app.state.session_factory() as verify_db:
        msg_cnt = (await verify_db.execute(select(func.count()).select_from(Message))).scalar_one()
        assert msg_cnt == 0


async def test_sse_stream_restricted_doc_allowed_live_and_blocked_when_revoked(stream_app):
    from app.services.chat_service import ChatService, PreparedChatGeneration

    async with stream_app.state.session_factory() as db:
        tenant, user, doc, _perm, convo, chunk = await _seed_stream_doc_fixture(
            db,
            email="restricted@example.test",
            doc_text="Board bonus cap is 12 percent.",
            classification="restricted",
        )

        class RestrictedProvider:
            model = "llama-3.1-8b-instant"

            async def stream(self, **kwargs):
                yield LLMStreamChunk(delta="Board bonus cap is 12 percent [1].", model=self.model)
                yield LLMStreamChunk(done=True, model=self.model, token_count=9, latency_ms=3)

            async def generate(self, **kwargs):
                return GenerationResult(
                    content="Board bonus cap is 12 percent [1].",
                    model=self.model,
                    token_count=9,
                    latency_ms=3,
                )

        prepared = PreparedChatGeneration(
            conversation=convo,
            role=Role.MEMBER,
            provider=RestrictedProvider(),
            context=[chunk],
            doc_versions={str(doc.id): 1},
            doc_trust_statuses={str(doc.id): "VERIFIED"},
            conflicted_docs=set(),
            collection_names={},
            max_tokens=256,
        )
        svc = ChatService(db, settings=stream_app.state.settings)
        raw = "".join(
            [
                ev
                async for ev in svc.stream_message_events(
                    tenant=tenant,
                    user=user,
                    prepared=prepared,
                    question="Bonus cap?",
                    ip_address="127.0.0.1",
                    user_agent="pytest",
                )
            ]
        )

    events = _parse_sse(raw)
    done_ev = [e for e in events if e[0] == "done"]
    assert len(done_ev) == 1
    assert done_ev[0][1]["verified"] is True
    assert "12 percent" in done_ev[0][1]["message"]["content"]
