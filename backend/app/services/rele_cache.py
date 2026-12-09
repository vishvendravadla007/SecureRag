"""RELE fail-closed cache layer with explicit revocation invalidation.

Works out-of-the-box with zero mandatory external dependencies (pure async
in-memory store per process) and optionally mirrors document/user epochs into
Redis when ``settings.redis_url`` is configured.

**Security invariant:** Cached retrieval or answer entries MUST NEVER bypass
PostgreSQL authorization. Every cache hit stores the referenced
``document_ids`` and passes them through an authoritative ``authorize_fn``
backed by PostgreSQL before returning any data; if any referenced document is
no longer authorized or if the authorization check raises, the cache entry is
invalidated and never served (fail-closed).
"""

from __future__ import annotations

import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from app.core.config import Settings

logger = logging.getLogger("securerag.rele.cache")

DEFAULT_TTL_SECONDS = 300


@dataclass
class _CacheEntry:
    value: Any
    document_ids: tuple[str, ...]
    doc_epochs: dict[str, int]
    user_epoch: int
    expires_at: float


class ReleCacheService:
    """Tenant-, user-, and document-scoped cache that enforces live DB authz."""

    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings
        self._entries: dict[tuple[str, str, str], _CacheEntry] = {}
        self._doc_epochs: dict[tuple[str, str], int] = {}
        self._user_epochs: dict[tuple[str, str], int] = {}
        self._redis = None
        self._redis_checked = False

    def _get_redis(self):  # pragma: no cover - used only when REDIS_URL configured
        if self.settings and self.settings.redis_url and not self._redis_checked:
            self._redis_checked = True
            try:
                import redis.asyncio as aioredis

                self._redis = aioredis.from_url(
                    self.settings.redis_url, decode_responses=True
                )
            except Exception:
                logger.warning("Redis unavailable for RELE cache; using local memory")
                self._redis = None
        return self._redis

    def _current_doc_epoch(self, tenant_id: str, document_id: str) -> int:
        return self._doc_epochs.get((tenant_id, document_id), 0)

    def _current_user_epoch(self, tenant_id: str, user_id: str) -> int:
        return self._user_epochs.get((tenant_id, user_id), 0)

    async def put(
        self,
        *,
        tenant_id: str,
        user_id: str,
        key: str,
        value: Any,
        document_ids: list[str] | set[str] | tuple[str, ...],
        ttl_seconds: int = DEFAULT_TTL_SECONDS,
    ) -> None:
        doc_ids = tuple(sorted({str(doc_id) for doc_id in document_ids if doc_id}))
        doc_epochs = {
            doc_id: self._current_doc_epoch(tenant_id, doc_id) for doc_id in doc_ids
        }
        entry = _CacheEntry(
            value=value,
            document_ids=doc_ids,
            doc_epochs=doc_epochs,
            user_epoch=self._current_user_epoch(tenant_id, user_id),
            expires_at=time.monotonic() + max(1, ttl_seconds),
        )
        self._entries[(tenant_id, user_id, key)] = entry

    async def get_authorized(
        self,
        *,
        tenant_id: str,
        user_id: str,
        key: str,
        authorize_fn: Callable[[list[str]], Awaitable[set[str]]],
    ) -> Any | None:
        """Return cached value ONLY if epochs match AND live DB authz confirms all docs.

        Fails closed: if ``authorize_fn`` raises or omits any referenced
        ``document_id``, invalidates the cache entry and returns ``None``.
        """
        cache_key = (tenant_id, user_id, key)
        entry = self._entries.get(cache_key)
        if entry is None:
            return None

        now = time.monotonic()
        if entry.expires_at <= now:
            self._entries.pop(cache_key, None)
            return None

        if entry.user_epoch != self._current_user_epoch(tenant_id, user_id):
            self._entries.pop(cache_key, None)
            return None

        for doc_id, recorded_epoch in entry.doc_epochs.items():
            if self._current_doc_epoch(tenant_id, doc_id) != recorded_epoch:
                self._entries.pop(cache_key, None)
                return None

        if entry.document_ids:
            try:
                allowed_ids = await authorize_fn(list(entry.document_ids))
            except Exception:
                logger.warning("RELE cache fail-closed on authorization error", exc_info=True)
                self._entries.pop(cache_key, None)
                return None
            if not set(entry.document_ids).issubset(allowed_ids):
                self._entries.pop(cache_key, None)
                return None

        return entry.value

    async def invalidate_user_document(
        self, *, tenant_id: str, user_id: str, document_id: str
    ) -> int:
        """Invalidate all cached entries for an affected user/document pair."""
        self._user_epochs[(tenant_id, user_id)] = (
            self._user_epochs.get((tenant_id, user_id), 0) + 1
        )
        self._doc_epochs[(tenant_id, document_id)] = (
            self._doc_epochs.get((tenant_id, document_id), 0) + 1
        )
        removed = 0
        for cache_key, entry in list(self._entries.items()):
            entry_tenant, entry_user, _ = cache_key
            if entry_tenant != tenant_id:
                continue
            if entry_user == user_id or document_id in entry.document_ids:
                self._entries.pop(cache_key, None)
                removed += 1

        redis = self._get_redis()
        if redis is not None:  # pragma: no cover - optional redis
            try:
                await redis.incr(f"rele:epoch:user:{tenant_id}:{user_id}")
                await redis.incr(f"rele:epoch:doc:{tenant_id}:{document_id}")
            except Exception:
                logger.warning("Redis cache epoch bump failed; local cache still invalidated")
        return removed

    async def invalidate_document(self, *, tenant_id: str, document_id: str) -> int:
        self._doc_epochs[(tenant_id, document_id)] = (
            self._doc_epochs.get((tenant_id, document_id), 0) + 1
        )
        removed = 0
        for cache_key, entry in list(self._entries.items()):
            if cache_key[0] == tenant_id and document_id in entry.document_ids:
                self._entries.pop(cache_key, None)
                removed += 1
        redis = self._get_redis()
        if redis is not None:  # pragma: no cover - optional redis
            try:
                await redis.incr(f"rele:epoch:doc:{tenant_id}:{document_id}")
            except Exception:
                logger.warning("Redis document cache epoch bump failed")
        return removed

    def count_document_entries(self, *, tenant_id: str, document_id: str) -> int:
        return sum(
            1
            for cache_key, entry in self._entries.items()
            if cache_key[0] == tenant_id and document_id in entry.document_ids
        )

    def clear(self) -> None:
        self._entries.clear()
        self._doc_epochs.clear()
        self._user_epochs.clear()
