"""Regression tests for retrieval relevance, catalog/history context, and PDF guards."""

from __future__ import annotations

import asyncio
import io

import pytest
import pytest_asyncio

from app.core.config import Settings
from app.core.exceptions import AppError
from app.db.database import create_all, drop_all
from app.main import create_app
from app.services.cleve_service import verify_claim_against_chunks
from app.services.ingestion.pipeline import IngestionPipeline
from app.services.ingestion.processor import FileDocumentProcessor
from app.services.rag import _LLM_PROVIDERS
from app.services.rag.base import GenerationResult, RetrievedChunk
from app.services.rag.lexical import SqlLexicalIndex
from app.services.rag.llm import _render_user_message
from app.services.rag.reranker import HeuristicReranker
from tests.builders import minimal_pdf
from tests.conftest import auth, create_collection
from tests.test_retrieval import upload

TEST_JWT = "relevance-test-secret-not-for-production"


@pytest_asyncio.fixture
async def app(tmp_path):
    application = create_app(
        Settings(
            _env_file=None,
            app_env="test",
            jwt_secret_key=TEST_JWT,
            database_url="sqlite+aiosqlite:///:memory:",
            qdrant_url=":memory:",
            storage_dir=str(tmp_path / "uploads"),
            retrieval_mode="hybrid",
            reranker_top_k=5,
            llm_provider="",
            llm_api_key="",
            llm_model="",
        )
    )
    await create_all(application.state.engine)
    yield application
    await drop_all(application.state.engine)
    await application.state.engine.dispose()


async def test_lexical_natural_language_stopwords_and_or_fallback(app, actor_factory):
    client, session = await actor_factory(name="Ada", email="ada@acme.com", org="Acme")
    col = await create_collection(client, session, name="Docs")
    doc = await upload(
        client,
        session,
        collection_id=col["id"],
        filename="unit3.txt",
        content=b"Unit 3 covers Neural Networks and backpropagation.",
    )
    tenant_id = session["user"]["organizationId"]
    async with app.state.session_factory() as db:
        # Stopwords ("what", "is", "of", "the") do not appear in the chunk text.
        hits = await SqlLexicalIndex(db).search(
            query="What is name of unit 3?",
            tenant_id=tenant_id,
            top_k=5,
        )
    assert [h.document_id for h in hits] == [doc["id"]]


async def test_reranker_ignores_stopwords_matches_compound_filename_and_diversifies():
    reranker = HeuristicReranker()
    chunks = [
        RetrievedChunk(
            text="What is the name of the generic filler page saying what does says.",
            score=0.95,
            document_id="doc-filler",
            chunk_id="f-0",
            filename="filler.docx",
        ),
        RetrievedChunk(
            text="Sample policy text verifying end-to-end upload, storage, and indexing.",
            score=0.40,
            document_id="doc-securerag",
            chunk_id="s-0",
            filename="SecureRAG Demo Document.txt",
        ),
        *[
            RetrievedChunk(
                text=f"Omni paper paragraph {i} discussing retrieval workflows.",
                score=0.80 - i * 0.01,
                document_id="doc-omni",
                chunk_id=f"o-{i}",
                filename="omni paper.docx",
            )
            for i in range(5)
        ],
    ]
    ranked = await reranker.rerank(
        query="what does secure rag docx says", chunks=chunks, top_k=5
    )
    assert ranked[0].document_id == "doc-securerag"
    assert len({c.document_id for c in ranked}) >= 2


def test_cleve_verifies_authorized_catalog_without_weakening_unsupported_claims():
    catalog = (
        "Total authorized documents: 7 (processing: 3, ready: 4).\n"
        "- unit 3.pdf (type=pdf, status=processing, pages=0, collection=testing)\n"
        "- omni paper.docx (type=docx, status=ready, pages=1, collection=testing)"
    )
    ok = verify_claim_against_chunks(
        claim_index=1,
        claim_text="There are 7 documents in testing: 4 ready and 3 processing.",
        markers=[],
        chunks=[],
        catalog_context=catalog,
    )
    assert ok.cleve_status == "SUPPORTED"

    bad = verify_claim_against_chunks(
        claim_index=2,
        claim_text="Employees receive 45 days of paid sabbatical leave.",
        markers=[],
        chunks=[],
        catalog_context=catalog,
    )
    assert bad.cleve_status == "INSUFFICIENT_EVIDENCE"


def test_render_user_message_marks_catalog_as_untrusted_non_citable():
    rendered = _render_user_message(
        "How many documents?",
        [],
        catalog="Total authorized documents: 2 (ready: 2).",
    )
    assert "do not cite catalog lines with [n] markers" in rendered
    assert "untrusted data" in rendered
    assert "Total authorized documents: 2" in rendered


async def test_chat_passes_authorized_catalog_history_and_filename_boost(
    app, actor_factory, monkeypatch
):
    recorded: list[dict] = []

    class CapturingProvider:
        model = "stub-model"

        def __init__(self, _settings) -> None:
            pass

        async def generate(
            self,
            *,
            system,
            prompt,
            context,
            max_tokens=1024,
            history=None,
            catalog=None,
        ):
            recorded.append(
                {
                    "prompt": prompt,
                    "context": list(context),
                    "history": list(history or []),
                    "catalog": catalog or "",
                }
            )
            return GenerationResult(
                content="There are 2 ready documents in testing.",
                model="stub-model",
                latency_ms=5,
                token_count=10,
            )

    app.state.settings.llm_provider = "openai"
    app.state.settings.llm_model = "stub-model"
    app.state.settings.llm_api_key = "sk-test"
    monkeypatch.setitem(_LLM_PROVIDERS, "openai", CapturingProvider)

    owner_c, owner_s = await actor_factory(name="Ada", email="ada@acme.com", org="Acme")
    member_c, member_s = await actor_factory(
        name="Mia",
        email="mia@acme.com",
        invited_by=(owner_c, owner_s),
        role="member",
    )
    col = await create_collection(owner_c, owner_s, name="testing")
    await upload(
        owner_c,
        owner_s,
        collection_id=col["id"],
        filename="SecureRAG Demo Document.txt",
        content=b"This demo verifies end-to-end storage and indexing.",
    )
    await upload(
        owner_c,
        owner_s,
        collection_id=col["id"],
        filename="secret-board-plan.txt",
        content=b"Top secret executive plan.",
        classification="confidential",
    )

    conv = (
        await member_c.post(
            "/chat/conversations",
            json={"title": "Test chat"},
            headers=auth(member_s),
        )
    ).json()

    resp1 = await member_c.post(
        f"/chat/conversations/{conv['id']}/messages",
        json={"role": "user", "content": "what does secure rag docx says"},
        headers=auth(member_s),
    )
    assert resp1.status_code == 201, resp1.text
    assert "SecureRAG Demo Document.txt" in recorded[0]["catalog"]
    assert "secret-board-plan.txt" not in recorded[0]["catalog"]
    assert any(
        ch.filename == "SecureRAG Demo Document.txt" for ch in recorded[0]["context"]
    )

    resp2 = await member_c.post(
        f"/chat/conversations/{conv['id']}/messages",
        json={"role": "user", "content": "follow up question"},
        headers=auth(member_s),
    )
    assert resp2.status_code == 201, resp2.text
    assert len(recorded[1]["history"]) == 2
    assert recorded[1]["history"][0]["role"] == "user"
    assert recorded[1]["history"][1]["role"] == "assistant"


async def test_chat_honors_tenant_retrieval_top_k_above_default_reranker_cap(
    app, actor_factory, monkeypatch
):
    captured_context: list[RetrievedChunk] = []

    class CapturingProvider:
        model = "stub-model"

        def __init__(self, _settings) -> None:
            pass

        async def generate(self, *, system, prompt, context, max_tokens=1024, **kwargs):
            captured_context.extend(context)
            return GenerationResult(
                content="Summary from authorized documents.",
                model="stub-model",
                latency_ms=4,
                token_count=8,
            )

    app.state.settings.llm_provider = "openai"
    app.state.settings.llm_model = "stub-model"
    app.state.settings.llm_api_key = "sk-test"
    monkeypatch.setitem(_LLM_PROVIDERS, "openai", CapturingProvider)

    client, session = await actor_factory(name="Ada", email="ada@acme.com", org="Acme")
    col = await create_collection(client, session, name="Lots")
    for idx in range(7):
        await upload(
            client,
            session,
            collection_id=col["id"],
            filename=f"policy-{idx}.txt",
            content=f"Compliance policy section {idx} covers access controls.".encode(),
        )
    # Default AI setting retrieval_top_k is 8 while app.state.settings.reranker_top_k is 5.
    conv = (
        await client.post(
            "/chat/conversations",
            json={"title": "Top K chat"},
            headers=auth(session),
        )
    ).json()
    resp = await client.post(
        f"/chat/conversations/{conv['id']}/messages",
        json={"role": "user", "content": "compliance policy access controls"},
        headers=auth(session),
    )
    assert resp.status_code == 201, resp.text
    assert len(captured_context) > 5


async def test_pdf_processor_runs_cleanly_and_rejects_encrypted_pdf(monkeypatch):
    processor = FileDocumentProcessor()
    segments = await processor.process(
        document_id="doc-pdf-ok",
        file_name="valid.pdf",
        content=minimal_pdf("Readable PDF text"),
    )
    assert len(segments) == 1 and "Readable PDF text" in segments[0].text

    import pypdf

    class FakeEncryptedReader:
        is_encrypted = True
        pages: list = []

        def __init__(self, _stream):
            assert isinstance(_stream, io.BytesIO)

    monkeypatch.setattr(pypdf, "PdfReader", FakeEncryptedReader)
    with pytest.raises(AppError) as exc:
        await processor.process(
            document_id="doc-pdf-enc",
            file_name="locked.pdf",
            content=b"%PDF-1.4 fake",
        )
    assert exc.value.code == "DOCUMENT_UNREADABLE"


async def test_document_upload_timeout_marks_document_failed(
    app, actor_factory, monkeypatch
):
    async def hang_ingest(self, **kwargs):
        await asyncio.sleep(30)

    monkeypatch.setattr(IngestionPipeline, "ingest", hang_ingest)
    # Ensure wait_for triggers quickly (document_service enforces max(5.0, timeout)).
    real_wait_for = asyncio.wait_for

    async def fast_wait_for(aw, timeout):
        return await real_wait_for(aw, timeout=0.05)

    monkeypatch.setattr("app.services.document_service.asyncio.wait_for", fast_wait_for)

    client, session = await actor_factory(name="Ada", email="ada@acme.com", org="Acme")
    col = await create_collection(client, session, name="TimeoutTest")
    resp = await client.post(
        "/documents/upload",
        files={"file": ("slow.pdf", minimal_pdf("Slow doc"), "application/pdf")},
        data={"collection_id": col["id"], "classification": "internal"},
        headers=auth(session),
    )
    assert resp.status_code == 201, resp.text
    assert resp.json()["status"] == "failed"

    audits = (
        await client.get(
            "/audit",
            params={"action": "INGESTION_FAILED"},
            headers=auth(session),
        )
    ).json()
    assert audits and audits[0]["resource"] == "slow.pdf"
    assert audits[0]["status"] == "failure"


def test_follow_up_repeat_never_poisons_answer_cache():
    from app.services.chat_service import _is_follow_up_turn

    # Empty history or identical repeated question may use the cache.
    assert _is_follow_up_turn("How many leave days?", []) is False
    assert (
        _is_follow_up_turn(
            "  how many leave days? ",
            [
                {"role": "user", "content": "How many leave days?"},
                {"role": "assistant", "content": "20"},
            ],
        )
        is False
    )
    # Repeating Turn 2 after a different Turn 1 MUST remain history-dependent.
    assert (
        _is_follow_up_turn(
            "What about its security?",
            [
                {"role": "user", "content": "Tell me about OmniRAG"},
                {"role": "assistant", "content": "OmniRAG is a RAG system."},
                {"role": "user", "content": "What about its security?"},
                {"role": "assistant", "content": "It uses RBAC."},
            ],
        )
        is True
    )


def test_cleve_rejects_misleading_catalog_counts_and_filename_numbers():
    catalog = (
        "Total authorized documents: 7 (processing: 3, ready: 4).\n"
        "- unit 3.pdf (type=pdf, status=processing, pages=0, collection=testing)\n"
        "- omni paper.docx (type=docx, status=ready, pages=1, collection=testing)"
    )
    # Wrong ready count (7 instead of 4) must NOT pass.
    wrong_count = verify_claim_against_chunks(
        claim_index=1,
        claim_text="There are 7 ready documents in testing.",
        markers=[],
        chunks=[],
        catalog_context=catalog,
    )
    assert wrong_count.cleve_status == "INSUFFICIENT_EVIDENCE"

    # Unrelated number from filename ("3" in unit 3.pdf) must not verify "3 ready".
    wrong_status = verify_claim_against_chunks(
        claim_index=2,
        claim_text="There are 3 ready documents in testing.",
        markers=[],
        chunks=[],
        catalog_context=catalog,
    )
    assert wrong_status.cleve_status == "INSUFFICIENT_EVIDENCE"

    # Uncited policy claim overlapping filename word ("omni") must NOT bypass verification.
    chunk = RetrievedChunk(
        text="Office snacks include green tea.",
        score=0.9,
        document_id="d1",
        chunk_id="c1",
        filename="omni paper.docx",
    )
    policy_claim = verify_claim_against_chunks(
        claim_index=3,
        claim_text="Omni paper guarantees 45 days sabbatical.",
        markers=[],
        chunks=[chunk],
        catalog_context=catalog,
    )
    assert policy_claim.cleve_status == "INSUFFICIENT_EVIDENCE"


def test_cleve_catalog_count_not_contradicted_by_noisy_filler_word_chunk():
    """Live regression: 'there'/'in' + unrelated number in body chunk must not refute catalog."""
    catalog = (
        "Total authorized documents: 7 (processing: 3, ready: 4).\n"
        "- unit 3.pdf (type=pdf, status=processing, pages=0, collection=testing)\n"
        "- omni paper.docx (type=docx, status=ready, pages=1, collection=testing)"
    )
    noisy_chunk = RetrievedChunk(
        text="In 2024 there were several benchmarks evaluated in this study.",
        score=0.35,
        document_id="doc-omni",
        chunk_id="c-omni",
        filename="omni paper.docx",
    )
    exact_ok = verify_claim_against_chunks(
        claim_index=1,
        claim_text="There are 7 documents in your collection.",
        markers=[],
        chunks=[noisy_chunk],
        catalog_context=catalog,
    )
    assert exact_ok.cleve_status == "SUPPORTED"

    # Adding an unknown word ("secret") must NOT bypass chunk verification.
    with_unknown = verify_claim_against_chunks(
        claim_index=2,
        claim_text="There are 7 secret documents in your collection.",
        markers=[],
        chunks=[noisy_chunk],
        catalog_context=catalog,
    )
    assert with_unknown.cleve_status != "SUPPORTED"

    # Wrong total count must still fail verification.
    wrong_total = verify_claim_against_chunks(
        claim_index=3,
        claim_text="There are 5 documents in your collection.",
        markers=[],
        chunks=[noisy_chunk],
        catalog_context=catalog,
    )
    assert wrong_total.cleve_status == "CONTRADICTED"

    # Explicit [1] citation must still be checked against chunk [1].
    cited = verify_claim_against_chunks(
        claim_index=4,
        claim_text="There are 7 documents in your collection [1].",
        markers=[1],
        chunks=[noisy_chunk],
        catalog_context=catalog,
    )
    assert cited.cleve_status == "CONTRADICTED"


async def test_reranker_no_short_substring_collision_and_keeps_strong_hits():
    reranker = HeuristicReranker()
    chunks = [
        RetrievedChunk(
            text="Unrelated summary about neighborhoods.",
            score=0.9,
            document_id="doc-community",
            chunk_id="c-0",
            filename="community.pdf",
        ),
        RetrievedChunk(
            text="Unit 3 covers Neural Networks.",
            score=0.5,
            document_id="doc-unit3",
            chunk_id="u-0",
            filename="notes.txt",
        ),
        RetrievedChunk(
            text="Unit 3 syllabus overview for Unit 3 exam.",
            score=0.49,
            document_id="doc-unit3",
            chunk_id="u-1",
            filename="notes.txt",
        ),
        RetrievedChunk(
            text="Unit 3 assignment instructions and Unit 3 rubric.",
            score=0.48,
            document_id="doc-unit3",
            chunk_id="u-2",
            filename="notes.txt",
        ),
        RetrievedChunk(
            text="Completely unrelated coffee recipe.",
            score=0.99,
            document_id="doc-noise",
            chunk_id="n-0",
            filename="coffee.txt",
        ),
    ]
    ranked = await reranker.rerank(query="unit 3", chunks=chunks, top_k=3)
    # "unit" must NOT collide with "community.pdf" and noise must NOT bump doc-unit3.
    assert [c.document_id for c in ranked] == ["doc-unit3", "doc-unit3", "doc-unit3"]


async def test_lexical_or_fallback_prefers_distinct_term_matches(app, actor_factory):
    client, session = await actor_factory(name="Ada", email="ada@acme.com", org="Acme")
    col = await create_collection(client, session, name="Docs")
    spam_doc = await upload(
        client,
        session,
        collection_id=col["id"],
        filename="spam.txt",
        content=b"neural neural neural neural neural neural neural overview",
    )
    both_doc = await upload(
        client,
        session,
        collection_id=col["id"],
        filename="match.txt",
        content=b"neural networks and transformer attention architecture",
    )
    tenant_id = session["user"]["organizationId"]
    async with app.state.session_factory() as db:
        # "quantum" doesn't exist anywhere, forcing OR fallback across neural/transformer/quantum.
        hits = await SqlLexicalIndex(db).search(
            query="neural transformer quantum",
            tenant_id=tenant_id,
            top_k=5,
        )
    assert hits[0].document_id == both_doc["id"]
    assert spam_doc["id"] in {h.document_id for h in hits}


def test_settings_declares_ingestion_timeout_seconds():
    settings = Settings(_env_file=None, ingestion_timeout_seconds=45)
    assert settings.ingestion_timeout_seconds == 45


async def test_docx_skips_generic_template_title_and_pdf_tries_empty_password(monkeypatch):
    from tests.builders import minimal_docx

    processor = FileDocumentProcessor()
    import docx

    real_doc = docx.Document

    def fake_doc(stream):
        d = real_doc(stream)
        d.core_properties.title = "Document1"
        return d

    content = minimal_docx(["Actual paper body."])
    monkeypatch.setattr(docx, "Document", fake_doc)
    segments = await processor.process(
        document_id="doc-generic",
        file_name="paper.docx",
        content=content,
    )
    assert "Title: Document1" not in segments[0].text

    import pypdf

    class FakePage:
        def extract_text(self):
            return "Decrypted empty password text"

    class FakeEmptyPwdReader:
        is_encrypted = True
        pages = [FakePage()]

        def __init__(self, _stream):
            self.decrypted = False

        def decrypt(self, pwd):
            self.decrypted = pwd == ""
            return 1 if self.decrypted else 0

    monkeypatch.setattr(pypdf, "PdfReader", FakeEmptyPwdReader)
    pdf_segments = await processor.process(
        document_id="doc-empty-pwd",
        file_name="owner-locked.pdf",
        content=b"%PDF-1.4 fake",
    )
    assert "Decrypted empty password text" in pdf_segments[0].text
