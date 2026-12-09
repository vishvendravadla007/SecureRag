"""Cross-Tenant Information Leakage Detection and Prevention Engine (CTILD).

Combines:
- Hard server-side tenant boundary assertions across repositories, Qdrant vector
  search payloads, SQLite FTS5 / PostgreSQL lexical hydration, and RELE cache.
- Passive, non-oracle telemetry logging of foreign tenant header denials and
  cross-tenant resource UUID probes (HTTP responses still return identical generic
  403/404 payloads without leaking foreign existence).
- Sliding-window repeated enumeration detection & ``REPEATED_ENUMERATION_ALERT``
  escalation.
- Strict tenant-scoped isolation dashboards vs platform-admin global visibility.
"""

from __future__ import annotations

import logging
import re
import uuid
from datetime import UTC, timedelta
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.core.exceptions import AuthorizationError
from app.models import (
    AuditLog,
    Collection,
    Conversation,
    Document,
    Tenant,
    TenantIsolationEvent,
    User,
    utcnow,
)
from app.repositories import (
    CollectionRepository,
    ConversationRepository,
    DocumentRepository,
)
from app.schemas.ctild import (
    IsolationEventOut,
    IsolationOverviewOut,
    IsolationSelfCheckOut,
)
from app.services.rele_cache import ReleCacheService

logger = logging.getLogger("securerag.ctild")

_UUID_RE = re.compile(
    r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
)


def is_platform_admin(user: User, settings: Settings | None = None) -> bool:
    """Return True iff the authenticated user's verified email is explicitly allowlisted."""
    cfg = settings or get_settings()
    email = (getattr(user, "email", "") or "").strip().lower()
    return bool(email and email in cfg.platform_admin_email_set)


def serialize_isolation_event(
    event: TenantIsolationEvent, *, mask_external_actor: bool = False
) -> IsolationEventOut:
    return IsolationEventOut(
        id=str(event.id),
        tenant_id=str(event.tenant_id) if event.tenant_id else None,
        target_tenant_id=(
            str(event.target_tenant_id) if event.target_tenant_id else None
        ),
        user_id=None if mask_external_actor else (str(event.user_id) if event.user_id else None),
        user_email=(
            "[external principal]"
            if mask_external_actor and event.user_email
            else event.user_email
        ),
        event_type=event.event_type,
        severity=event.severity,  # type: ignore[arg-type]
        resource_type=event.resource_type,
        resource_id=event.resource_id,
        endpoint=event.endpoint,
        ip_address=event.ip_address,
        blocked=bool(event.blocked),
        alert_triggered=bool(event.alert_triggered),
        details=dict(event.details or {}),
        created_at=event.created_at,
    )


class CtildService:
    """Tenant isolation monitoring, enumeration detection, and self-checks."""

    def __init__(self, db: AsyncSession, *, settings: Settings | None = None) -> None:
        self.db = db
        self.settings = settings or get_settings()

    async def record_event(
        self,
        *,
        tenant_id: uuid.UUID | None,
        target_tenant_id: uuid.UUID | None = None,
        user_id: uuid.UUID | None = None,
        user_email: str | None = None,
        event_type: str,
        severity: str = "HIGH",
        resource_type: str | None = None,
        resource_id: str | None = None,
        endpoint: str | None = None,
        ip_address: str | None = None,
        blocked: bool = True,
        details: dict[str, Any] | None = None,
    ) -> TenantIsolationEvent:
        """Persist a cross-tenant anomaly/probe and escalate on repeated attempts."""
        now = utcnow()
        window_mins = int(getattr(self.settings, "ctild_alert_window_minutes", 15))
        threshold = int(getattr(self.settings, "ctild_alert_threshold", 3))
        since = now - timedelta(minutes=window_mins)

        # Sliding-window count of recent blocked/suspicious isolation events
        prior_count = 0
        if user_id is not None or ip_address:
            clauses = [TenantIsolationEvent.created_at >= since]
            actor_clauses = []
            if user_id is not None:
                actor_clauses.append(TenantIsolationEvent.user_id == user_id)
            if ip_address:
                actor_clauses.append(TenantIsolationEvent.ip_address == ip_address)
            prior_count = int(
                (
                    await self.db.execute(
                        select(func.count(TenantIsolationEvent.id)).where(
                            *clauses, or_(*actor_clauses)
                        )
                    )
                ).scalar_one()
            )

        escalated = (prior_count + 1) >= threshold
        effective_severity = "CRITICAL" if escalated else severity

        event = TenantIsolationEvent(
            tenant_id=tenant_id,
            target_tenant_id=target_tenant_id,
            user_id=user_id,
            user_email=user_email,
            event_type=event_type,
            severity=effective_severity,
            resource_type=resource_type,
            resource_id=resource_id,
            endpoint=endpoint[:255] if endpoint else None,
            ip_address=ip_address[:64] if ip_address else None,
            blocked=blocked,
            alert_triggered=escalated,
            details=dict(details or {}),
        )
        self.db.add(event)

        audit_tenant_id = tenant_id or target_tenant_id
        if audit_tenant_id is not None:
            self.db.add(
                AuditLog(
                    tenant_id=audit_tenant_id,
                    user_id=user_id if tenant_id == audit_tenant_id else None,
                    action="CTILD_ISOLATION_EVENT",
                    resource_type=resource_type or "tenant",
                    resource_id=resource_id or str(audit_tenant_id),
                    resource_label=event_type,
                    ip_address=ip_address,
                    status="failure" if blocked else "success",
                    metadata_={
                        "event_type": event_type,
                        "severity": effective_severity,
                        "alert_triggered": str(escalated),
                    },
                )
            )

        if escalated:
            alert_ev = TenantIsolationEvent(
                tenant_id=tenant_id,
                target_tenant_id=target_tenant_id,
                user_id=user_id,
                user_email=user_email,
                event_type="REPEATED_ENUMERATION_ALERT",
                severity="CRITICAL",
                resource_type=resource_type,
                resource_id=resource_id,
                endpoint=endpoint[:255] if endpoint else None,
                ip_address=ip_address[:64] if ip_address else None,
                blocked=True,
                alert_triggered=True,
                details={
                    "recent_attempts": prior_count + 1,
                    "window_minutes": window_mins,
                    "trigger_event": event_type,
                },
            )
            self.db.add(alert_ev)
            if audit_tenant_id is not None:
                self.db.add(
                    AuditLog(
                        tenant_id=audit_tenant_id,
                        user_id=user_id if tenant_id == audit_tenant_id else None,
                        action="CTILD_ENUMERATION_ALERT",
                        resource_type=resource_type or "tenant",
                        resource_id=resource_id or str(audit_tenant_id),
                        resource_label="Repeated cross-tenant enumeration alert",
                        ip_address=ip_address,
                        status="failure",
                        metadata_={
                            "attempts": str(prior_count + 1),
                            "window_minutes": str(window_mins),
                        },
                    )
                )

        await self.db.flush()
        return event

    async def detect_foreign_resource_probe(
        self,
        *,
        error_code: str,
        path: str,
        caller_tenant_id: uuid.UUID | None,
        user_id: uuid.UUID | None,
        user_email: str | None,
        ip_address: str | None,
        raw_target_tenant: str | None = None,
    ) -> None:
        """Inspect denied/missing resource requests for cross-tenant probes (non-oracle)."""
        if error_code == "TENANT_ACCESS_DENIED":
            target_uuid: uuid.UUID | None = None
            if raw_target_tenant:
                try:
                    target_uuid = uuid.UUID(str(raw_target_tenant).strip())
                except ValueError:
                    target_uuid = None
            await self.record_event(
                tenant_id=caller_tenant_id,
                target_tenant_id=target_uuid,
                user_id=user_id,
                user_email=user_email,
                event_type="TENANT_HEADER_DENIED",
                severity="HIGH",
                resource_type="tenant",
                resource_id=str(target_uuid) if target_uuid else None,
                endpoint=path,
                ip_address=ip_address,
                blocked=True,
                details={"reason": "Caller attempted access to unauthorized tenant context."},
            )
            await self.db.commit()
            return

        if caller_tenant_id is None:
            return
        matches = _UUID_RE.findall(path or "")
        if not matches:
            return
        try:
            resource_uuid = uuid.UUID(matches[-1])
        except ValueError:
            return

        foreign_tenant_id: uuid.UUID | None = None
        resource_type: str | None = None
        if error_code == "DOCUMENT_NOT_FOUND":
            resource_type = "document"
            foreign_tenant_id = (
                await self.db.execute(
                    select(Document.tenant_id).where(
                        Document.id == resource_uuid,
                        Document.tenant_id != caller_tenant_id,
                    )
                )
            ).scalar_one_or_none()
        elif error_code in {"CONVERSATION_NOT_FOUND", "MESSAGE_NOT_FOUND"}:
            resource_type = "conversation"
            foreign_tenant_id = (
                await self.db.execute(
                    select(Conversation.tenant_id).where(
                        Conversation.id == resource_uuid,
                        Conversation.tenant_id != caller_tenant_id,
                    )
                )
            ).scalar_one_or_none()
        elif error_code == "COLLECTION_NOT_FOUND":
            resource_type = "collection"
            foreign_tenant_id = (
                await self.db.execute(
                    select(Collection.tenant_id).where(
                        Collection.id == resource_uuid,
                        Collection.tenant_id != caller_tenant_id,
                    )
                )
            ).scalar_one_or_none()

        if foreign_tenant_id is not None:
            await self.record_event(
                tenant_id=caller_tenant_id,
                target_tenant_id=foreign_tenant_id,
                user_id=user_id,
                user_email=user_email,
                event_type="FOREIGN_RESOURCE_PROBE",
                severity="HIGH",
                resource_type=resource_type,
                resource_id=str(resource_uuid),
                endpoint=path,
                ip_address=ip_address,
                blocked=True,
                details={
                    "error_code": error_code,
                    "note": "Generic 404 returned to prevent resource existence leakage.",
                },
            )
            await self.db.commit()

    # -------------------------------------------------------------- overview
    async def overview(
        self,
        *,
        tenant: Tenant,
        user: User,
        scope: str = "tenant",
        limit: int = 50,
    ) -> IsolationOverviewOut:
        plat_admin = is_platform_admin(user, self.settings)
        normalized_scope = (scope or "tenant").strip().lower()
        if normalized_scope not in {"tenant", "global"}:
            normalized_scope = "tenant"
        if normalized_scope == "global" and not plat_admin:
            raise AuthorizationError(
                "FORBIDDEN",
                "Global cross-tenant monitoring requires platform administrator access.",
            )

        query = select(TenantIsolationEvent)
        if normalized_scope == "tenant":
            query = query.where(
                or_(
                    TenantIsolationEvent.tenant_id == tenant.id,
                    TenantIsolationEvent.target_tenant_id == tenant.id,
                )
            )
        rows = list(
            (
                await self.db.execute(
                    query.order_by(TenantIsolationEvent.created_at.desc()).limit(limit)
                )
            )
            .scalars()
            .all()
        )
        since_24h = utcnow() - timedelta(hours=24)

        count_query = select(TenantIsolationEvent)
        if normalized_scope == "tenant":
            count_query = count_query.where(
                or_(
                    TenantIsolationEvent.tenant_id == tenant.id,
                    TenantIsolationEvent.target_tenant_id == tenant.id,
                )
            )
        all_rows = list((await self.db.execute(count_query)).scalars().all())
        events_24h = sum(
            1
            for r in all_rows
            if (
                r.created_at.replace(tzinfo=UTC)
                if r.created_at.tzinfo is None
                else r.created_at
            )
            >= since_24h
        )
        blocked_count = sum(1 for r in all_rows if r.blocked)
        alert_count = sum(1 for r in all_rows if r.alert_triggered)
        high_crit_count = sum(
            1 for r in all_rows if r.severity in {"HIGH", "CRITICAL"}
        )

        serialized = [
            serialize_isolation_event(
                ev,
                mask_external_actor=(
                    normalized_scope == "tenant"
                    and ev.tenant_id is not None
                    and ev.tenant_id != tenant.id
                ),
            )
            for ev in rows
        ]
        alerts = [ev for ev in serialized if ev.alert_triggered or ev.severity == "CRITICAL"][
            :15
        ]

        return IsolationOverviewOut(
            scope_applied=normalized_scope,  # type: ignore[arg-type]
            is_platform_admin=plat_admin,
            total_events=len(all_rows),
            blocked_count=blocked_count,
            alert_count=alert_count,
            high_or_critical_count=high_crit_count,
            events_last_24h=events_24h,
            active_alerts=alerts,
            events=serialized,
        )

    # ------------------------------------------------------------ live self-check
    async def run_isolation_self_check(
        self, *, tenant: Tenant, cache: ReleCacheService | None = None
    ) -> IsolationSelfCheckOut:
        """Execute non-destructive boundary verification checks on live repositories."""
        synthetic_foreign_tenant = uuid.uuid4()
        synthetic_doc_id = uuid.uuid4()
        checks: dict[str, bool] = {}

        # 1. DocumentRepository tenant boundary
        doc_rows, _ = await DocumentRepository(self.db).list(
            synthetic_foreign_tenant, limit=5
        )
        checks["postgresql_document_repository_fence"] = len(doc_rows) == 0

        # 2. CollectionRepository tenant boundary
        col_rows = await CollectionRepository(self.db).list(synthetic_foreign_tenant)
        checks["postgresql_collection_repository_fence"] = len(col_rows) == 0

        # 3. ConversationRepository tenant boundary
        convo_rows = await ConversationRepository(self.db).list_for_user(
            synthetic_foreign_tenant,
            tenant.created_by if hasattr(tenant, "created_by") else uuid.uuid4(),
        )
        checks["postgresql_conversation_repository_fence"] = len(convo_rows) == 0

        # 4. Cache tenant namespace isolation
        test_cache = cache or ReleCacheService(self.settings)
        probe_key = f"ctild-selfcheck:{uuid.uuid4()}"
        await test_cache.put(
            tenant_id=str(synthetic_foreign_tenant),
            user_id="probe-user",
            key=probe_key,
            value={"secret": "isolated"},
            document_ids=[str(synthetic_doc_id)],
        )
        hit_from_caller_tenant = await test_cache.get_authorized(
            tenant_id=str(tenant.id),
            user_id="probe-user",
            key=probe_key,
            authorize_fn=lambda ids: _allow_all(ids),
        )
        test_cache.clear() if cache is None else await test_cache.invalidate_document(
            tenant_id=str(synthetic_foreign_tenant), document_id=str(synthetic_doc_id)
        )
        checks["rele_cache_tenant_partition"] = hit_from_caller_tenant is None

        passed = sum(1 for v in checks.values() if v)
        return IsolationSelfCheckOut(
            status="PASS" if passed == len(checks) else "FAIL",
            checks_run=len(checks),
            checks_passed=passed,
            verified_boundaries=[k for k, v in checks.items() if v],
            tested_at=utcnow(),
            details=checks,
        )


async def _allow_all(ids: list[str]) -> set[str]:
    return set(ids)


async def log_ctild_exception_event(
    *,
    session_factory: Any,
    settings: Settings | None,
    error_code: str,
    path: str,
    raw_token: str | None,
    raw_tenant_hint: str | None,
    ip_address: str | None,
) -> None:
    """Safely record CTILD exception probe on an isolated DB session."""
    if session_factory is None or settings is None:
        return
    if not getattr(settings, "ctild_enabled", True):
        return
    if error_code not in {
        "TENANT_ACCESS_DENIED",
        "DOCUMENT_NOT_FOUND",
        "CONVERSATION_NOT_FOUND",
        "MESSAGE_NOT_FOUND",
        "COLLECTION_NOT_FOUND",
    }:
        return
    if not raw_token:
        return
    try:
        from app.core.security import ACCESS_TOKEN_TYPE, decode_token
        from app.repositories import UserRepository

        user_uuid = decode_token(raw_token, settings, ACCESS_TOKEN_TYPE)
        async with session_factory() as db:
            user_repo = UserRepository(db)
            user = await user_repo.get(user_uuid)
            if user is None:
                return
            memberships = await user_repo.memberships_with_tenants(user.id)
            if not memberships:
                return
            member_tenant_ids = [t.id for _, t in memberships]
            caller_tenant_id = member_tenant_ids[0]
            if raw_tenant_hint:
                try:
                    hint_uuid = uuid.UUID(str(raw_tenant_hint).strip())
                    if hint_uuid in member_tenant_ids:
                        caller_tenant_id = hint_uuid
                except ValueError:
                    pass
            await CtildService(db, settings=settings).detect_foreign_resource_probe(
                error_code=error_code,
                path=path,
                caller_tenant_id=caller_tenant_id,
                user_id=user.id,
                user_email=user.email,
                ip_address=ip_address,
                raw_target_tenant=raw_tenant_hint,
            )
    except Exception:  # noqa: BLE001 - security telemetry must never crash error handling
        logger.debug("CTILD passive probe recording failed cleanly", exc_info=True)
