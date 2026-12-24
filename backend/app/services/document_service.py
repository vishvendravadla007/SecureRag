"""Document service — tenant-scoped CRUD with centralized authorization.

Every query is filtered by ``tenant_id``; a document from another tenant is
indistinguishable from one that does not exist (404).

The upload/ingest paths additionally run the RAG pipeline (extract → chunk →
embed → index). The ``tenant_id`` stamped on every vector is the authenticated
membership's id — never anything sent by the client.
"""

from __future__ import annotations

import asyncio
import logging
import re
import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.core.exceptions import AppError, NotFoundError
from app.core.identifiers import parse_uuid
from app.core.permissions import Role, role_at_least
from app.models import (
    Collection,
    Document,
    DocumentChunk,
    DocumentPermission,
    Membership,
    Tenant,
    User,
)
from app.repositories import AuditRepository, CollectionRepository, DocumentRepository
from app.schemas.audit import AuditEventOut
from app.schemas.document import (
    DocumentCreateIn,
    DocumentOut,
    DocumentPageOut,
    DocumentParagraphOut,
    DocumentPermissionsIn,
    DocumentPermissionsOut,
    DocumentUpdateIn,
)
from app.services.audit_service import AuditService
from app.services.ingestion.pipeline import IngestionPipeline
from app.services.ingestion.processor import (
    file_extension,
    is_supported,
    normalize_file_name,
)
from app.services.ingestion.vector_store import UnconfiguredVectorStore
from app.services.rag import get_lexical_index
from app.services.rag.base import LexicalIndex, VectorStore
from app.services.rele_cache import ReleCacheService
from app.services.storage import Storage, StorageError, build_storage

logger = logging.getLogger("securerag.ingestion")

DEFAULT_PAGE_TITLE = "Untitled"

# classifications that default to "everyone in the tenant" access
ORG_WIDE_CLASSIFICATIONS = {"public", "internal"}


def derive_file_type(name: str, explicit: str | None = None) -> str:
    if explicit:
        return explicit.lower().lstrip(".")[:16] or "txt"
    extension = name.rsplit(".", 1)[-1].lower() if "." in name else ""
    if re.fullmatch(r"[a-z0-9]{1,16}", extension):
        return extension
    return "txt"


class DocumentService:
    """Authorization rules (centralized):

    * OWNER / ADMIN            → full access to every tenant document
    * MANAGER                  → view/edit/delete any tenant document
    * MEMBER / VIEWER          → view documents they created, documents with an
                                 explicit grant (user or role), or org-wide
                                 (public/internal) documents; edit only their own
    """

    def __init__(
        self,
        db: AsyncSession,
        *,
        settings: Settings | None = None,
        vector_store: VectorStore | None = None,
        lexical_index: LexicalIndex | None = None,
        storage: Storage | None = None,
        cache: ReleCacheService | None = None,
    ) -> None:
        self.db = db
        self.repository = DocumentRepository(db)
        self.audit = AuditService(db)
        self.settings = settings or get_settings()
        self.vector_store = vector_store or UnconfiguredVectorStore()
        # derived, never routed: every upload/re-ingest/delete call site gets
        # the lexical index without route changes (factory falls back to the
        # explicit null index only when no session exists)
        self.lexical_index = lexical_index or get_lexical_index(self.settings, db)
        # local by default; S3 is optional and reported on use when incomplete
        self.storage = storage or build_storage(self.settings)
        self.cache = cache

    # ---------------------------------------------------------------- helpers
    async def _permissions(self, document_id: uuid.UUID) -> list[DocumentPermission]:
        result = await self.db.execute(
            select(DocumentPermission).where(DocumentPermission.document_id == document_id)
        )
        return list(result.scalars().all())

    @staticmethod
    def _can_view(
        role: Role,
        user_id: uuid.UUID,
        document: Document,
        grants: list[DocumentPermission],
    ) -> bool:
        # Immediately block viewing/downloading documents marked for deletion.
        if getattr(document, "security_status", None) == "DELETING":
            return False
        # Fail-closed explicit user revocation check takes precedence over all
        # role, org-wide, creator, and admin grants.
        for grant in grants:
            if (
                grant.user_id == user_id
                and getattr(grant, "status", "ACTIVE") == "REVOKED"
            ):
                return False
        if role_at_least(role, Role.ADMIN):
            return True
        if document.created_by == user_id:
            return True
        for grant in grants:
            if getattr(grant, "status", "ACTIVE") != "ACTIVE":
                continue
            if grant.user_id == user_id:
                return True
            if grant.role is not None and grant.role == role.value:
                return True
            if grant.user_id is None and grant.role is None:
                return True
        return False

    @staticmethod
    def _can_edit(role: Role, user_id: uuid.UUID, document: Document) -> bool:
        if not role_at_least(role, Role.MEMBER):
            return False
        if role_at_least(role, Role.MANAGER):
            return True
        return document.created_by == user_id

    def _serialize(
        self,
        document: Document,
        owner: User | None,
        collection: Collection | None,
    ) -> DocumentOut:
        return DocumentOut(
            id=str(document.id),
            name=document.name,
            file_type=document.file_type,
            size_bytes=document.file_size,
            collection_id=str(document.collection_id) if document.collection_id else None,
            collection_name=collection.name if collection else "Unfiled",
            owner=owner.name if owner else "",
            department=(owner.department if owner and owner.department else "General"),
            classification=document.classification,
            status=document.status,
            created_at=document.created_at,
            updated_at=document.updated_at,
            page_count=document.page_count,
            chunk_count=document.chunk_count,
            tags=document.tags or [],
            version_number=getattr(document, "version_number", 1),
            trust_score=getattr(document, "trust_score", 100),
            risk_score=getattr(document, "risk_score", 0),
            security_status=getattr(document, "security_status", "VERIFIED"),
            content_sha256=getattr(document, "content_sha256", None),
        )

    # ----------------------------------------------------------------- queries
    async def list_documents(
        self,
        *,
        tenant: Tenant,
        user: User,
        role: Role,
        filters: dict,
        page: int = 1,
        page_size: int | None = None,
    ) -> tuple[list[DocumentOut], int]:
        visibility = None
        if not role_at_least(role, Role.ADMIN):
            # non-admins only see documents they are allowed to access
            visibility = (user.id, role.value)

        rows, total = await self.repository.list(
            tenant.id,
            visibility=visibility,
            exclude_revoked_for=user.id,
            offset=(page - 1) * (page_size or 50),
            limit=page_size,
            **filters,
        )
        items = [self._serialize(doc, owner, collection) for doc, owner, collection in rows]
        return items, total

    async def get_document(
        self,
        *,
        tenant: Tenant,
        user: User,
        role: Role,
        document_id: uuid.UUID,
    ) -> tuple[Document, User | None, Collection | None, DocumentOut]:
        row = await self.repository.get(tenant.id, document_id)
        if row is None:
            raise NotFoundError("DOCUMENT_NOT_FOUND")
        document, owner, collection = row
        if not self._can_view(role, user.id, document, await self._permissions(document.id)):
            # do not leak existence
            raise NotFoundError("DOCUMENT_NOT_FOUND")
        return document, owner, collection, self._serialize(document, owner, collection)

    async def get_permissions(
        self,
        *,
        tenant: Tenant,
        user: User,
        role: Role,
        document_id: uuid.UUID,
    ) -> DocumentPermissionsOut:
        row = await self.repository.get(tenant.id, document_id)
        if row is None:
            raise NotFoundError("DOCUMENT_NOT_FOUND")
        document, _, _ = row
        grants = await self._permissions(document.id)
        if not self._can_view(role, user.id, document, grants):
            raise NotFoundError("DOCUMENT_NOT_FOUND")

        active_grants = [
            grant for grant in grants if getattr(grant, "status", "ACTIVE") == "ACTIVE"
        ]
        role_targets = [
            Role.from_value(grant.role).value.lower()
            for grant in active_grants
            if grant.role
        ]
        user_targets = [str(grant.user_id) for grant in active_grants if grant.user_id]
        if role_targets:
            return DocumentPermissionsOut(
                id=str(document.id), scope="roles", targets=role_targets
            )
        if user_targets:
            return DocumentPermissionsOut(
                id=str(document.id), scope="users", targets=user_targets
            )
        if any(grant.user_id is None and grant.role is None for grant in active_grants):
            # "everyone" and "members" share the same tenant-wide grant model
            return DocumentPermissionsOut(id=str(document.id), scope="members", targets=[])
        return DocumentPermissionsOut(id=str(document.id), scope="users", targets=[])

    async def download_document(
        self,
        *,
        tenant: Tenant,
        user: User,
        role: Role,
        document_id: uuid.UUID,
        ip_address: str | None,
        user_agent: str | None,
    ) -> tuple[Document, bytes]:
        row = await self.repository.get(tenant.id, document_id)
        if row is None:
            raise NotFoundError("DOCUMENT_NOT_FOUND")
        document, _, _ = row
        if not self._can_view(role, user.id, document, await self._permissions(document.id)):
            raise NotFoundError("DOCUMENT_NOT_FOUND")
        if not document.storage_path:
            raise AppError(
                "DOCUMENT_CONTENT_UNAVAILABLE",
                "No file content is stored for this document.",
                status_code=404,
            )

        content = await self.storage.read(document.storage_path)
        await self.audit.log(
            user=user,
            tenant=tenant,
            action="DOCUMENT_DOWNLOAD",
            resource_type="document",
            resource_id=document.id,
            resource_label=document.name,
            ip_address=ip_address,
            user_agent=user_agent,
            metadata={"size_bytes": len(content)},
        )
        await self.db.commit()
        return document, content

    # ---------------------------------------------------------------- commands
    async def create_document(
        self,
        *,
        tenant: Tenant,
        user: User,
        payload: DocumentCreateIn,
        ip_address: str | None,
        user_agent: str | None,
    ) -> DocumentOut:
        collection = await CollectionRepository(self.db).get(
            tenant.id, parse_uuid(payload.collection_id, field="collectionId")
        )
        if collection is None:
            raise NotFoundError("COLLECTION_NOT_FOUND")

        file_type = derive_file_type(payload.name, payload.file_type)
        document = Document(
            tenant_id=tenant.id,
            collection_id=collection.id,
            name=payload.name,
            file_name=payload.name,
            file_type=file_type,
            file_size=payload.size_bytes or 0,
            status="processing",
            classification=payload.classification,
            created_by=user.id,
            page_count=payload.page_count or 0,
            chunk_count=0,
            tags=[],
        )
        await self.repository.add(document)

        if payload.classification in ORG_WIDE_CLASSIFICATIONS:
            # global grant: everyone in the tenant may read this document
            self.db.add(
                DocumentPermission(
                    tenant_id=tenant.id,
                    document_id=document.id,
                    granted_by=user.id,
                )
            )

        await self.audit.log(
            user=user,
            tenant=tenant,
            action="DOCUMENT_UPLOAD",
            resource_type="document",
            resource_id=document.id,
            resource_label=document.name,
            ip_address=ip_address,
            user_agent=user_agent,
            metadata={
                "classification": document.classification,
                "collection": collection.name,
                "file_type": file_type,
            },
        )
        await self.db.commit()
        return self._serialize(document, user, collection)

    async def upload_document(
        self,
        *,
        tenant: Tenant,
        user: User,
        collection_id: str,
        classification: str,
        file_name: str,
        content: bytes,
        content_type: str | None = None,
        ip_address: str | None,
        user_agent: str | None,
    ) -> DocumentOut:
        """Create a document from raw file bytes and index it into the vector store."""
        self._validate_content(file_name, content, content_type)

        collection = await CollectionRepository(self.db).get(
            tenant.id, parse_uuid(collection_id, field="collectionId")
        )
        if collection is None:
            raise NotFoundError("COLLECTION_NOT_FOUND")

        # fail fast on provider misconfiguration BEFORE any database write
        pipeline = IngestionPipeline.build(self.settings, self.vector_store, self.lexical_index)

        extension = file_extension(file_name) or "txt"
        document = Document(
            tenant_id=tenant.id,
            collection_id=collection.id,
            name=normalize_file_name(file_name),
            file_name=normalize_file_name(file_name),
            file_type=extension[:16],
            file_size=len(content),
            status="processing",
            classification=classification,
            created_by=user.id,
            page_count=0,
            chunk_count=0,
            tags=[],
        )
        await self.repository.add(document)

        if classification in ORG_WIDE_CLASSIFICATIONS:
            # global grant: everyone in the tenant may read this document
            self.db.add(
                DocumentPermission(
                    tenant_id=tenant.id,
                    document_id=document.id,
                    granted_by=user.id,
                )
            )

        document.storage_path = await self._store_file(
            tenant.id, document, file_name, content, content_type=content_type
        )

        await self.audit.log(
            user=user,
            tenant=tenant,
            action="DOCUMENT_UPLOAD",
            resource_type="document",
            resource_id=document.id,
            resource_label=document.name,
            ip_address=ip_address,
            user_agent=user_agent,
            metadata={
                "classification": document.classification,
                "collection": collection.name,
                "file_type": document.file_type,
                "size_bytes": document.file_size,
            },
        )
        await self.db.commit()

        await self._run_ingestion(
            document=document,
            tenant=tenant,
            user=user,
            pipeline=pipeline,
            file_name=document.file_name,
            content=content,
            content_type=content_type,
            ip_address=ip_address,
            user_agent=user_agent,
        )
        if document.status == "failed":
            # failure rolled the session back: collection was loaded before
            # that rollback and async sessions cannot lazy-load expired
            # attributes (document/user were refreshed inside _run_ingestion)
            await self.db.refresh(collection)
        return self._serialize(document, user, collection)

    async def reingest_document(
        self,
        *,
        tenant: Tenant,
        user: User,
        role: Role,
        document_id: uuid.UUID,
        file_name: str,
        content: bytes,
        content_type: str | None = None,
        ip_address: str | None,
        user_agent: str | None,
    ) -> DocumentOut:
        """Attach content to an existing (metadata-first) document and index it."""
        self._validate_content(file_name, content, content_type)

        row = await self.repository.get(tenant.id, document_id)
        if row is None:
            raise NotFoundError("DOCUMENT_NOT_FOUND")
        document, owner, collection = row
        if not self._can_view(role, user.id, document, await self._permissions(document.id)):
            raise NotFoundError("DOCUMENT_NOT_FOUND")  # never leak existence
        if not self._can_edit(role, user.id, document):
            raise AppError("FORBIDDEN", "You cannot modify this document.", status_code=403)

        pipeline = IngestionPipeline.build(self.settings, self.vector_store, self.lexical_index)

        document.file_name = normalize_file_name(file_name)
        document.file_type = (file_extension(file_name) or "txt")[:16]
        document.file_size = len(content)
        document.status = "processing"
        document.storage_path = await self._store_file(
            tenant.id, document, file_name, content, content_type=content_type
        )

        await self.audit.log(
            user=user,
            tenant=tenant,
            action="DOCUMENT_UPDATE",
            resource_type="document",
            resource_id=document.id,
            resource_label=document.name,
            ip_address=ip_address,
            user_agent=user_agent,
            metadata={"content": document.file_name, "size_bytes": document.file_size},
        )
        await self.db.commit()

        await self._run_ingestion(
            document=document,
            tenant=tenant,
            user=user,
            pipeline=pipeline,
            file_name=document.file_name,
            content=content,
            content_type=content_type,
            ip_address=ip_address,
            user_agent=user_agent,
        )
        if document.status == "failed":
            # failure rolled the session back: refresh instances loaded
            # before it (document/user were refreshed inside _run_ingestion)
            if collection is not None:
                await self.db.refresh(collection)
            if owner is not None:
                await self.db.refresh(owner)
        return self._serialize(document, owner, collection)

    # -------------------------------------------------------------- ingestion
    def _validate_content(
        self, file_name: str, content: bytes, content_type: str | None
    ) -> None:
        if not is_supported(file_name, content_type):
            raise AppError(
                "UNSUPPORTED_FILE_TYPE",
                f"'{normalize_file_name(file_name)}' is not a supported format. "
                "Supported: PDF, DOCX, TXT, MD, CSV, JSON.",
            )
        if not content:
            raise AppError("EMPTY_DOCUMENT", "The uploaded file is empty.")
        if len(content) > self.settings.max_upload_bytes:
            raise AppError(
                "FILE_TOO_LARGE",
                f"The file exceeds the {self.settings.max_upload_bytes}-byte upload limit.",
            )

    async def _run_ingestion(
        self,
        *,
        document: Document,
        tenant: Tenant,
        user: User,
        pipeline: IngestionPipeline,
        file_name: str,
        content: bytes,
        content_type: str | None = None,
        ip_address: str | None,
        user_agent: str | None,
    ) -> None:
        """processing → ready (success) or processing → failed (any error)."""
        from app.services.kbpde_service import KbpdeService

        kbpde = KbpdeService(
            self.db,
            settings=self.settings,
            vector_store=self.vector_store,
            lexical_index=self.lexical_index,
            storage=self.storage,
        )

        async def _pre_index_hook(chunks, vectors, payloads) -> bool:
            return await kbpde.analyze_during_ingestion(
                document=document,
                tenant=tenant,
                user=user,
                file_name=file_name,
                content=content,
                content_type=content_type,
                chunks=chunks,
                vectors=vectors,
                payloads=payloads,
                ip_address=ip_address,
                user_agent=user_agent,
            )

        try:
            # Note: asyncio.wait_for returns INGESTION_TIMEOUT promptly, though
            # an already-running asyncio.to_thread parser cannot be force-killed
            # in-process (full hard kill requires a separate subprocess).
            timeout_seconds = float(self.settings.ingestion_timeout_seconds)
            result = await asyncio.wait_for(
                pipeline.ingest(
                    tenant_id=str(tenant.id),
                    document_id=str(document.id),
                    collection_id=str(document.collection_id) if document.collection_id else None,
                    file_name=file_name,
                    content=content,
                    document_meta={
                        "name": document.name,
                        "classification": document.classification,
                        "created_by": str(document.created_by) if document.created_by else None,
                        "access": await self._access_scope(document),
                    },
                    pre_index_hook=_pre_index_hook,
                ),
                timeout=max(5.0, timeout_seconds),
            )
        except TimeoutError:
            await self._mark_ingestion_failed(
                document=document,
                tenant=tenant,
                user=user,
                exc=AppError(
                    "INGESTION_TIMEOUT",
                    "Document processing timed out before indexing completed.",
                    status_code=504,
                ),
                ip_address=ip_address,
                user_agent=user_agent,
                log_prefix="Ingestion timed out",
            )
            return
        except Exception as exc:  # noqa: BLE001 - failure must never leave a fake "ready"
            await self._mark_ingestion_failed(
                document=document,
                tenant=tenant,
                user=user,
                exc=exc,
                ip_address=ip_address,
                user_agent=user_agent,
                log_prefix="Ingestion failed",
            )
            return

        document.status = "ready"
        document.page_count = result.page_count
        document.chunk_count = result.chunk_count
        await self.audit.log(
            user=user,
            tenant=tenant,
            action="DOCUMENT_INDEXED",
            resource_type="document",
            resource_id=document.id,
            resource_label=document.name,
            ip_address=ip_address,
            user_agent=user_agent,
            metadata={"chunks": result.chunk_count, "pages": result.page_count},
        )
        await self.db.commit()
        if self.cache is not None:
            await self.cache.invalidate_document(
                tenant_id=str(tenant.id),
                document_id=str(document.id),
            )
            await self.cache.invalidate_tenant(tenant_id=str(tenant.id))

    async def _mark_ingestion_failed(
        self,
        *,
        document: Document,
        tenant: Tenant,
        user: User,
        exc: Exception,
        ip_address: str | None,
        user_agent: str | None,
        log_prefix: str = "Ingestion failed",
    ) -> None:
        """Roll back staged ingestion writes, purge stale lexical rows, and record failure."""
        await self.db.rollback()
        reason = self._safe_reason(exc)
        await self.db.refresh(document)
        await self.db.refresh(user)
        await self.db.refresh(tenant)
        await self.lexical_index.delete_document(
            tenant_id=str(tenant.id), document_id=str(document.id)
        )
        document.status = "failed"
        await self.audit.log(
            user=user,
            tenant=tenant,
            action="INGESTION_FAILED",
            resource_type="document",
            resource_id=document.id,
            resource_label=document.name,
            status="failure",
            ip_address=ip_address,
            user_agent=user_agent,
            metadata={"error": reason},
        )
        await self.db.commit()
        logger.warning("%s for document %s: %s", log_prefix, document.id, reason)

    async def _access_scope(self, document: Document) -> str:
        """Payload metadata for retrieval-time authorization (advisory)."""
        grants = await self._permissions(document.id)
        if any(grant.user_id is None and grant.role is None for grant in grants):
            return "everyone"
        return "restricted"

    async def _store_file(
        self,
        tenant_id: uuid.UUID,
        document: Document,
        file_name: str,
        content: bytes,
        *,
        content_type: str | None = None,
    ) -> str | None:
        """Persist raw bytes under a server-generated tenant-scoped key.

        Operational storage failures are non-fatal (the document can still be
        ingested from the bytes in hand) but configuration errors propagate so
        an incompletely configured backend fails the upload cleanly.
        """
        try:
            return await self.storage.save(
                tenant_id=tenant_id,
                document_id=document.id,
                file_name=file_name,
                content=content,
                content_type=content_type,
            )
        except StorageError:
            logger.warning("Could not persist upload for document %s", document.id)
            return None

    def _safe_reason(self, exc: Exception) -> str:
        """Short, secret-free failure reason for the audit trail."""
        reason = str(exc) or type(exc).__name__
        reason = re.sub(r"\s+", " ", reason)[:300]
        api_key = self.settings.qdrant_api_key
        if api_key and api_key in reason:
            reason = reason.replace(api_key, "***")
        return reason

    async def _remove_stored_file(self, document: Document) -> None:
        if not document.storage_path:
            return
        try:
            await self.storage.delete(document.storage_path)
        except StorageError:
            logger.warning("Could not remove stored file for document %s", document.id)

    async def update_document(
        self,
        *,
        tenant: Tenant,
        user: User,
        role: Role,
        document_id: uuid.UUID,
        payload: DocumentUpdateIn,
        ip_address: str | None,
        user_agent: str | None,
    ) -> DocumentOut:
        row = await self.repository.get(tenant.id, document_id)
        if row is None:
            raise NotFoundError("DOCUMENT_NOT_FOUND")
        document, owner, collection = row

        if not self._can_view(role, user.id, document, await self._permissions(document.id)):
            raise NotFoundError("DOCUMENT_NOT_FOUND")
        if not self._can_edit(role, user.id, document):
            raise AppError("FORBIDDEN", "You cannot modify this document.", status_code=403)

        changed: dict[str, str] = {}
        if payload.name is not None and payload.name != document.name:
            changed["name"] = f"{document.name} -> {payload.name}"
            document.name = payload.name
            document.file_name = payload.name
        if payload.classification is not None:
            changed["classification"] = payload.classification
            document.classification = payload.classification
        if payload.status is not None:
            changed["status"] = payload.status
            document.status = payload.status
        if payload.collection_id is not None:
            target = await CollectionRepository(self.db).get(
                tenant.id, parse_uuid(payload.collection_id, field="collectionId")
            )
            if target is None:
                raise NotFoundError("COLLECTION_NOT_FOUND")
            changed["collection"] = target.name
            document.collection_id = target.id
            collection = target
            from sqlalchemy import update as sql_update

            await self.vector_store.set_document_collection(
                tenant_id=str(tenant.id),
                document_id=str(document.id),
                collection_id=str(target.id),
            )
            await self.db.execute(
                sql_update(DocumentChunk)
                .where(
                    DocumentChunk.tenant_id == tenant.id,
                    DocumentChunk.document_id == document.id,
                )
                .values(collection_id=target.id)
            )

        await self.audit.log(
            user=user,
            tenant=tenant,
            action="DOCUMENT_UPDATE",
            resource_type="document",
            resource_id=document.id,
            resource_label=document.name,
            ip_address=ip_address,
            user_agent=user_agent,
            metadata=changed,
        )
        await self.db.commit()
        if self.cache is not None:
            await self.cache.invalidate_document(
                tenant_id=str(document.tenant_id),
                document_id=str(document.id),
            )
            await self.cache.invalidate_tenant(tenant_id=str(document.tenant_id))
        return self._serialize(document, owner, collection)

    async def delete_document(
        self,
        *,
        tenant: Tenant,
        user: User,
        role: Role,
        document_id: uuid.UUID,
        ip_address: str | None,
        user_agent: str | None,
    ) -> None:
        from app.services.ddve_service import DeletionCoordinator

        coord = DeletionCoordinator(
            self.db,
            settings=self.settings,
            vector_store=self.vector_store,
            lexical_index=self.lexical_index,
            storage=self.storage,
            cache=self.cache,
        )
        job = await coord.request_deletion(
            tenant=tenant,
            user=user,
            role=role,
            document_id=document_id,
            ip_address=ip_address,
            user_agent=user_agent,
        )
        await coord.execute_and_verify_job(job.id)

    async def update_permissions(
        self,
        *,
        tenant: Tenant,
        user: User,
        role: Role,
        document_id: uuid.UUID,
        payload: DocumentPermissionsIn,
        ip_address: str | None,
        user_agent: str | None,
    ) -> DocumentPermissionsOut:
        row = await self.repository.get(tenant.id, document_id)
        if row is None:
            raise NotFoundError("DOCUMENT_NOT_FOUND")
        document, _, _ = row

        if not self._can_view(role, user.id, document, await self._permissions(document.id)):
            raise NotFoundError("DOCUMENT_NOT_FOUND")
        if not role_at_least(role, Role.MANAGER):
            raise AppError(
                "INSUFFICIENT_ROLE",
                "Managing document permissions requires the MANAGER role or higher.",
                status_code=403,
            )

        targets = payload.targets
        normalized_roles: list[str] = []
        parsed_users: set[uuid.UUID] = set()
        if payload.scope == "roles":
            normalized_roles = [Role.from_value(target).value for target in targets]
        elif payload.scope == "users":
            if targets:
                parsed_users = {
                    parse_uuid(target, field="targets") for target in targets
                }
                members = await self._member_ids(tenant.id)
                if not parsed_users.issubset(members):
                    raise AppError(
                        "VALIDATION_ERROR",
                        "All targets must be members of this organization.",
                        status_code=422,
                    )

        # Replace existing active grants; keep revoked tombstones unless the user
        # is explicitly re-granted via scope="users".
        existing = await self._permissions(document.id)
        revoked_by_user: dict[uuid.UUID, DocumentPermission] = {}
        for grant in existing:
            if grant.user_id is not None and getattr(grant, "status", "ACTIVE") == "REVOKED":
                revoked_by_user[grant.user_id] = grant
            else:
                await self.db.delete(grant)
        await self.db.flush()

        if payload.scope in {"everyone", "members"}:
            self.db.add(
                DocumentPermission(
                    tenant_id=tenant.id,
                    document_id=document.id,
                    granted_by=user.id,
                )
            )
        elif payload.scope == "roles":
            for normalized in normalized_roles:
                self.db.add(
                    DocumentPermission(
                        tenant_id=tenant.id,
                        document_id=document.id,
                        role=normalized,
                        granted_by=user.id,
                    )
                )
        else:  # users
            for target in parsed_users:
                revoked_row = revoked_by_user.get(target)
                if revoked_row is not None:
                    revoked_row.tenant_id = tenant.id
                    revoked_row.status = "ACTIVE"
                    revoked_row.revoked_at = None
                    revoked_row.revoked_by = None
                    revoked_row.revocation_reason = None
                    revoked_row.granted_by = user.id
                else:
                    self.db.add(
                        DocumentPermission(
                            tenant_id=tenant.id,
                            document_id=document.id,
                            user_id=target,
                            granted_by=user.id,
                        )
                    )

        await self.audit.log(
            user=user,
            tenant=tenant,
            action="PERMISSION_CHANGED",
            resource_type="document",
            resource_id=document.id,
            resource_label=document.name,
            ip_address=ip_address,
            user_agent=user_agent,
            metadata={"scope": payload.scope, "targets": str(len(targets))},
        )
        await self.db.commit()
        if self.cache is not None:
            await self.cache.invalidate_document(
                tenant_id=str(document.tenant_id),
                document_id=str(document.id),
            )
            await self.cache.invalidate_tenant(tenant_id=str(document.tenant_id))
        return DocumentPermissionsOut(id=str(document.id), scope=payload.scope, targets=targets)

    async def document_pages(
        self, *, tenant: Tenant, user: User, role: Role, document_id: uuid.UUID
    ) -> list[DocumentPageOut]:
        """Page preview backed by the text extracted at ingest time.

        The ingestion pipeline stores every chunk with its page number, so an
        ingested document serves its REAL paragraphs here. Authorization runs
        through ``get_document`` first and the chunk query is tenant-scoped —
        the preview can never read outside the caller's tenant. Documents that
        were only created as metadata (no bytes ingested yet) have no extracted
        text and keep the structural placeholder page list.
        """
        document, _, _, _ = await self.get_document(
            tenant=tenant, user=user, role=role, document_id=document_id
        )
        rows = (
            await self.db.execute(
                select(
                    DocumentChunk.page,
                    DocumentChunk.chunk_index,
                    DocumentChunk.chunk_id,
                    DocumentChunk.text,
                )
                .where(
                    DocumentChunk.tenant_id == tenant.id,
                    DocumentChunk.document_id == document.id,
                )
                .order_by(DocumentChunk.page, DocumentChunk.chunk_index)
            )
        ).all()

        grouped: dict[int, list[tuple[str, str]]] = {}
        for page, _chunk_index, chunk_id, text in rows:
            grouped.setdefault(int(page), []).append((str(chunk_id), text))

        if grouped:
            page_numbers = sorted(grouped)
            single = len(page_numbers) == 1
            return [
                DocumentPageOut(
                    page_number=page,
                    title=document.name if single else f"{document.name} — page {page}",
                    paragraphs=[
                        DocumentParagraphOut(id=chunk_id, text=text)
                        for chunk_id, text in grouped[page]
                    ],
                )
                for page in page_numbers
            ]

        # metadata-only document — no extracted text yet, keep the page list
        page_count = max(document.page_count, 1)
        return [
            DocumentPageOut(
                page_number=index,
                title=f"{document.name} — page {index}" if page_count > 1 else document.name,
                paragraphs=[],
            )
            for index in range(1, page_count + 1)
        ]

    async def document_activity(
        self,
        *,
        tenant: Tenant,
        user: User,
        role: Role,
        document_id: uuid.UUID,
        limit: int = 50,
    ) -> list[AuditEventOut]:
        document, _, _, _ = await self.get_document(
            tenant=tenant, user=user, role=role, document_id=document_id
        )
        rows, _ = await AuditRepository(self.db).list(
            tenant.id, resource=str(document.id), limit=limit
        )
        return [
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
            for entry, actor in rows
        ]

    async def _member_ids(self, tenant_id: uuid.UUID) -> set[uuid.UUID]:
        result = await self.db.execute(
            select(Membership.user_id).where(Membership.tenant_id == tenant_id)
        )
        return {row for row in result.scalars()}
