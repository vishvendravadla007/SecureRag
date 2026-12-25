"""Vector store: indexing, retrieval, deletion and MANDATORY tenant isolation.

Two tenants share one Qdrant collection; isolation comes from the server-side
tenant filter — never from collection naming, and never from client input.
"""

from __future__ import annotations

import uuid

import pytest
from httpx import Headers
from qdrant_client import models
from qdrant_client.http.exceptions import UnexpectedResponse

from app.services.ingestion.embeddings import HashingEmbeddingProvider
from app.services.ingestion.vector_store import (
    PAYLOAD_INDEX_FIELDS,
    QdrantVectorStore,
    VectorDimensionMismatchError,
    VectorDistanceMismatchError,
    build_tenant_filter,
    create_qdrant_client,
)

DIMENSION = 32


@pytest.fixture
def store() -> QdrantVectorStore:
    return QdrantVectorStore(url=":memory:", collection="test_chunks")


@pytest.fixture
def embedder() -> HashingEmbeddingProvider:
    return HashingEmbeddingProvider(dimension=DIMENSION)


def payload(
    *,
    tenant_id: str,
    document_id: str,
    chunk_id: str | None = None,
    text: str,
    collection_id: str | None = None,
    page: int = 1,
) -> dict:
    return {
        "chunk_id": chunk_id or str(uuid.uuid4()),
        "tenant_id": tenant_id,
        "document_id": document_id,
        "collection_id": collection_id,
        "page": page,
        "filename": "file.txt",
        "text": text,
    }


async def index(store: QdrantVectorStore, embedder, tenant_id: str, document_id: str, texts):
    vectors = await embedder.embed_documents(texts)
    payloads = [
        payload(tenant_id=tenant_id, document_id=document_id, text=text) for text in texts
    ]
    await store.upsert_chunks(vectors=vectors, payloads=payloads, vector_size=DIMENSION)
    return payloads


async def test_upsert_then_search_returns_own_chunks(store, embedder):
    await index(store, embedder, "tenant-a", "doc-a", ["acme secret roadmap"])
    query = await embedder.embed_query("acme secret roadmap")
    results = await store.search(vector=query, tenant_id="tenant-a", top_k=5)
    assert results
    assert results[0].document_id == "doc-a"
    assert "acme secret roadmap" in results[0].text
    assert results[0].page_number == 1


async def test_indexing_requests_tenant_scope_payload_indexes(store, embedder, monkeypatch):
    created: list[str] = []
    original = store._client.create_payload_index

    def record(**kwargs):
        created.append(kwargs["field_name"])
        return original(**kwargs)

    monkeypatch.setattr(store._client, "create_payload_index", record)
    await index(store, embedder, "tenant-a", "doc-a", ["indexed text"])
    assert set(created) == set(PAYLOAD_INDEX_FIELDS)

    # the per-process guard means a second upsert does not repeat the work
    created.clear()
    await index(store, embedder, "tenant-a", "doc-b", ["more text"])
    assert created == []


def test_payload_indexes_skip_fields_already_indexed(store):
    """An existing collection only receives the indexes it is missing."""

    class _Info:
        payload_schema = {"tenant_id": object(), "collection_id": object()}

    class _Client:
        def __init__(self):
            self.created: list[str] = []

        def get_collection(self, name):
            return _Info()

        def create_payload_index(self, **kwargs):
            self.created.append(kwargs["field_name"])

    client = _Client()
    store._client = client
    store._ensure_payload_indexes()
    assert client.created == ["document_id", "revoked_user_ids"]


async def test_search_with_exclude_user_id_ensures_revocation_index_once(embedder):
    """Pre-existing collections missing revoked_user_ids get indexed before querying."""
    store = QdrantVectorStore(url=":memory:", collection="legacy_chunks")
    store._client.create_collection(
        collection_name="legacy_chunks",
        vectors_config=models.VectorParams(size=DIMENSION, distance=models.Distance.COSINE),
    )
    vec = (await embedder.embed_documents(["legacy document text"]))[0]
    store._client.upsert(
        collection_name="legacy_chunks",
        points=[
            models.PointStruct(
                id=str(uuid.uuid4()),
                vector=vec,
                payload=payload(
                    tenant_id="tenant-a",
                    document_id="doc-legacy",
                    text="legacy document text",
                ),
            )
        ],
        wait=True,
    )

    state = {"indexed": False, "create_calls": 0, "query_calls": 0}
    orig_get = store._client.get_collection
    orig_create = store._client.create_payload_index
    orig_query = store._client.query_points

    def fake_get(collection_name):
        info = orig_get(collection_name)
        if not state["indexed"] and isinstance(info.payload_schema, dict):
            info.payload_schema.pop("revoked_user_ids", None)
        return info

    def fake_create(**kwargs):
        state["create_calls"] += 1
        if kwargs["field_name"] == "revoked_user_ids":
            state["indexed"] = True
        return orig_create(**kwargs)

    def fake_query(**kwargs):
        state["query_calls"] += 1
        if not state["indexed"]:
            raise UnexpectedResponse(
                status_code=400,
                reason_phrase="Bad Request",
                content=(
                    b'Index required but not found for "revoked_user_ids" '
                    b"of one of the following types: [keyword]."
                ),
                headers=Headers(),
            )
        return orig_query(**kwargs)

    store._client.get_collection = fake_get
    store._client.create_payload_index = fake_create
    store._client.query_points = fake_query

    q = await embedder.embed_query("legacy document")
    res1 = await store.search(
        vector=q, tenant_id="tenant-a", exclude_user_id="user-1", top_k=5
    )
    assert [r.document_id for r in res1] == ["doc-legacy"]
    assert state["create_calls"] == 1
    assert state["query_calls"] == 1

    # Second search reuses the cached flag instead of recreating the index.
    res2 = await store.search(
        vector=q, tenant_id="tenant-a", exclude_user_id="user-1", top_k=5
    )
    assert [r.document_id for r in res2] == ["doc-legacy"]
    assert state["create_calls"] == 1
    assert state["query_calls"] == 2


async def test_search_retries_once_when_qdrant_reports_missing_revoked_index(embedder):
    """If the index disappears after caching, search recreates it and retries."""
    store = QdrantVectorStore(url=":memory:", collection="recreated_chunks")
    await index(store, embedder, "tenant-a", "doc-a", ["retried document text"])
    store._revocation_index_ensured = True

    state = {"created": 0, "queries": 0, "saw_must_not_on_retry": False}
    orig_get = store._client.get_collection
    orig_create = store._client.create_payload_index
    orig_query = store._client.query_points

    def fake_get(collection_name):
        info = orig_get(collection_name)
        if state["created"] == 0 and isinstance(info.payload_schema, dict):
            info.payload_schema.pop("revoked_user_ids", None)
        return info

    def fake_create(**kwargs):
        state["created"] += 1
        return orig_create(**kwargs)

    def fake_query(**kwargs):
        state["queries"] += 1
        if state["queries"] == 1:
            raise UnexpectedResponse(
                status_code=400,
                reason_phrase="Bad Request",
                content=(
                    b'Index required but not found for "revoked_user_ids" '
                    b"of one of the following types: [keyword]."
                ),
                headers=Headers(),
            )
        flt = kwargs.get("query_filter")
        state["saw_must_not_on_retry"] = bool(
            flt
            and flt.must_not
            and any(c.key == "revoked_user_ids" for c in flt.must_not)
        )
        return orig_query(**kwargs)

    store._client.get_collection = fake_get
    store._client.create_payload_index = fake_create
    store._client.query_points = fake_query

    q = await embedder.embed_query("retried document")
    res = await store.search(
        vector=q, tenant_id="tenant-a", exclude_user_id="user-9", top_k=5
    )
    assert [r.document_id for r in res] == ["doc-a"]
    assert state["queries"] == 2
    assert state["created"] == 1
    assert state["saw_must_not_on_retry"] is True


async def test_existing_collection_gets_indexes_without_recreation(embedder, monkeypatch):
    """Startup against a pre-existing collection is additive only."""
    store = QdrantVectorStore(url=":memory:", collection="existing_chunks")
    store._client.create_collection(
        collection_name="existing_chunks",
        vectors_config=models.VectorParams(size=DIMENSION, distance=models.Distance.COSINE),
    )
    created: list[str] = []
    original = store._client.create_payload_index

    def record(**kwargs):
        created.append(kwargs["field_name"])
        return original(**kwargs)

    monkeypatch.setattr(store._client, "create_payload_index", record)
    await index(store, embedder, "tenant-a", "doc-a", ["existing content"])

    info = store._client.get_collection("existing_chunks")
    assert info.config.params.vectors.size == DIMENSION
    assert set(created) == set(PAYLOAD_INDEX_FIELDS)
    assert store._client.count(collection_name="existing_chunks", exact=True).count == 1


async def test_search_before_anything_indexed_is_empty(store, embedder):
    query = await embedder.embed_query("anything at all")
    assert await store.search(vector=query, tenant_id="tenant-a") == []


async def test_search_can_filter_by_collection_id(store, embedder):
    vectors = await embedder.embed_documents(["alpha collection text", "beta collection text"])
    await store.upsert_chunks(
        vectors=vectors,
        payloads=[
            payload(
                tenant_id="tenant-a", document_id="doc-a", text="alpha collection text",
                collection_id="col-a",
            ),
            payload(
                tenant_id="tenant-a", document_id="doc-b", text="beta collection text",
                collection_id="col-b",
            ),
        ],
        vector_size=DIMENSION,
    )

    query = await embedder.embed_query("collection text")
    unfiltered = await store.search(vector=query, tenant_id="tenant-a", top_k=10)
    assert {result.document_id for result in unfiltered} == {"doc-a", "doc-b"}

    filtered = await store.search(
        vector=query, tenant_id="tenant-a", collection_id="col-a", top_k=10
    )
    assert {result.document_id for result in filtered} == {"doc-a"}
    assert all(result.collection_id == "col-a" for result in filtered)


async def test_delete_document_removes_only_that_documents_vectors(store, embedder):
    await index(store, embedder, "tenant-a", "doc-a", ["first document text"])
    await index(store, embedder, "tenant-a", "doc-b", ["second document text"])

    await store.delete_document(tenant_id="tenant-a", document_id="doc-a")

    query = await embedder.embed_query("document text")
    remaining = await store.search(vector=query, tenant_id="tenant-a", top_k=10)
    assert [result.document_id for result in remaining] == ["doc-b"]


async def test_delete_document_for_unknown_document_is_a_noop(store, embedder):
    await store.delete_document(tenant_id="tenant-a", document_id="missing")


async def test_mismatched_vectors_and_payloads_rejected(store):
    with pytest.raises(ValueError):
        await store.upsert_chunks(
            vectors=[[0.0] * DIMENSION], payloads=[], vector_size=DIMENSION
        )


async def test_existing_collection_dimension_mismatch_is_rejected_without_changes(
    store, embedder
):
    """A wrong EMBEDDING_DIM must fail closed, never recreate the collection."""
    await index(store, embedder, "tenant-a", "doc-a", ["original retained text"])

    with pytest.raises(VectorDimensionMismatchError) as excinfo:
        await store.upsert_chunks(
            vectors=[[0.0] * 16],
            payloads=[
                payload(
                    tenant_id="tenant-a",
                    document_id="doc-b",
                    text="must never be written",
                )
            ],
            vector_size=16,
        )
    assert excinfo.value.status_code == 503

    info = store._client.get_collection("test_chunks")
    assert info.config.params.vectors.size == DIMENSION
    assert store._client.count(collection_name="test_chunks", exact=True).count == 1

    query = await embedder.embed_query("original retained text")
    results = await store.search(vector=query, tenant_id="tenant-a", top_k=5)
    assert [result.document_id for result in results] == ["doc-a"]


# --------------------------------------------------------------------- security
async def test_tenant_isolation_search_never_crosses_tenants(store, embedder):
    """MANDATORY: Tenant A sees only A's chunks, Tenant B only B's."""
    docs_a = ["acme merger plan", "acme secret recipe"]
    docs_b = ["globex shipping logistics", "globex starship specs"]
    await index(store, embedder, "tenant-a", "doc-a1", [docs_a[0]])
    await index(store, embedder, "tenant-a", "doc-a2", [docs_a[1]])
    await index(store, embedder, "tenant-b", "doc-b1", [docs_b[0]])
    await index(store, embedder, "tenant-b", "doc-b2", [docs_b[1]])

    query_a = await embedder.embed_query("secret plan document")
    results_a = await store.search(vector=query_a, tenant_id="tenant-a", top_k=10)
    assert results_a, "tenant A must retrieve its own chunks"
    ids_a = {result.document_id for result in results_a}
    assert ids_a == {"doc-a1", "doc-a2"}
    assert ids_a.isdisjoint({"doc-b1", "doc-b2"})

    query_b = await embedder.embed_query("secret plan document")
    results_b = await store.search(vector=query_b, tenant_id="tenant-b", top_k=10)
    assert results_b, "tenant B must retrieve its own chunks"
    ids_b = {result.document_id for result in results_b}
    assert ids_b == {"doc-b1", "doc-b2"}
    assert ids_b.isdisjoint({"doc-a1", "doc-a2"})


async def test_foreign_tenant_id_cannot_bypass_the_filter(store, embedder):
    """A caller-supplied tenant_id in extra_filter must be ignored."""
    await index(store, embedder, "tenant-a", "doc-a", ["private a material"])
    await index(store, embedder, "tenant-b", "doc-b", ["private b material"])

    query = await embedder.embed_query("private material")
    # attacker authenticated as tenant-a tries to search as tenant-b
    results = await store.search(
        vector=query,
        tenant_id="tenant-a",
        top_k=10,
        extra_filter={"tenant_id": "tenant-b"},
    )
    assert results, "tenant A still gets its own results"
    assert {result.document_id for result in results} == {"doc-a"}
    assert all(result.document_id != "doc-b" for result in results)


def test_build_tenant_filter_ignores_caller_tenant():
    query_filter = build_tenant_filter("tenant-a", extra_filter={"tenant_id": "tenant-b"})
    tenant_conditions = [
        condition
        for condition in query_filter.must
        if getattr(condition, "key", None) == "tenant_id"
    ]
    assert len(tenant_conditions) == 1
    assert tenant_conditions[0].match.value == "tenant-a"


def test_build_tenant_filter_supports_extra_constraints():
    query_filter = build_tenant_filter(
        "tenant-a", collection_id="col-1", extra_filter={"classification": "confidential"}
    )
    keys = [getattr(condition, "key", None) for condition in query_filter.must]
    assert keys == ["tenant_id", "collection_id", "classification"]


def test_settings_and_vector_store_normalize_cloud_paste_artifacts():
    from app.core.config import Settings

    s = Settings(
        database_url="sqlite+aiosqlite:///:memory:",
        qdrant_url='QDRANT_URL="example.cloud.qdrant.io:6333/"',
        qdrant_api_key='  "test-key-value"  ',
        llm_api_key="LLM_API_KEY='gsk_example_123'",
        llm_base_url="https://api.groq.com/openai/v1/",
    )
    assert s.qdrant_url == "https://example.cloud.qdrant.io:6333"
    assert s.qdrant_api_key == "test-key-value"
    assert s.llm_api_key == "gsk_example_123"
    assert s.llm_base_url == "https://api.groq.com/openai/v1"

    store = QdrantVectorStore(
        url=' "example.cloud.qdrant.io:6333/" ',
        api_key=" 'k1' ",
        collection=" securerag ",
        timeout=20.0,
    )
    assert store.collection_name == "securerag"


def test_qdrant_client_initialization_uses_https_timeout_and_api_key_header():
    client = create_qdrant_client(
        url='  "cluster.example.cloud.qdrant.io:6333/"  ',
        api_key='  "qdrant-secret-token"  ',
        timeout=15.0,
    )
    try:
        assert client.init_options["url"] == "https://cluster.example.cloud.qdrant.io:6333"
        assert client.init_options["timeout"] == 15
        assert client.init_options["prefer_grpc"] is False
        assert client.init_options["check_compatibility"] is False
        assert client._client.rest_uri == "https://cluster.example.cloud.qdrant.io:6333"
        openapi_client = client._client.http
        assert openapi_client.client._client.headers.get("api-key") == "qdrant-secret-token"
    finally:
        client.close()


def test_health_check_retries_transient_error_but_not_invalid_credentials():
    attempts = {"count": 0}

    class FlakyClient:
        def get_collections(self):
            attempts["count"] += 1
            if attempts["count"] == 1:
                raise ConnectionError("transient reset")
            return {"collections": []}

    store = QdrantVectorStore(
        url=":memory:", collection="qa_retry", retry_attempts=2, retry_delay=0.0
    )
    store._client = FlakyClient()
    store.check_health()
    assert attempts["count"] == 2

    auth_attempts = {"count": 0}

    class UnauthorizedClient:
        def get_collections(self):
            auth_attempts["count"] += 1
            raise UnexpectedResponse(
                status_code=401,
                reason_phrase="Unauthorized",
                content=b"Invalid API key: qdrant-secret-token",
                headers=Headers(),
            )

    store._client = UnauthorizedClient()
    with pytest.raises(UnexpectedResponse) as excinfo:
        store.check_health()
    assert excinfo.value.status_code == 401
    assert auth_attempts["count"] == 1


async def test_existing_non_cosine_collection_is_rejected_without_modification(embedder):
    store = QdrantVectorStore(url=":memory:", collection="qa_euclid_collection")
    store._client.create_collection(
        collection_name="qa_euclid_collection",
        vectors_config=models.VectorParams(size=DIMENSION, distance=models.Distance.EUCLID),
    )

    with pytest.raises(VectorDistanceMismatchError) as excinfo:
        await index(store, embedder, "tenant-a", "doc-a", ["do not write to euclid"])
    assert excinfo.value.status_code == 503
    assert store._client.count(collection_name="qa_euclid_collection", exact=True).count == 0


async def test_isolated_384_dim_cosine_insert_retrieve_and_payload_filters():
    collection_name = f"qa_isolated_{uuid.uuid4().hex[:8]}"
    store = QdrantVectorStore(url=":memory:", collection=collection_name)
    embedder = HashingEmbeddingProvider(dimension=384)
    vectors = await embedder.embed_documents(
        ["quarterly budget report confidential", "quarterly budget report public"]
    )
    payloads = [
        {
            **payload(
                tenant_id="tenant-a",
                document_id="doc-conf",
                collection_id="col-finance",
                text="quarterly budget report confidential",
            ),
            "classification": "confidential",
        },
        {
            **payload(
                tenant_id="tenant-a",
                document_id="doc-pub",
                collection_id="col-finance",
                text="quarterly budget report public",
            ),
            "classification": "public",
        },
    ]
    await store.upsert_chunks(vectors=vectors, payloads=payloads, vector_size=384)

    info = store._client.get_collection(collection_name)
    assert info.config.params.vectors.size == 384
    assert info.config.params.vectors.distance == models.Distance.COSINE

    query = await embedder.embed_query("quarterly budget report")
    by_doc = await store.search(
        vector=query, tenant_id="tenant-a", document_ids=["doc-conf"], top_k=5
    )
    assert [r.document_id for r in by_doc] == ["doc-conf"]

    by_extra = await store.search(
        vector=query,
        tenant_id="tenant-a",
        collection_id="col-finance",
        extra_filter={"classification": "public"},
        top_k=5,
    )
    assert [r.document_id for r in by_extra] == ["doc-pub"]
