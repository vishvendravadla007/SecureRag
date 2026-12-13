"""RAG service factory.

Provider implementations register behind the protocols in
``app.services.rag.base`` and are selected by configuration. Imports of the
concrete providers happen *inside* the factory functions to keep the package
free of import cycles with ``app.services.ingestion``.
"""

from __future__ import annotations

import inspect

from app.core.config import Settings
from app.core.exceptions import ServiceNotConfiguredError
from app.services.rag.base import (
    DocumentProcessor,
    EmbeddingService,
    LexicalIndex,
    LLMProvider,
    Reranker,
    Retriever,
    VectorStore,
)

# filled in by provider modules as they are implemented, e.g.
#   _LLM_PROVIDERS["openai"] = OpenAIProvider
_LLM_PROVIDERS: dict[str, type] = {}
_RERANKERS: dict[str, type] = {}


def get_document_processor(settings: Settings) -> DocumentProcessor:
    from app.services.ingestion.processor import FileDocumentProcessor

    return FileDocumentProcessor()


def get_embedding_service(settings: Settings) -> EmbeddingService:
    from app.services.ingestion.embeddings import (
        FastEmbedEmbeddingProvider,
        HashingEmbeddingProvider,
    )

    provider = settings.embedding_provider.strip().lower()
    if provider == "hashing":
        return HashingEmbeddingProvider(dimension=settings.embedding_dim)
    if provider == "fastembed":
        # Model metadata is verified inside the provider before any download;
        # a missing dependency, unknown model or EMBEDDING_DIM mismatch is a
        # clear SERVICE_NOT_CONFIGURED (501), never a hashing fallback.
        return FastEmbedEmbeddingProvider.from_settings(settings)
    raise ServiceNotConfiguredError(
        "SERVICE_NOT_CONFIGURED",
        f"Embedding provider '{settings.embedding_provider}' is unknown. "
        "Set EMBEDDING_PROVIDER to 'hashing' or 'fastembed'.",
    )


def get_vector_store(settings: Settings) -> VectorStore:
    """Build the configured vector store (raises when QDRANT_URL is empty)."""
    if not settings.qdrant_url:
        raise ServiceNotConfiguredError("SERVICE_NOT_CONFIGURED", "QDRANT_URL is not configured.")
    from app.services.ingestion.vector_store import QdrantVectorStore

    return QdrantVectorStore(
        url=settings.qdrant_url,
        api_key=settings.qdrant_api_key,
        collection=settings.qdrant_collection,
        timeout=settings.qdrant_timeout_seconds,
    )


def build_vector_store(settings: Settings) -> VectorStore:
    """Startup variant: never raises.

    Returns an :class:`UnconfiguredVectorStore` when QDRANT_URL is empty so
    the app still boots; uploads then fail cleanly with SERVICE_NOT_CONFIGURED.
    """
    try:
        return get_vector_store(settings)
    except ServiceNotConfiguredError:
        from app.services.ingestion.vector_store import UnconfiguredVectorStore

        return UnconfiguredVectorStore()


def get_retriever(
    settings: Settings, *, db, vector_store: VectorStore | None = None
) -> Retriever:
    """Build the tenant-scoped retriever from configured providers.

    ``vector_store`` should be the app's shared instance (``app.state``) so
    embedded/in-memory stores are reused; when omitted the store is built from
    settings (raises SERVICE_NOT_CONFIGURED if QDRANT_URL is empty). The
    configured reranker is resolved here through :func:`get_reranker` — an
    unknown ``RERANKER_PROVIDER`` raises SERVICE_NOT_CONFIGURED (501) with no
    fallback to another provider. The lexical index is bound to the request's
    database session (milestone 3 Option A: ``SqlLexicalIndex`` on ``db``);
    with no session it stays the explicit ``NullLexicalIndex``.
    ``settings.retrieval_mode`` (server-side only, default ``vector``) is
    passed through: ``vector`` keeps ``retrieve()`` exactly as before;
    ``hybrid`` (milestone 4) activates the fused vector + lexical candidate
    path inside the retriever — the endpoint and ``RetrieveIn`` stay
    mode-agnostic.
    """
    from app.services.rag.retriever import TenantScopedRetriever

    store = vector_store if vector_store is not None else get_vector_store(settings)
    return TenantScopedRetriever(
        db=db,
        embedder=get_embedding_service(settings),
        vector_store=store,
        reranker=get_reranker(settings),
        rerank_top_k=settings.reranker_top_k,
        rerank_max_candidates=settings.reranker_max_candidates,
        lexical_index=get_lexical_index(settings, db=db),
        retrieval_mode=settings.retrieval_mode,
        retrieval_timeout_seconds=settings.qdrant_timeout_seconds,
    )


def get_reranker(settings: Settings) -> Reranker:
    """Build the configured reranker.

    Importing the provider module self-registers the ``heuristic`` and
    ``fastembed`` providers in ``_RERANKERS``. Providers that need settings
    expose a ``from_settings`` classmethod (the neural provider does); the
    heuristic provider stays zero-argument. An unknown ``RERANKER_PROVIDER``
    raises SERVICE_NOT_CONFIGURED (501) — there is no silent fallback.
    """
    from app.services.rag import reranker

    name = getattr(settings, "reranker_provider", None) or reranker.PROVIDER_NAME
    provider = _RERANKERS.get(str(name).strip().lower())
    if provider is None:
        raise ServiceNotConfiguredError(
            "SERVICE_NOT_CONFIGURED",
            f"Reranker provider '{name}' has no implementation yet.",
        )
    builder = getattr(provider, "from_settings", None)
    if callable(builder):
        return builder(settings)
    return provider()


def get_lexical_index(settings: Settings, db=None) -> LexicalIndex:
    """Build the lexical index for the current call site (Option A).

    * ``db`` supplied → :class:`~app.services.rag.lexical.SqlLexicalIndex`,
      a persistent, tenant-scoped store on the caller's own session. Its
      writes are flush-only: the caller owns commit/rollback (milestone 2 —
      storage only; retrieval stays vector-only).
    * no ``db`` → :class:`~app.services.rag.lexical.NullLexicalIndex`, the
      explicit no-op for call sites without a session (e.g. the retriever
      factory). This is an explicit absence of storage, not a silent
      fallback from a configured provider.

    The dialect (PostgreSQL GIN vs SQLite FTS5 mirror) is detected from the
    session itself; no extra provider setting exists. ``settings`` stays in
    the signature for call-site compatibility and future configuration.
    """
    if db is None:
        from app.services.rag.lexical import NullLexicalIndex

        return NullLexicalIndex()

    from app.services.rag.lexical import SqlLexicalIndex

    return SqlLexicalIndex(db)


def get_llm_provider(settings: Settings, *, http_client_manager=None) -> LLMProvider:
    """Build the configured answer provider.

    Importing the provider module self-registers it in ``_LLM_PROVIDERS``.
    An unset ``LLM_PROVIDER`` or a provider without an implementation raises
    SERVICE_NOT_CONFIGURED (501) — there is no silent fallback, so a request
    that asks for real generation never receives a substitute answer.
    """
    from app.services.rag import llm  # noqa: F401 - registers the openai provider

    if not settings.llm_provider:
        raise ServiceNotConfiguredError("SERVICE_NOT_CONFIGURED", "LLM_PROVIDER is not set.")
    provider = _LLM_PROVIDERS.get(settings.llm_provider.strip().lower())
    if provider is None:
        raise ServiceNotConfiguredError(
            "SERVICE_NOT_CONFIGURED",
            f"LLM provider '{settings.llm_provider}' has no implementation yet.",
        )
    if http_client_manager is not None:
        try:
            sig = inspect.signature(provider)
            if "client_manager" in sig.parameters:
                return provider(settings, client_manager=http_client_manager)  # type: ignore[call-arg]
        except (TypeError, ValueError):
            pass
    return provider(settings)  # type: ignore[call-arg]


__all__ = [
    "DocumentProcessor",
    "EmbeddingService",
    "LexicalIndex",
    "LLMProvider",
    "Reranker",
    "Retriever",
    "VectorStore",
    "build_vector_store",
    "get_document_processor",
    "get_embedding_service",
    "get_lexical_index",
    "get_llm_provider",
    "get_reranker",
    "get_retriever",
    "get_vector_store",
]
