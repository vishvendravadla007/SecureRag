import { USE_MOCKS, request, requestBlob, uploadRequest } from "./client";
import { documents as mockDocuments, documentPages, fallbackPages } from "@/lib/mock/documents";
import { latency } from "@/lib/mock/utils";
import { isValidUuid } from "@/lib/upload-workflow";
import type {
  AuditEvent,
  Classification,
  DocumentRecord,
  DocumentRevocationsResponse,
  DocumentStatus,
  FileType,
  PermissionLevel,
} from "@/lib/types";

export interface DocumentFilters {
  search?: string;
  collectionId?: string;
  department?: string;
  classification?: Classification | "all";
  fileType?: FileType | "all";
  status?: DocumentStatus | "all";
}

export async function getDocuments(filters: DocumentFilters = {}): Promise<DocumentRecord[]> {
  if (USE_MOCKS) {
    await latency();
    const search = filters.search?.trim().toLowerCase();
    return mockDocuments.filter((doc) => {
      if (search && !doc.name.toLowerCase().includes(search) && !doc.owner.toLowerCase().includes(search)) {
        return false;
      }
      if (filters.collectionId && filters.collectionId !== "all" && doc.collectionId !== filters.collectionId) {
        return false;
      }
      if (filters.department && filters.department !== "all" && doc.department !== filters.department) {
        return false;
      }
      if (filters.classification && filters.classification !== "all" && doc.classification !== filters.classification) {
        return false;
      }
      if (filters.fileType && filters.fileType !== "all" && doc.fileType !== filters.fileType) {
        return false;
      }
      if (filters.status && filters.status !== "all" && doc.status !== filters.status) {
        return false;
      }
      return true;
    });
  }
  const params = new URLSearchParams();
  Object.entries(filters).forEach(([key, value]) => {
    if (value && value !== "all") params.set(key, String(value));
  });
  return request<DocumentRecord[]>(`/documents?${params.toString()}`);
}

export async function getDocument(id: string): Promise<DocumentRecord> {
  if (USE_MOCKS) {
    await latency(250, 550);
    const doc = mockDocuments.find((item) => item.id === id);
    if (!doc) throw new Error("Document not found");
    return doc;
  }
  return request<DocumentRecord>(`/documents/${id}`);
}

export async function getDocumentPages(id: string) {
  if (USE_MOCKS) {
    await latency(300, 600);
    const doc = mockDocuments.find((item) => item.id === id);
    if (!doc) throw new Error("Document not found");
    return documentPages[id] ?? fallbackPages(doc.name);
  }
  return request<Awaited<ReturnType<typeof fallbackPages>>>(`/documents/${id}/pages`);
}

function mockCreateDocument(
  name: string,
  collectionId: string,
  classification: Classification,
): DocumentRecord {
  const collection = mockDocuments.find((doc) => doc.collectionId === collectionId);
  const extension = name.split(".").pop()?.toLowerCase() as FileType;
  const created: DocumentRecord = {
    id: `doc_${Math.random().toString(36).slice(2, 9)}`,
    name,
    fileType: extension,
    sizeBytes: Math.round(400_000 + Math.random() * 6_000_000),
    collectionId,
    collectionName: collection?.collectionName ?? "Unfiled",
    owner: "Vishvendra Vadla",
    department: "Executive",
    classification,
    status: "processing",
    createdAt: new Date().toISOString(),
    updatedAt: new Date().toISOString(),
    pageCount: Math.round(4 + Math.random() * 60),
    chunkCount: 0,
    tags: [],
  };
  mockDocuments.unshift(created);
  return created;
}

export async function uploadDocument(input: {
  name: string;
  collectionId: string;
  classification: Classification;
}): Promise<DocumentRecord> {
  if (USE_MOCKS) {
    await latency(900, 1600);
    return mockCreateDocument(input.name, input.collectionId, input.classification);
  }
  return request<DocumentRecord>("/documents", { method: "POST", body: input });
}

export interface UploadDocumentFileInput {
  file: File;
  collectionId: string;
  classification: Classification;
  onProgress?: (fraction: number) => void;
  signal?: AbortSignal;
}

/**
 * Uploads real file bytes to `POST /documents/upload` (multipart), where the
 * backend validates, stores, extracts, chunks, embeds and indexes the file
 * before responding with the finished document. Failures reject with the
 * server's own error message — nothing is fabricated client-side.
 */
export async function uploadDocumentFile(
  input: UploadDocumentFileInput,
): Promise<DocumentRecord> {
  const { file, collectionId, classification, onProgress, signal } = input;

  if (USE_MOCKS) {
    // demo mode: simulate upload progress, then fabricate a document record
    const steps = 8;
    for (let step = 1; step <= steps; step += 1) {
      await latency(80, 170);
      if (signal?.aborted) throw new DOMException("Aborted", "AbortError");
      onProgress?.(step / steps);
    }
    await latency(500, 1000); // "indexing"
    return mockCreateDocument(file.name, collectionId, classification);
  }

  if (!isValidUuid(collectionId)) {
    throw new Error("Select a valid collection before uploading.");
  }

  const formData = new FormData();
  formData.append("file", file, file.name);
  formData.append("collection_id", collectionId);
  formData.append("classification", classification);

  return uploadRequest<DocumentRecord>("/documents/upload", formData, { onProgress, signal });
}

export async function updateDocument(
  id: string,
  patch: Partial<Pick<DocumentRecord, "collectionId" | "classification" | "status" | "name">>,
): Promise<DocumentRecord> {
  if (USE_MOCKS) {
    await latency(300, 650);
    const doc = mockDocuments.find((item) => item.id === id);
    if (!doc) throw new Error("Document not found");
    Object.assign(doc, patch, { updatedAt: new Date().toISOString() });
    return { ...doc };
  }
  return request<DocumentRecord>(`/documents/${id}`, { method: "PATCH", body: patch });
}

export async function deleteDocument(id: string): Promise<void> {
  if (USE_MOCKS) {
    await latency(250, 500);
    const index = mockDocuments.findIndex((item) => item.id === id);
    if (index >= 0) mockDocuments.splice(index, 1);
    return;
  }
  await request(`/documents/${id}`, { method: "DELETE" });
}

export async function updateDocumentPermissions(
  id: string,
  scope: "everyone" | "members" | "roles" | "users",
  targets: string[],
): Promise<{ id: string; scope: string; targets: string[] }> {
  if (USE_MOCKS) {
    await latency(400, 800);
    return { id, scope, targets };
  }
  return request(`/documents/${id}/permissions`, { method: "PUT", body: { scope, targets } });
}

export interface DocumentPermissionPolicy {
  id: string;
  scope: "everyone" | "members" | "roles" | "users";
  targets: string[];
}

export async function getDocumentPermissions(id: string): Promise<DocumentPermissionPolicy> {
  if (USE_MOCKS) {
    await latency(250, 500);
    return { id, scope: "members", targets: [] };
  }
  return request<DocumentPermissionPolicy>(`/documents/${id}/permissions`);
}

export async function getDocumentRevocations(
  id: string,
): Promise<DocumentRevocationsResponse> {
  if (USE_MOCKS) {
    await latency(150, 300);
    return { documentId: id, entries: [], events: [] };
  }
  return request<DocumentRevocationsResponse>(`/documents/${id}/revocations`);
}

export async function revokeDocumentAccess(
  id: string,
  input: { userId: string; reason?: string },
) {
  if (USE_MOCKS) {
    await latency(250, 450);
    return { documentId: id, userId: input.userId, permissionStatus: "REVOKED" as const };
  }
  return request<{
    documentId: string;
    userId: string;
    permissionStatus: "REVOKED";
    idempotent: boolean;
  }>(`/documents/${id}/revoke-access`, {
    method: "POST",
    body: { userId: input.userId, reason: input.reason },
  });
}

export async function grantDocumentAccess(
  id: string,
  input: { userId: string; permissionLevel?: PermissionLevel },
) {
  if (USE_MOCKS) {
    await latency(250, 450);
    return { documentId: id, userId: input.userId, permissionStatus: "ACTIVE" as const };
  }
  return request<{
    documentId: string;
    userId: string;
    permissionLevel: PermissionLevel;
    permissionStatus: "ACTIVE";
  }>(`/documents/${id}/grant-access`, {
    method: "POST",
    body: {
      userId: input.userId,
      permissionLevel: input.permissionLevel ?? "READ",
    },
  });
}

/**
 * Fetch the stored bytes through the authenticated API. The backend checks
 * tenant scope and document visibility before streaming, and records an audit
 * event. Metadata-only documents (no uploaded file) correctly reject with a
 * 404 instead of producing a placeholder file.
 */
export async function downloadDocument(id: string): Promise<Blob> {
  if (USE_MOCKS) {
    await latency(300, 600);
    const doc = mockDocuments.find((item) => item.id === id);
    if (!doc) throw new Error("Document not found");
    return new Blob([`${doc.name}\n\nDemo mode: no stored file bytes are available.`], {
      type: "text/plain",
    });
  }
  return requestBlob(`/documents/${id}/download`);
}

export async function getDocumentActivity(id: string): Promise<AuditEvent[]> {
  if (USE_MOCKS) {
    await latency(200, 400);
    return [];
  }
  return request<AuditEvent[]>(`/documents/${id}/activity`);
}

export async function reingestDocumentFile(
  id: string,
  file: File,
  onProgress?: (fraction: number) => void,
): Promise<DocumentRecord> {
  if (USE_MOCKS) {
    await latency(500, 900);
    const doc = mockDocuments.find((item) => item.id === id);
    if (!doc) throw new Error("Document not found");
    return { ...doc, status: "ready", updatedAt: new Date().toISOString() };
  }
  const formData = new FormData();
  formData.append("file", file, file.name);
  return uploadRequest<DocumentRecord>(`/documents/${id}/content`, formData, { onProgress });
}
