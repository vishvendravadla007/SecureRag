"""Collection service — tenant-scoped CRUD."""

from __future__ import annotations

import uuid

from sqlalchemy import func, select
from sqlalchemy import update as sql_update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AppError, NotFoundError
from app.core.identifiers import parse_uuid
from app.core.permissions import Role, role_at_least
from app.models import Collection, Document, DocumentChunk, Tenant, User
from app.repositories import CollectionRepository, UserRepository
from app.schemas.collection import (
    AssignDocumentsIn,
    CollectionCreateIn,
    CollectionOut,
    CollectionUpdateIn,
)
from app.services.audit_service import AuditService
from app.services.ingestion.vector_store import UnconfiguredVectorStore
from app.services.rag.base import VectorStore


class CollectionService:
    def __init__(
        self, db: AsyncSession, vector_store: VectorStore | None = None
    ) -> None:
        self.db = db
        self.repository = CollectionRepository(db)
        self.audit = AuditService(db)
        self.vector_store = vector_store or UnconfiguredVectorStore()

    def _serialize(
        self,
        collection: Collection,
        owner: str,
        document_count: int,
        stats: tuple[int, int, int, int] = (0, 0, 0, 0),
    ) -> CollectionOut:
        ready, processing, failed, storage_bytes = stats
        return CollectionOut(
            id=str(collection.id),
            name=collection.name,
            description=collection.description,
            document_count=document_count,
            ready_count=ready,
            processing_count=processing,
            failed_count=failed,
            storage_bytes=storage_bytes,
            owner=owner,
            updated_at=collection.updated_at,
            visibility=collection.visibility,  # type: ignore[arg-type]
            color=collection.color,
        )

    async def _collection_stats(
        self, tenant_id: uuid.UUID, collection_id: uuid.UUID | None = None
    ) -> dict[uuid.UUID, tuple[int, int, int, int]]:
        stmt = select(
            Document.collection_id,
            Document.status,
            func.count(Document.id),
            func.coalesce(func.sum(Document.file_size), 0),
        ).where(Document.tenant_id == tenant_id, Document.collection_id.is_not(None))
        if collection_id is not None:
            stmt = stmt.where(Document.collection_id == collection_id)
        stmt = stmt.group_by(Document.collection_id, Document.status)
        rows = (await self.db.execute(stmt)).all()
        acc: dict[uuid.UUID, list[int]] = {}
        for cid, status, cnt, size in rows:
            if cid is None:
                continue
            bucket = acc.setdefault(cid, [0, 0, 0, 0])
            if status == "ready":
                bucket[0] += int(cnt)
            elif status == "processing":
                bucket[1] += int(cnt)
            elif status == "failed":
                bucket[2] += int(cnt)
            bucket[3] += int(size or 0)
        return {k: (v[0], v[1], v[2], v[3]) for k, v in acc.items()}

    async def _owner_names(self, collections: list[Collection]) -> dict[uuid.UUID, str]:
        names: dict[uuid.UUID, str] = {}
        for collection in collections:
            if collection.created_by and collection.created_by not in names:
                user = await UserRepository(self.db).get(collection.created_by)
                names[collection.created_by] = user.name if user else ""
        return names

    async def list_collections(self, *, tenant: Tenant) -> list[CollectionOut]:
        rows = await self.repository.list(tenant.id)
        owners = await self._owner_names([collection for collection, _ in rows])
        stats = await self._collection_stats(tenant.id)
        return [
            self._serialize(
                collection,
                owners.get(collection.created_by, ""),
                count,
                stats.get(collection.id, (0, 0, 0, 0)),
            )
            for collection, count in rows
        ]

    async def get_collection(self, *, tenant: Tenant, collection_id: uuid.UUID) -> Collection:
        collection = await self.repository.get(tenant.id, collection_id)
        if collection is None:
            raise NotFoundError("COLLECTION_NOT_FOUND")
        return collection

    async def get_collection_out(
        self, *, tenant: Tenant, collection_id: uuid.UUID
    ) -> CollectionOut:
        collection = await self.get_collection(tenant=tenant, collection_id=collection_id)
        count = await self.repository.count_documents(collection.id)
        stats = await self._collection_stats(tenant.id, collection.id)
        owner = ""
        if collection.created_by:
            creator = await UserRepository(self.db).get(collection.created_by)
            owner = creator.name if creator else ""
        return self._serialize(
            collection, owner, count, stats.get(collection.id, (0, 0, 0, 0))
        )

    async def create_collection(
        self,
        *,
        tenant: Tenant,
        user: User,
        payload: CollectionCreateIn,
        ip_address: str | None,
        user_agent: str | None,
    ) -> CollectionOut:
        collection = Collection(
            tenant_id=tenant.id,
            name=payload.name,
            description=payload.description,
            visibility=payload.visibility,
            color=payload.color or "#6366f1",
            created_by=user.id,
        )
        await self.repository.add(collection)
        await self.audit.log(
            user=user,
            tenant=tenant,
            action="COLLECTION_CREATE",
            resource_type="collection",
            resource_id=collection.id,
            resource_label=collection.name,
            ip_address=ip_address,
            user_agent=user_agent,
            metadata={"visibility": collection.visibility},
        )
        await self.db.commit()
        return self._serialize(collection, user.name, 0)

    async def update_collection(
        self,
        *,
        tenant: Tenant,
        user: User,
        role: Role,
        collection_id: uuid.UUID,
        payload: CollectionUpdateIn,
        ip_address: str | None,
        user_agent: str | None,
    ) -> CollectionOut:
        if not role_at_least(role, Role.MANAGER):
            raise AppError(
                "INSUFFICIENT_ROLE",
                "Updating collections requires the MANAGER role or higher.",
                status_code=403,
            )
        collection = await self.get_collection(tenant=tenant, collection_id=collection_id)

        changed: dict[str, str] = {}
        if payload.name is not None and payload.name != collection.name:
            changed["name"] = f"{collection.name} -> {payload.name}"
            collection.name = payload.name
        if payload.description is not None:
            changed["description"] = "updated"
            collection.description = payload.description
        if payload.visibility is not None:
            changed["visibility"] = payload.visibility
            collection.visibility = payload.visibility
        if payload.color is not None:
            collection.color = payload.color

        await self.audit.log(
            user=user,
            tenant=tenant,
            action="COLLECTION_UPDATE",
            resource_type="collection",
            resource_id=collection.id,
            resource_label=collection.name,
            ip_address=ip_address,
            user_agent=user_agent,
            metadata=changed,
        )
        await self.db.commit()
        owner = ""
        if collection.created_by:
            creator = await UserRepository(self.db).get(collection.created_by)
            owner = creator.name if creator else ""
        count = await self.repository.count_documents(collection.id)
        stats = await self._collection_stats(tenant.id, collection.id)
        return self._serialize(
            collection, owner, count, stats.get(collection.id, (0, 0, 0, 0))
        )

    async def assign_documents(
        self,
        *,
        tenant: Tenant,
        user: User,
        role: Role,
        collection_id: uuid.UUID,
        payload: AssignDocumentsIn,
        ip_address: str | None,
        user_agent: str | None,
    ) -> CollectionOut:
        if not role_at_least(role, Role.MANAGER):
            raise AppError(
                "INSUFFICIENT_ROLE",
                "Assigning documents to a collection requires the MANAGER role or higher.",
                status_code=403,
            )
        collection = await self.get_collection(tenant=tenant, collection_id=collection_id)
        doc_uuids = [parse_uuid(doc_id, field="documentIds") for doc_id in payload.document_ids]
        docs = (
            await self.db.execute(
                select(Document).where(
                    Document.tenant_id == tenant.id,
                    Document.id.in_(doc_uuids),
                )
            )
        ).scalars().all()
        if len(docs) != len(set(doc_uuids)):
            raise NotFoundError("DOCUMENT_NOT_FOUND")

        for doc in docs:
            doc.collection_id = collection.id
            await self.vector_store.set_document_collection(
                tenant_id=str(tenant.id),
                document_id=str(doc.id),
                collection_id=str(collection.id),
            )
            await self.db.execute(
                sql_update(DocumentChunk)
                .where(
                    DocumentChunk.tenant_id == tenant.id,
                    DocumentChunk.document_id == doc.id,
                )
                .values(collection_id=collection.id)
            )
            await self.audit.log(
                user=user,
                tenant=tenant,
                action="DOCUMENT_UPDATE",
                resource_type="document",
                resource_id=doc.id,
                resource_label=doc.name,
                ip_address=ip_address,
                user_agent=user_agent,
                metadata={"collection": collection.name},
            )
        await self.db.commit()
        return await self.get_collection_out(tenant=tenant, collection_id=collection.id)

    async def delete_collection(
        self,
        *,
        tenant: Tenant,
        user: User,
        role: Role,
        collection_id: uuid.UUID,
        ip_address: str | None,
        user_agent: str | None,
    ) -> None:
        if not role_at_least(role, Role.MANAGER):
            raise AppError(
                "INSUFFICIENT_ROLE",
                "Deleting collections requires the MANAGER role or higher.",
                status_code=403,
            )
        collection = await self.get_collection(tenant=tenant, collection_id=collection_id)
        doc_ids = list(
            (
                await self.db.execute(
                    select(Document.id).where(
                        Document.tenant_id == tenant.id,
                        Document.collection_id == collection.id,
                    )
                )
            ).scalars()
        )
        document_count = len(doc_ids)
        for doc_id in doc_ids:
            await self.vector_store.set_document_collection(
                tenant_id=str(tenant.id),
                document_id=str(doc_id),
                collection_id=None,
            )
        if doc_ids:
            await self.db.execute(
                sql_update(DocumentChunk)
                .where(
                    DocumentChunk.tenant_id == tenant.id,
                    DocumentChunk.document_id.in_(doc_ids),
                )
                .values(collection_id=None)
            )
        await self.audit.log(
            user=user,
            tenant=tenant,
            action="COLLECTION_DELETE",
            resource_type="collection",
            resource_id=collection.id,
            resource_label=collection.name,
            ip_address=ip_address,
            user_agent=user_agent,
            metadata={"documents": str(document_count)},
        )
        # documents survive; the FK sets their collection_id to NULL
        await self.repository.delete(collection)
        await self.db.commit()
