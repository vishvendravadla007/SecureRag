import { USE_MOCKS, request } from "./client";
import type {
  AdminReviewAction,
  DocumentSecurityDetail,
  KbSecurityOverview,
  KnowledgeConflictRecord,
  SecurityAssessmentSummary,
} from "@/lib/types";

export async function getKbSecurityOverview(): Promise<KbSecurityOverview> {
  if (USE_MOCKS) {
    return {
      totalDocumentsAnalyzed: 0,
      verifiedDocuments: 0,
      suspiciousDocuments: 0,
      quarantinedDocuments: 0,
      duplicateDocuments: 0,
      conflictingClaims: 0,
      highRiskChunks: 0,
      pendingReviews: 0,
      assessments: [],
      recentAlerts: [],
      openConflicts: [],
    };
  }
  return request<KbSecurityOverview>("/security/kb/overview");
}

export async function getKbDocumentSecurityDetail(
  documentId: string,
): Promise<DocumentSecurityDetail> {
  return request<DocumentSecurityDetail>(`/security/kb/documents/${documentId}`);
}

export async function reviewKbDocument(
  documentId: string,
  input: { action: AdminReviewAction; note?: string },
): Promise<SecurityAssessmentSummary> {
  return request<SecurityAssessmentSummary>(`/security/kb/documents/${documentId}/review`, {
    method: "POST",
    body: { action: input.action, note: input.note },
  });
}

export async function rescanKbDocument(
  documentId: string,
): Promise<SecurityAssessmentSummary> {
  return request<SecurityAssessmentSummary>(`/security/kb/documents/${documentId}/rescan`, {
    method: "POST",
  });
}

export async function listKbConflicts(): Promise<KnowledgeConflictRecord[]> {
  if (USE_MOCKS) return [];
  return request<KnowledgeConflictRecord[]>("/security/kb/conflicts");
}

export async function resolveKbConflict(
  conflictId: string,
  input: {
    reviewStatus: "RESOLVED" | "DISMISSED_HISTORICAL" | "SUPERSEDED";
    resolutionNote?: string;
  },
): Promise<KnowledgeConflictRecord> {
  return request<KnowledgeConflictRecord>(`/security/kb/conflicts/${conflictId}/resolve`, {
    method: "POST",
    body: input,
  });
}
