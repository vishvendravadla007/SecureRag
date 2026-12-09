"""Audit routes — organization activity, ADMIN+ only."""

from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Response
from sqlalchemy import select

from app.core.dependencies import (
    CurrentMembership,
    CurrentTenant,
    CurrentUser,
    DbSession,
    require_permission,
)
from app.core.permissions import Role, role_at_least
from app.models import Document, DocumentPermission
from app.repositories import AuditRepository
from app.schemas.audit import AuditEventOut, NotificationOut
from app.services.document_service import DocumentService

audit_router = APIRouter(prefix="/audit", tags=["Audit"])
notifications_router = APIRouter(prefix="/notifications", tags=["Audit"])


def _filters(
    user: Annotated[str | None, Query(alias="user")] = None,
    action: Annotated[str | None, Query(alias="action")] = None,
    resource: Annotated[str | None, Query(alias="resource")] = None,
    status_filter: Annotated[str | None, Query(alias="status")] = None,
) -> dict:
    return {
        "actor": user,
        "action": action,
        "resource": resource,
        "status": status_filter,
    }


@audit_router.get(
    "",
    response_model=list[AuditEventOut],
    summary="List audit events",
    dependencies=[Depends(require_permission("view_audit_logs"))],
)
async def list_audit_events(
    response: Response,
    tenant: CurrentTenant,
    db: DbSession,
    filters: Annotated[dict, Depends(_filters)],
    limit: Annotated[int, Query(ge=1, le=500)] = 200,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> list[AuditEventOut]:
    rows, total = await AuditRepository(db).list(
        tenant.id, offset=offset, limit=limit, **filters
    )
    response.headers["X-Total-Count"] = str(total)
    events: list[AuditEventOut] = []
    for entry, actor in rows:
        events.append(
            AuditEventOut(
                id=str(entry.id),
                timestamp=entry.created_at,
                user=actor.name if actor else "System",
                user_email=actor.email if actor else "",
                action=entry.action,
                resource=entry.resource_label or "",
                resource_type=entry.resource_type,
                ip_address=entry.ip_address or "",
                status=entry.status,  # type: ignore[arg-type]
                user_agent=entry.user_agent or "",
                metadata=entry.metadata_ or {},
            )
        )
    return events


_NOTIFICATION_TITLES: dict[str, tuple[str, str]] = {
    "DOCUMENT_UPLOAD": ("Document uploaded", "document"),
    "DOCUMENT_INDEXED": ("Document indexed and ready", "document"),
    "INGESTION_FAILED": ("Document indexing failed", "document"),
    "DOCUMENT_DELETE": ("Document deleted", "document"),
    "USER_INVITED": ("Team member invited", "user"),
    "USER_ACTIVATED": ("Invitation accepted", "user"),
    "USER_REMOVED": ("Team member removed", "user"),
    "API_KEY_CREATED": ("API key created", "api_key"),
    "API_KEY_ROTATED": ("API key rotated", "api_key"),
    "API_KEY_REVOKED": ("API key revoked", "api_key"),
    "PERMISSION_CHANGED": ("Access policy updated", "security"),
    "DOCUMENT_ACCESS_REVOKED": ("Document access revoked", "security"),
    "DOCUMENT_ACCESS_GRANTED": ("Document access granted", "security"),
    "REVOCATION_EVENT_PROCESSED": ("Revocation sync completed", "security"),
    "REVOCATION_SYNC_FAILED": ("Revocation sync failed", "security"),
    "EVIDENCE_REVALIDATED": ("Answer evidence revalidated", "security"),
    "KBPDE_INTEGRITY_CHECKED": ("Document integrity verified", "security"),
    "KBPDE_DUPLICATE_DETECTED": ("Duplicate document detected", "security"),
    "KBPDE_CONFLICT_DETECTED": ("Conflicting claim detected", "security"),
    "KBPDE_ANOMALY_DETECTED": ("Content anomaly detected", "security"),
    "KBPDE_QUARANTINED": ("Document quarantined by KBPDE", "security"),
    "KBPDE_ADMIN_DECISION": ("Security review recorded", "security"),
    "KBPDE_RESCAN": ("Document security rescanned", "security"),
    "KBPDE_ANALYSIS_FAILED": ("Security analysis failed", "security"),
    "KBPDE_RETRIEVAL_EXCLUDED": ("Quarantined evidence excluded", "security"),
    "CLEVE_ANSWER_VALIDATED": ("Answer claims verified and corrected", "security"),
    "CLEVE_MESSAGE_VERIFIED": ("Message claims re-verified", "security"),
    "DDVE_DELETION_VERIFIED": ("Document deletion verified", "security"),
    "DDVE_DELETION_PARTIAL": ("Document deletion verification pending retry", "security"),
    "DDVE_DELETION_FAILED": ("Document deletion verification failed", "security"),
    "CTILD_ISOLATION_EVENT": ("Cross-tenant boundary probe blocked", "security"),
    "CTILD_ENUMERATION_ALERT": ("Repeated cross-tenant enumeration alert", "security"),
    "SETTINGS_UPDATED": ("Workspace settings updated", "security"),
    "PASSWORD_CHANGED": ("Password changed", "security"),
}


@notifications_router.get(
    "",
    response_model=list[NotificationOut],
    summary="Recent workspace notifications scoped by caller role",
)
async def list_notifications(
    tenant: CurrentTenant,
    user: CurrentUser,
    membership: CurrentMembership,
    db: DbSession,
    limit: Annotated[int, Query(ge=1, le=50)] = 15,
) -> list[NotificationOut]:
    rows, _ = await AuditRepository(db).list(tenant.id, limit=50)
    is_admin = role_at_least(membership.role, Role.ADMIN)

    docs_by_id: dict[UUID, Document] = {}
    grants_by_doc: dict[UUID, list[DocumentPermission]] = {}
    if not is_admin:
        doc_ids: list[UUID] = []
        for entry, _ in rows:
            if entry.resource_type == "document" and entry.resource_id:
                try:
                    doc_ids.append(UUID(entry.resource_id))
                except ValueError:
                    continue
        if doc_ids:
            doc_rows = (
                await db.execute(
                    select(Document).where(
                        Document.tenant_id == tenant.id,
                        Document.id.in_(doc_ids),
                    )
                )
            ).scalars().all()
            docs_by_id = {doc.id: doc for doc in doc_rows}
            grant_rows = (
                await db.execute(
                    select(DocumentPermission).where(
                        DocumentPermission.document_id.in_(list(docs_by_id))
                    )
                )
            ).scalars().all()
            for grant in grant_rows:
                grants_by_doc.setdefault(grant.document_id, []).append(grant)

    items: list[NotificationOut] = []
    for entry, actor in rows:
        if entry.action not in _NOTIFICATION_TITLES:
            continue
        if not is_admin:
            if entry.resource_type == "document":
                try:
                    doc_uuid = UUID(entry.resource_id or "")
                except ValueError:
                    continue
                doc = docs_by_id.get(doc_uuid)
                if doc is None:
                    # Deleted/missing restricted documents must not leak to non-admins
                    # unless the caller performed the action themselves.
                    if entry.user_id != user.id:
                        continue
                elif not DocumentService._can_view(
                    membership.role, user.id, doc, grants_by_doc.get(doc.id, [])
                ):
                    continue
            elif entry.user_id != user.id:
                continue
        verb, kind = _NOTIFICATION_TITLES[entry.action]
        target = entry.resource_label or entry.resource_type or ""
        title = f"{target}: {verb.lower()}" if target else verb
        actor_name = actor.name if actor else "System"
        href = "/app/dashboard"
        if (
            entry.resource_type == "document"
            and entry.resource_id
            and entry.action != "DOCUMENT_DELETE"
        ):
            href = f"/app/documents/{entry.resource_id}"
        elif entry.resource_type == "api_key":
            href = "/app/api-keys"
        elif entry.resource_type == "user":
            href = "/app/users"
        elif entry.resource_type == "settings":
            href = "/app/settings/general"
        items.append(
            NotificationOut(
                id=str(entry.id),
                title=title,
                detail=f"By {actor_name}",
                kind=kind,  # type: ignore[arg-type]
                status=entry.status,  # type: ignore[arg-type]
                timestamp=entry.created_at,
                href=href,
            )
        )
        if len(items) >= limit:
            break
    return items
