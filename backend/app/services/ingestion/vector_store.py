"""Qdrant vector store with mandatory server-side tenant filtering.

One collection is shared by every tenant; isolation is enforced by a
``tenant_id`` filter that the *server* builds from the authenticated
principal. Callers cannot override it — see :func:`build_tenant_filter`.

``QDRANT_URL=:memory:`` selects an embedded in-process instance (tests and
local development without Docker). Real deployments point QDRANT_URL at a
Docker/managed Qdrant server.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable
from typing import Any, TypeVar

import httpx
from qdrant_client import QdrantClient, models
from qdrant_client.http.exceptions import UnexpectedResponse

from app.core.exceptions import AppError, ServiceNotConfiguredError
from app.services.rag.base import RetrievedChunk, VectorStore

MEMORY_URL = ":memory:"
DEFAULT_QDRANT_TIMEOUT = 15.0
DEFAULT_RETRY_ATTEMPTS = 2
DEFAULT_RETRY_DELAY = 0.25
_T = TypeVar("_T")
_TRANSIENT_HTTP_STATUSES = frozenset({408, 429, 500, 502, 503, 504})
logger = logging.getLogger("securerag.vector_store")

# Filtered retrieval relies on these payload fields. Qdrant Cloud requires
# keyword indexes for filtered fields (including ``revoked_user_ids`` used in
# ``must_not`` ACL filters). Index creation is additive and idempotent:
# collections and vectors are never recreated or deleted.
PAYLOAD_INDEX_FIELDS = (
    "tenant_id",
    "collection_id",
    "document_id",
    "revoked_user_ids",
)


class VectorDimensionMismatchError(AppError):
    """Existing collection cannot accept vectors of the configured width.

    This is a read-only guard: no collection is recreated, resized or deleted.
    """

    def __init__(self) -> None:
        super().__init__(
            "VECTOR_DIMENSION_MISMATCH",
            "The vector collection was created with a different embedding dimension. "
            "Refusing to write into it; use a matching EMBEDDING_* configuration or "
            "a new collection. Existing vectors were not modified.",
            status_code=503,
        )


class VectorDistanceMismatchError(AppError):
    """Existing collection uses a distance metric other than COSINE.

    This is a read-only guard: no collection is recreated or deleted.
    """

    def __init__(self) -> None:
        super().__init__(
            "VECTOR_DISTANCE_MISMATCH",
            "The vector collection was created with a non-COSINE distance metric. "
            "Refusing to modify it; configure a compatible collection. "
            "Existing vectors were not modified.",
            status_code=503,
        )


def _normalize_qdrant_url(url: str) -> str:
    clean_url = (url or "").strip().strip('"').strip("'").rstrip("/")
    if not clean_url:
        raise ServiceNotConfiguredError(
            "SERVICE_NOT_CONFIGURED", "QDRANT_URL is not configured."
        )
    if clean_url != MEMORY_URL and "://" not in clean_url:
        clean_url = f"https://{clean_url}"
    return clean_url


def create_qdrant_client(
    *,
    url: str,
    api_key: str = "",
    timeout: float = DEFAULT_QDRANT_TIMEOUT,
) -> QdrantClient:
    """Create a hardened QdrantClient for local memory or Qdrant Cloud HTTPS."""
    clean_url = _normalize_qdrant_url(url)
    clean_key = (api_key or "").strip().strip('"').strip("'")
    if clean_url == MEMORY_URL:
        return QdrantClient(location=MEMORY_URL)
    return QdrantClient(
        url=clean_url,
        api_key=clean_key or None,
        timeout=max(1, int(round(timeout))),
        prefer_grpc=False,
        check_compatibility=False,
    )


def _is_transient_qdrant_error(exc: Exception) -> bool:
    """Return True only for transient transport/5xx errors, never 401/403 auth errors."""
    if isinstance(exc, UnexpectedResponse):
        return exc.status_code in _TRANSIENT_HTTP_STATUSES
    return isinstance(
        exc,
        (
            TimeoutError,
            ConnectionError,
            OSError,
            httpx.TimeoutException,
            httpx.TransportError,
        ),
    )


def _is_missing_revocation_index_error(exc: Exception) -> bool:
    """Return True when Qdrant rejects ``must_not`` on an unindexed ``revoked_user_ids``."""
    if not isinstance(exc, UnexpectedResponse) or exc.status_code != 400:
        return False
    detail = f"{exc} {getattr(exc, 'content', b'')!r}".casefold()
    return "revoked_user_ids" in detail and "index" in detail


def _safe_metadata(payload: dict[str, Any]) -> dict[str, Any]:
    """Payload fields safe to hand to authorized callers.

    Internal authorization hints (``created_by``, ``access``) and anything not
    explicitly listed never leave the vector store.
    """
    return {
        "tenant_id": str(payload.get("tenant_id", "")),
        "document_name": str(payload.get("name", "")),
        "classification": str(payload.get("classification", "")),
        "chunk_index": int(payload.get("chunk_index", 0)),
    }


def build_tenant_filter(
    tenant_id: str,
    *,
    collection_id: str | None = None,
    document_ids: list[str] | None = None,
    extra_filter: dict[str, Any] | None = None,
    exclude_user_id: str | None = None,
) -> models.Filter:
    """Build the query filter. ``tenant_id`` ALWAYS wins.

    Any caller-supplied ``extra_filter`` may add constraints (classification,
    access, ...) but a caller-supplied ``tenant_id`` entry is discarded — a
    foreign tenant id can never widen or redirect the search.
    """
    must: list[models.Condition] = [
        models.FieldCondition(key="tenant_id", match=models.MatchValue(value=str(tenant_id)))
    ]
    if collection_id:
        must.append(
            models.FieldCondition(
                key="collection_id", match=models.MatchValue(value=str(collection_id))
            )
        )
    if document_ids:
        must.append(
            models.FieldCondition(
                key="document_id", match=models.MatchAny(any=[str(d) for d in document_ids])
            )
        )
    for key, value in (extra_filter or {}).items():
        if key == "tenant_id":
            continue  # never allow a caller-supplied tenant to bypass authz
        if isinstance(value, (list, tuple, set)):
            must.append(
                models.FieldCondition(key=key, match=models.MatchAny(any=[str(v) for v in value]))
            )
        else:
            must.append(models.FieldCondition(key=key, match=models.MatchValue(value=str(value))))
    must_not: list[models.Condition] = []
    if exclude_user_id:
        must_not.append(
            models.FieldCondition(
                key="revoked_user_ids",
                match=models.MatchValue(value=str(exclude_user_id)),
            )
        )
    return models.Filter(must=must, must_not=must_not or None)


class QdrantVectorStore:
    """Implements the :class:`VectorStore` protocol on top of Qdrant."""

    def __init__(
        self,
        *,
        url: str,
        api_key: str = "",
        collection: str = "securerag",
        timeout: float = DEFAULT_QDRANT_TIMEOUT,
        retry_attempts: int = DEFAULT_RETRY_ATTEMPTS,
        retry_delay: float = DEFAULT_RETRY_DELAY,
    ) -> None:
        self._collection = (collection or "").strip() or "securerag"
        self._client = create_qdrant_client(url=url, api_key=api_key, timeout=timeout)
        self._retry_attempts = max(1, int(retry_attempts))
        self._retry_delay = max(0.0, float(retry_delay))
        self._ensured: set[int] = set()
        self._existing_checked = False
        self._revocation_index_ensured = False

    @property
    def collection_name(self) -> str:
        """Read-only collection binding (used by migration tooling)."""
        return self._collection

    # ------------------------------------------------------------- indexing
    async def upsert_chunks(
        self,
        *,
        vectors: list[list[float]],
        payloads: list[dict[str, Any]],
        vector_size: int,
    ) -> None:
        if len(vectors) != len(payloads):
            raise ValueError("vectors and payloads must have the same length")
        if not vectors:
            return
        await asyncio.to_thread(self._ensure_collection, vector_size)
        points = [
            models.PointStruct(
                id=payload["chunk_id"],
                vector=vector,
                payload=payload,
            )
            for vector, payload in zip(vectors, payloads, strict=True)
        ]
        await asyncio.to_thread(
            lambda: self._client.upsert(collection_name=self._collection, points=points, wait=True)
        )

    async def delete_document(self, *, tenant_id: str, document_id: str) -> None:
        """Delete one document's vectors — scoped to its own tenant."""
        if not await asyncio.to_thread(self._collection_exists):
            return
        delete_filter = build_tenant_filter(tenant_id, document_ids=[document_id])
        await asyncio.to_thread(
            lambda: self._client.delete(
                collection_name=self._collection,
                points_selector=models.FilterSelector(filter=delete_filter),
                wait=True,
            )
        )

    async def count_document_vectors(self, *, tenant_id: str, document_id: str) -> int:
        """Return the exact number of Qdrant points stored for a tenant/document."""
        if not await asyncio.to_thread(self._collection_exists):
            return 0
        doc_filter = build_tenant_filter(tenant_id, document_ids=[document_id])
        if hasattr(self._client, "count"):
            resp = await asyncio.to_thread(
                lambda: self._client.count(
                    collection_name=self._collection,
                    count_filter=doc_filter,
                    exact=True,
                )
            )
            return int(getattr(resp, "count", 0) or 0)
        if hasattr(self._client, "scroll"):
            points, _ = await asyncio.to_thread(
                lambda: self._client.scroll(
                    collection_name=self._collection,
                    scroll_filter=doc_filter,
                    limit=100,
                    with_payload=False,
                    with_vectors=False,
                )
            )
            return len(points or [])
        return 0

    async def set_document_collection(
        self, *, tenant_id: str, document_id: str, collection_id: str | None
    ) -> None:
        """Update ``collection_id`` payload for a document's vectors inside its tenant."""
        if not await asyncio.to_thread(self._collection_exists):
            return
        doc_filter = build_tenant_filter(tenant_id, document_ids=[document_id])
        await asyncio.to_thread(
            lambda: self._client.set_payload(
                collection_name=self._collection,
                payload={"collection_id": str(collection_id) if collection_id else None},
                points=models.FilterSelector(filter=doc_filter),
                wait=True,
            )
        )

    async def sync_document_access(
        self, *, tenant_id: str, document_id: str, revoked_user_ids: list[str]
    ) -> None:
        """Update ``revoked_user_ids`` ACL metadata without deleting shared vectors."""
        if not await asyncio.to_thread(self._collection_exists):
            return
        await asyncio.to_thread(self._ensure_revocation_index)
        doc_filter = build_tenant_filter(tenant_id, document_ids=[document_id])
        payload_ids = sorted({str(uid) for uid in revoked_user_ids if uid})
        await asyncio.to_thread(
            lambda: self._call_with_retry(
                lambda: self._client.set_payload(
                    collection_name=self._collection,
                    payload={"revoked_user_ids": payload_ids},
                    points=models.FilterSelector(filter=doc_filter),
                    wait=True,
                )
            )
        )

    def _ensure_revocation_index(self) -> bool:
        if self._revocation_index_ensured:
            return True
        try:
            info = self._client.get_collection(self._collection)
            if "revoked_user_ids" in (info.payload_schema or {}):
                self._revocation_index_ensured = True
                return True
            self._client.create_payload_index(
                collection_name=self._collection,
                field_name="revoked_user_ids",
                field_schema=models.PayloadSchemaType.KEYWORD,
                wait=True,
            )
            self._revocation_index_ensured = True
            return True
        except Exception:
            logger.warning(
                "Could not create Qdrant payload index revoked_user_ids on %s",
                self._collection,
                exc_info=True,
            )
            return False

    # -------------------------------------------------------------- searching
    async def search(
        self,
        *,
        vector: list[float],
        tenant_id: str,
        collection_id: str | None = None,
        document_ids: list[str] | None = None,
        top_k: int = 8,
        extra_filter: dict[str, Any] | None = None,
        exclude_user_id: str | None = None,
    ) -> list[RetrievedChunk]:
        if not await asyncio.to_thread(self._collection_exists):
            return []  # nothing indexed yet
        if exclude_user_id and not self._revocation_index_ensured:
            await asyncio.to_thread(self._ensure_revocation_index)
        query_filter = build_tenant_filter(
            tenant_id,
            collection_id=collection_id,
            document_ids=document_ids,
            extra_filter=extra_filter,
            exclude_user_id=exclude_user_id,
        )
        try:
            response = await asyncio.to_thread(
                lambda: self._call_with_retry(
                    lambda: self._client.query_points(
                        collection_name=self._collection,
                        query=vector,
                        limit=top_k,
                        query_filter=query_filter,
                        with_payload=True,
                    )
                )
            )
        except Exception as exc:
            if not (exclude_user_id and _is_missing_revocation_index_error(exc)):
                raise
            logger.warning(
                "Qdrant missing revoked_user_ids payload index on %s; creating and retrying",
                self._collection,
            )
            self._revocation_index_ensured = False
            await asyncio.to_thread(self._ensure_revocation_index)
            response = await asyncio.to_thread(
                lambda: self._call_with_retry(
                    lambda: self._client.query_points(
                        collection_name=self._collection,
                        query=vector,
                        limit=top_k,
                        query_filter=query_filter,
                        with_payload=True,
                    )
                )
            )
        results: list[RetrievedChunk] = []
        for point in response.points:
            payload = point.payload or {}
            payload_tenant = payload.get("tenant_id")
            if payload_tenant is not None and str(payload_tenant) != str(tenant_id):
                # CTILD defense-in-depth: never return a point whose payload tenant
                # differs from the caller's server-derived tenant_id.
                logger.error(
                    "CTILD vector tenant mismatch dropped: expected=%s actual=%s doc=%s",
                    tenant_id,
                    payload_tenant,
                    payload.get("document_id"),
                )
                continue
            text = str(payload.get("text", ""))
            results.append(
                RetrievedChunk(
                    text=text,
                    score=float(point.score),
                    document_id=str(payload.get("document_id", "")),
                    collection_id=str(payload.get("collection_id") or "") or None,
                    page_number=int(payload.get("page", 1)),
                    quote=text[:200],
                    chunk_id=str(payload.get("chunk_id", "")),
                    filename=str(payload.get("filename", "")),
                    metadata=_safe_metadata(payload),
                )
            )
        return results

    # -------------------------------------------------------------- internals
    def _ensure_collection(self, vector_size: int) -> None:
        if vector_size in self._ensured:
            return
        if not self._client.collection_exists(self._collection):
            self._client.create_collection(
                collection_name=self._collection,
                vectors_config=models.VectorParams(
                    size=vector_size, distance=models.Distance.COSINE
                ),
            )
        else:
            existing_size, existing_distance = self._collection_vector_config()
            if existing_size is not None and existing_size != vector_size:
                logger.error(
                    "Qdrant collection %s has vector dimension %s but the active "
                    "embedder produces %s; refusing to write",
                    self._collection,
                    existing_size,
                    vector_size,
                )
                raise VectorDimensionMismatchError()
            if (
                existing_distance is not None
                and existing_distance != models.Distance.COSINE
                and str(existing_distance).lower() != "cosine"
            ):
                logger.error(
                    "Qdrant collection %s has distance metric %s instead of COSINE; "
                    "refusing to write",
                    self._collection,
                    existing_distance,
                )
                raise VectorDistanceMismatchError()
        self._ensure_payload_indexes()
        self._ensured.add(vector_size)
        self._existing_checked = True

    def _ensure_payload_indexes(self) -> None:
        """Create missing keyword indexes on an existing or new collection.

        Safe to call on every process start: fields already indexed are
        skipped, and a provider that refuses index creation is logged rather
        than failing ingestion (search remains correct, only slower).
        """
        try:
            info = self._client.get_collection(self._collection)
            existing = set((info.payload_schema or {}).keys())
        except Exception:
            logger.warning(
                "Could not read Qdrant payload schema for %s", self._collection, exc_info=True
            )
            return
        for field in PAYLOAD_INDEX_FIELDS:
            if field in existing:
                if field == "revoked_user_ids":
                    self._revocation_index_ensured = True
                continue
            try:
                self._client.create_payload_index(
                    collection_name=self._collection,
                    field_name=field,
                    field_schema=models.PayloadSchemaType.KEYWORD,
                    wait=True,
                )
                if field == "revoked_user_ids":
                    self._revocation_index_ensured = True
            except Exception:
                logger.warning(
                    "Could not create Qdrant payload index %s on %s",
                    field,
                    self._collection,
                    exc_info=True,
                )

    def _call_with_retry(self, operation: Callable[[], _T]) -> _T:
        """Execute an idempotent Qdrant read with bounded transient-error retries."""
        for attempt in range(1, self._retry_attempts + 1):
            try:
                return operation()
            except Exception as exc:
                if attempt >= self._retry_attempts or not _is_transient_qdrant_error(exc):
                    raise
                if self._retry_delay > 0:
                    time.sleep(self._retry_delay)
        raise AssertionError("unreachable")

    def _collection_vector_config(self) -> tuple[int | None, Any]:
        """Read the existing collection width and distance without modifying it."""
        info = self._client.get_collection(self._collection)
        vectors = info.config.params.vectors
        if isinstance(vectors, dict):
            # Named-vector collections are not created by this application;
            # never guess which vector a write should target.
            return None, None
        size = getattr(vectors, "size", None)
        distance = getattr(vectors, "distance", None)
        return (int(size) if size is not None else None), distance

    def _collection_vector_size(self) -> int | None:
        """Read the existing collection width without modifying it."""
        size, _ = self._collection_vector_config()
        return size

    def _collection_exists(self) -> bool:
        if self._existing_checked:
            return True
        exists = self._call_with_retry(
            lambda: self._client.collection_exists(self._collection)
        )
        if exists:
            self._existing_checked = True
        return exists

    def check_health(self) -> None:
        """Read-only connectivity check used by the readiness probe."""
        self._call_with_retry(self._client.get_collections)


class UnconfiguredVectorStore:
    """Stand-in used when QDRANT_URL is empty.

    Writes/queries report SERVICE_NOT_CONFIGURED (501); deletes are a no-op
    because an environment without a vector backend has no vectors to leak.
    """

    async def upsert_chunks(
        self,
        *,
        vectors: list[list[float]],
        payloads: list[dict[str, Any]],
        vector_size: int,
    ) -> None:
        raise ServiceNotConfiguredError("SERVICE_NOT_CONFIGURED", "QDRANT_URL is not configured.")

    async def delete_document(self, *, tenant_id: str, document_id: str) -> None:
        return None

    async def count_document_vectors(self, *, tenant_id: str, document_id: str) -> int:
        return 0

    async def set_document_collection(
        self, *, tenant_id: str, document_id: str, collection_id: str | None
    ) -> None:
        return None

    async def sync_document_access(
        self, *, tenant_id: str, document_id: str, revoked_user_ids: list[str]
    ) -> None:
        return None

    def check_health(self) -> None:
        raise ServiceNotConfiguredError(
            "SERVICE_NOT_CONFIGURED", "QDRANT_URL is not configured."
        )

    async def search(
        self,
        *,
        vector: list[float],
        tenant_id: str,
        collection_id: str | None = None,
        document_ids: list[str] | None = None,
        top_k: int = 8,
        extra_filter: dict[str, Any] | None = None,
        exclude_user_id: str | None = None,
    ) -> list[RetrievedChunk]:
        raise ServiceNotConfiguredError("SERVICE_NOT_CONFIGURED", "QDRANT_URL is not configured.")


__all__ = [
    "MEMORY_URL",
    "PAYLOAD_INDEX_FIELDS",
    "QdrantVectorStore",
    "UnconfiguredVectorStore",
    "VectorDimensionMismatchError",
    "VectorDistanceMismatchError",
    "VectorStore",
    "build_tenant_filter",
    "create_qdrant_client",
]
