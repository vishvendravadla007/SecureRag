import { USE_MOCKS, request } from "./client";
import type {
  CleveOverview,
  DeletionJobRecord,
  DeletionOverview,
  IsolationOverview,
  IsolationSelfCheckResult,
} from "@/lib/types";

export async function getCleveOverview(): Promise<CleveOverview> {
  if (USE_MOCKS) {
    return {
      totalClaims: 0,
      supportedClaims: 0,
      partiallySupportedClaims: 0,
      insufficientClaims: 0,
      contradictedClaims: 0,
      conflictingClaims: 0,
      notVerifiableClaims: 0,
      recentClaims: [],
    };
  }
  return request<CleveOverview>("/security/claims/overview");
}

export async function getDeletionOverview(): Promise<DeletionOverview> {
  if (USE_MOCKS) {
    return {
      totalJobs: 0,
      verifiedDeleted: 0,
      pendingOrInProgress: 0,
      partiallyCompleted: 0,
      failed: 0,
      jobs: [],
    };
  }
  return request<DeletionOverview>("/security/deletions/overview");
}

export async function retryDeletionJob(jobId: string): Promise<DeletionJobRecord> {
  return request<DeletionJobRecord>(`/security/deletions/jobs/${jobId}/retry`, {
    method: "POST",
  });
}

export async function getIsolationOverview(
  scope: "tenant" | "global" = "tenant",
): Promise<IsolationOverview> {
  if (USE_MOCKS) {
    return {
      scopeApplied: scope,
      isPlatformAdmin: false,
      totalEvents: 0,
      blockedCount: 0,
      alertCount: 0,
      highOrCriticalCount: 0,
      eventsLast24h: 0,
      activeAlerts: [],
      events: [],
    };
  }
  return request<IsolationOverview>(`/security/isolation/overview?scope=${scope}`);
}

export async function runIsolationSelfCheck(): Promise<IsolationSelfCheckResult> {
  return request<IsolationSelfCheckResult>("/security/isolation/self-check", {
    method: "POST",
  });
}
