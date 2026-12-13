"""RELE fail-closed cache layer with explicit revocation invalidation.

Works out-of-the-box with zero mandatory external dependencies (pure async
in-memory store per process) and optionally synchronizes tenant/user/document
epochs through Redis when ``settings.redis_url`` is configured.

Consistency & Reliability Model:
- When ``REDIS_URL`` is empty, operates in bounded per-process LRU mode while
  still passing every cache hit through PostgreSQL authorization.
- When ``REDIS_URL`` is configured, uses bounded socket connect/read timeouts
  (default ``0.5s``) plus exponential-backoff cooldowns on failures so a dead
  Redis instance never stalls requests. Cache reads validate distributed epochs
  via one batched Redis ``MGET`` and fail closed (returning a safe cache miss)
  whenever Redis is unavailable or in cooldown, ensuring multi-worker workers
  never serve stale data across missed invalidations.

**Security invariant:** Cached retrieval or answer entries MUST NEVER bypass
PostgreSQL authorization. Every cache hit stores the referenced
``document_ids`` and passes them through an authoritative authorization
callback backed by PostgreSQL before returning any data; if any referenced
document is no longer authorized or if the check raises, the cache entry is
invalidated and never served (fail-closed).
"""

from __future__ import annotations

import asyncio
import inspect
import logging
import time
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from app.core.config import Settings

logger = logging.getLogger("securerag.rele.cache")

DEFAULT_TTL_SECONDS = 120
DEFAULT_MAX_ENTRIES = 512
DEFAULT_REDIS_CONNECT_TIMEOUT_SECONDS = 0.5
DEFAULT_REDIS_SOCKET_TIMEOUT_SECONDS = 0.5
DEFAULT_REDIS_BASE_COOLDOWN_SECONDS = 5.0
DEFAULT_REDIS_MAX_COOLDOWN_SECONDS = 60.0


@dataclass
class _CacheEntry:
    value: Any
    document_ids: tuple[str, ...]
    doc_epochs: dict[str, int]
    user_epoch: int
    tenant_epoch: int
    expires_at: float
    redis_verified: bool = False
    redis_tenant_epoch: int = 0
    redis_user_epoch: int = 0
    redis_doc_epochs: dict[str, int] = field(default_factory=dict)


class ReleCacheService:
    """Tenant-, user-, and document-scoped LRU cache that enforces live DB authz."""

    def __init__(
        self,
        settings: Settings | None = None,
        *,
        max_entries: int = DEFAULT_MAX_ENTRIES,
        default_ttl_seconds: int = DEFAULT_TTL_SECONDS,
        redis_connect_timeout_seconds: float = DEFAULT_REDIS_CONNECT_TIMEOUT_SECONDS,
        redis_socket_timeout_seconds: float = DEFAULT_REDIS_SOCKET_TIMEOUT_SECONDS,
        redis_base_cooldown_seconds: float = DEFAULT_REDIS_BASE_COOLDOWN_SECONDS,
        redis_max_cooldown_seconds: float = DEFAULT_REDIS_MAX_COOLDOWN_SECONDS,
        redis_client_factory: Callable[[str], Any] | None = None,
    ) -> None:
        self.settings = settings
        self._max_entries = max(1, int(max_entries))
        self._default_ttl_seconds = max(1, int(default_ttl_seconds))
        self._redis_connect_timeout = max(0.05, float(redis_connect_timeout_seconds))
        self._redis_socket_timeout = max(0.05, float(redis_socket_timeout_seconds))
        self._redis_base_cooldown = max(0.1, float(redis_base_cooldown_seconds))
        self._redis_max_cooldown = max(
            self._redis_base_cooldown, float(redis_max_cooldown_seconds)
        )
        self._redis_client_factory = redis_client_factory

        self._entries: OrderedDict[tuple[str, str, str], _CacheEntry] = OrderedDict()
        self._tenant_epochs: dict[str, int] = {}
        self._doc_epochs: dict[tuple[str, str], int] = {}
        self._user_epochs: dict[tuple[str, str], int] = {}
        self._hits = 0
        self._misses = 0
        self._evictions = 0
        self._invalidations = 0

        self._redis: Any | None = None
        self._redis_consecutive_failures = 0
        self._redis_total_failures = 0
        self._redis_skipped_cooldown = 0
        self._redis_cooldown_until = 0.0

    @property
    def _redis_enabled(self) -> bool:
        return bool(self.settings and (self.settings.redis_url or "").strip())

    def _in_cooldown(self, now: float | None = None) -> bool:
        current = time.monotonic() if now is None else now
        return current < self._redis_cooldown_until

    def _enter_cooldown(self, exc: BaseException) -> None:
        self._redis_consecutive_failures += 1
        self._redis_total_failures += 1
        exponent = min(self._redis_consecutive_failures - 1, 10)
        cooldown = min(self._redis_max_cooldown, self._redis_base_cooldown * (2**exponent))
        self._redis_cooldown_until = time.monotonic() + cooldown
        # Fail closed on consensus loss: never retain pre-failure distributed entries.
        self._entries.clear()
        logger.warning(
            "RELE Redis cache operation failed (%s); entering %.2fs backoff cooldown",
            type(exc).__name__,
            cooldown,
        )

    async def _close_redis_client(self) -> None:
        client = self._redis
        self._redis = None
        if client is None:
            return
        try:
            if hasattr(client, "aclose"):
                res = client.aclose()
                if inspect.isawaitable(res):
                    await res
            elif hasattr(client, "close"):
                res = client.close()
                if inspect.isawaitable(res):
                    await res
        except Exception:
            logger.debug("Ignoring error closing RELE Redis client", exc_info=True)

    async def _handle_redis_failure(self, exc: BaseException) -> None:
        await self._close_redis_client()
        self._enter_cooldown(exc)

    def _record_redis_success(self) -> None:
        if self._redis_consecutive_failures > 0:
            logger.info(
                "RELE Redis cache connection recovered after %d failure(s)",
                self._redis_consecutive_failures,
            )
        self._redis_consecutive_failures = 0
        self._redis_cooldown_until = 0.0

    def _get_redis(self):  # pragma: no cover - used when REDIS_URL configured
        if not self._redis_enabled:
            return None
        if self._in_cooldown():
            self._redis_skipped_cooldown += 1
            return None
        if self._redis is None:
            url = (self.settings.redis_url or "").strip()  # type: ignore[union-attr]
            try:
                if self._redis_client_factory is not None:
                    self._redis = self._redis_client_factory(url)
                else:
                    import redis.asyncio as aioredis

                    self._redis = aioredis.from_url(
                        url,
                        decode_responses=True,
                        socket_connect_timeout=self._redis_connect_timeout,
                        socket_timeout=self._redis_socket_timeout,
                        retry_on_timeout=False,
                        health_check_interval=0,
                    )
            except Exception as exc:
                self._redis = None
                self._enter_cooldown(exc)
                return None
        return self._redis

    async def aclose(self) -> None:
        """Close any active Redis client connections cleanly on app shutdown."""
        await self._close_redis_client()

    @staticmethod
    def _epoch_keys(
        tenant_id: str, user_id: str, doc_ids: tuple[str, ...] | list[str]
    ) -> list[str]:
        return [
            f"rele:epoch:tenant:{tenant_id}",
            f"rele:epoch:user:{tenant_id}:{user_id}",
            *(f"rele:epoch:doc:{tenant_id}:{doc_id}" for doc_id in doc_ids),
        ]

    @staticmethod
    def _parse_epoch(raw: Any) -> int:
        if raw is None:
            return 0
        return int(raw)

    async def _fetch_redis_epochs(
        self,
        tenant_id: str,
        user_id: str,
        doc_ids: tuple[str, ...],
    ) -> tuple[int, int, dict[str, int]] | None:
        client = self._get_redis()
        if client is None:
            return None
        keys = self._epoch_keys(tenant_id, user_id, doc_ids)
        try:
            values = await asyncio.wait_for(
                client.mget(keys), timeout=self._redis_socket_timeout
            )
            if not isinstance(values, (list, tuple)) or len(values) != len(keys):
                raise ValueError("Unexpected Redis MGET response shape")
            t_epoch = self._parse_epoch(values[0])
            u_epoch = self._parse_epoch(values[1])
            d_epochs = {
                doc_id: self._parse_epoch(val)
                for doc_id, val in zip(doc_ids, values[2:], strict=True)
            }
        except Exception as exc:
            await self._handle_redis_failure(exc)
            return None
        self._record_redis_success()
        return t_epoch, u_epoch, d_epochs

    async def _bump_redis_keys(self, keys: list[str]) -> bool:
        if not self._redis_enabled:
            return True
        client = self._get_redis()
        if client is None:
            # Ensure local stale entries are purged even while Redis is in cooldown.
            self._entries.clear()
            return False
        try:
            if len(keys) == 1:
                await asyncio.wait_for(
                    client.incr(keys[0]), timeout=self._redis_socket_timeout
                )
            else:
                await asyncio.wait_for(
                    asyncio.gather(*(client.incr(k) for k in keys)),
                    timeout=self._redis_socket_timeout,
                )
        except Exception as exc:
            await self._handle_redis_failure(exc)
            return False
        self._record_redis_success()
        return True

    def _current_tenant_epoch(self, tenant_id: str) -> int:
        return self._tenant_epochs.get(tenant_id, 0)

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
        ttl_seconds: int | None = None,
    ) -> None:
        doc_ids = tuple(sorted({str(doc_id) for doc_id in document_ids if doc_id}))
        redis_verified = False
        r_tenant = 0
        r_user = 0
        r_docs: dict[str, int] = {}

        if self._redis_enabled:
            fetched = await self._fetch_redis_epochs(tenant_id, user_id, doc_ids)
            if fetched is None:
                # Distributed epoch consistency unavailable: do not store unverified entry.
                return
            r_tenant, r_user, r_docs = fetched
            redis_verified = True

        doc_epochs = {
            doc_id: self._current_doc_epoch(tenant_id, doc_id) for doc_id in doc_ids
        }
        ttl = self._default_ttl_seconds if ttl_seconds is None else max(1, int(ttl_seconds))
        cache_key = (tenant_id, user_id, key)
        entry = _CacheEntry(
            value=value,
            document_ids=doc_ids,
            doc_epochs=doc_epochs,
            user_epoch=self._current_user_epoch(tenant_id, user_id),
            tenant_epoch=self._current_tenant_epoch(tenant_id),
            expires_at=time.monotonic() + ttl,
            redis_verified=redis_verified,
            redis_tenant_epoch=r_tenant,
            redis_user_epoch=r_user,
            redis_doc_epochs=r_docs,
        )
        if cache_key in self._entries:
            self._entries.move_to_end(cache_key)
        self._entries[cache_key] = entry
        while len(self._entries) > self._max_entries:
            self._entries.popitem(last=False)
            self._evictions += 1

    async def get_authorized(
        self,
        *,
        tenant_id: str,
        user_id: str,
        key: str,
        authorize_fn: Callable[[list[str]], Awaitable[set[str]]] | None = None,
        authorize_value_fn: Callable[[list[str], Any], Awaitable[set[str]]] | None = None,
    ) -> Any | None:
        """Return cached value ONLY if epochs match AND live DB authz confirms all docs.

        When ``REDIS_URL`` is enabled, reads validate distributed epochs via Redis
        ``MGET`` and fail closed (safe miss) if Redis is unavailable or in cooldown.
        If any referenced ``document_id`` fails PostgreSQL authorization or the check
        raises, the entry is evicted and ``None`` is returned.
        """
        cache_key = (tenant_id, user_id, key)
        entry = self._entries.get(cache_key)
        if entry is None:
            self._misses += 1
            return None

        now = time.monotonic()
        if entry.expires_at <= now:
            self._entries.pop(cache_key, None)
            self._misses += 1
            return None

        if entry.tenant_epoch != self._current_tenant_epoch(tenant_id):
            self._entries.pop(cache_key, None)
            self._misses += 1
            return None

        if entry.user_epoch != self._current_user_epoch(tenant_id, user_id):
            self._entries.pop(cache_key, None)
            self._misses += 1
            return None

        for doc_id, recorded_epoch in entry.doc_epochs.items():
            if self._current_doc_epoch(tenant_id, doc_id) != recorded_epoch:
                self._entries.pop(cache_key, None)
                self._misses += 1
                return None

        if self._redis_enabled:
            if not entry.redis_verified:
                self._entries.pop(cache_key, None)
                self._misses += 1
                return None
            fetched = await self._fetch_redis_epochs(tenant_id, user_id, entry.document_ids)
            if fetched is None:
                self._entries.pop(cache_key, None)
                self._misses += 1
                return None
            cur_t, cur_u, cur_docs = fetched
            if (
                cur_t != entry.redis_tenant_epoch
                or cur_u != entry.redis_user_epoch
                or any(
                    cur_docs.get(doc_id, 0) != entry.redis_doc_epochs.get(doc_id, 0)
                    for doc_id in entry.document_ids
                )
            ):
                self._entries.pop(cache_key, None)
                self._misses += 1
                return None

        if entry.document_ids:
            try:
                if authorize_value_fn is not None:
                    allowed_ids = await authorize_value_fn(
                        list(entry.document_ids), entry.value
                    )
                elif authorize_fn is not None:
                    allowed_ids = await authorize_fn(list(entry.document_ids))
                else:
                    raise ValueError("Authorization callback is required")
            except Exception:
                logger.warning("RELE cache fail-closed on authorization error", exc_info=True)
                self._entries.pop(cache_key, None)
                self._misses += 1
                return None
            if not set(entry.document_ids).issubset(allowed_ids):
                self._entries.pop(cache_key, None)
                self._misses += 1
                return None

        self._entries.move_to_end(cache_key)
        self._hits += 1
        return entry.value

    async def invalidate_tenant(self, *, tenant_id: str) -> int:
        """Invalidate all cached entries belonging to one tenant only."""
        self._tenant_epochs[tenant_id] = self._tenant_epochs.get(tenant_id, 0) + 1
        removed = 0
        for cache_key in list(self._entries.keys()):
            if cache_key[0] == tenant_id:
                self._entries.pop(cache_key, None)
                removed += 1
        self._invalidations += max(1, removed)
        await self._bump_redis_keys([f"rele:epoch:tenant:{tenant_id}"])
        return removed

    async def invalidate_user(self, *, tenant_id: str, user_id: str) -> int:
        """Invalidate all cached entries for a user within a tenant (e.g. role change)."""
        self._user_epochs[(tenant_id, user_id)] = (
            self._user_epochs.get((tenant_id, user_id), 0) + 1
        )
        removed = 0
        for cache_key in list(self._entries.keys()):
            if cache_key[0] == tenant_id and cache_key[1] == user_id:
                self._entries.pop(cache_key, None)
                removed += 1
        self._invalidations += max(1, removed)
        await self._bump_redis_keys([f"rele:epoch:user:{tenant_id}:{user_id}"])
        return removed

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

        self._invalidations += max(1, removed)
        await self._bump_redis_keys(
            [
                f"rele:epoch:user:{tenant_id}:{user_id}",
                f"rele:epoch:doc:{tenant_id}:{document_id}",
            ]
        )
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
        self._invalidations += max(1, removed)
        await self._bump_redis_keys([f"rele:epoch:doc:{tenant_id}:{document_id}"])
        return removed

    def count_document_entries(self, *, tenant_id: str, document_id: str) -> int:
        return sum(
            1
            for cache_key, entry in self._entries.items()
            if cache_key[0] == tenant_id and document_id in entry.document_ids
        )

    def stats(self) -> dict[str, int]:
        return {
            "entries": len(self._entries),
            "hits": self._hits,
            "misses": self._misses,
            "evictions": self._evictions,
            "invalidations": self._invalidations,
            "redis_failures": self._redis_total_failures,
            "redis_skipped_cooldown": self._redis_skipped_cooldown,
        }

    def clear(self) -> None:
        self._entries.clear()
        self._tenant_epochs.clear()
        self._doc_epochs.clear()
        self._user_epochs.clear()
        self._hits = 0
        self._misses = 0
        self._evictions = 0
        self._invalidations = 0
        self._redis_consecutive_failures = 0
        self._redis_total_failures = 0
        self._redis_skipped_cooldown = 0
        self._redis_cooldown_until = 0.0
