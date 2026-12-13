"use client";

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";
import { copyToClipboard } from "@/lib/clipboard";
import {
  getAuditLogs,
  getActivitySeries,
  getApiKeys,
  getDashboardStats,
  getNotifications,
  getUsage,
  createApiKey,
  revokeApiKey,
  rotateApiKey,
  type AuditFilters,
  type UsageWindow,
} from "@/lib/api/analytics";
import {
  assignCollectionDocuments,
  createCollection,
  deleteCollection,
  getCollections,
  getUsers,
  inviteUser,
  removeUser,
  updateCollection,
  updateUserRole,
  updateUserStatus,
} from "@/lib/api/directory";
import {
  deleteDocument,
  downloadDocument,
  getDocument,
  getDocumentActivity,
  getDocumentPages,
  getDocumentPermissions,
  getDocumentRevocations,
  getDocuments,
  grantDocumentAccess,
  reingestDocumentFile,
  revokeDocumentAccess,
  updateDocument,
  updateDocumentPermissions,
  uploadDocument,
  type DocumentFilters,
} from "@/lib/api/documents";
import {
  createConversation,
  deleteConversation,
  getConversation,
  getConversations,
  getMessageLineage,
  revalidateMessage,
  verifyMessageClaims,
} from "@/lib/api/chat";
import {
  getCleveOverview,
  getDeletionOverview,
  getIsolationOverview,
  retryDeletionJob,
  runIsolationSelfCheck,
} from "@/lib/api/security";
import {
  getAISettings,
  getBillingSettings,
  getGeneralSettings,
  getInvoices,
  getNotificationSettings,
  getSecuritySettings,
  saveAISettings,
  saveBillingSettings,
  saveGeneralSettings,
  saveNotificationSettings,
  saveSecuritySettings,
} from "@/lib/api/settings";
import {
  getKbDocumentSecurityDetail,
  getKbSecurityOverview,
  rescanKbDocument,
  resolveKbConflict,
  reviewKbDocument,
} from "@/lib/api/kbpde";
import type { AdminReviewAction, TimeRange } from "@/lib/types";
import { useAuthStore, useUIStore } from "@/stores/ui";

export const queryKeys = {
  documents: (filters: DocumentFilters) => ["documents", filters] as const,
  document: (id: string) => ["document", id] as const,
  documentPages: (id: string) => ["document-pages", id] as const,
  documentPermissions: (id: string) => ["document-permissions", id] as const,
  documentRevocations: (id: string) => ["document-revocations", id] as const,
  documentActivity: (id: string) => ["document-activity", id] as const,
  messageLineage: (id: string) => ["message-lineage", id] as const,
  kbSecurityOverview: ["kb-security", "overview"] as const,
  kbDocumentSecurity: (id: string) => ["kb-security", "document", id] as const,
  cleveOverview: ["security", "cleve", "overview"] as const,
  deletionOverview: ["security", "ddve", "overview"] as const,
  isolationOverview: (scope: "tenant" | "global") =>
    ["security", "ctild", "overview", scope] as const,
  collections: ["collections"] as const,
  users: ["users"] as const,
  conversations: ["conversations"] as const,
  conversation: (id: string) => ["conversation", id] as const,
  dashboard: ["dashboard"] as const,
  notifications: ["notifications"] as const,
  usage: (range: TimeRange, custom?: UsageWindow) =>
    ["usage", range, custom?.from ?? null, custom?.to ?? null] as const,
  activity: (range: TimeRange) => ["activity", range] as const,
  audit: (filters: AuditFilters) => ["audit", filters] as const,
  apiKeys: ["api-keys"] as const,
  settings: {
    general: ["settings", "general"] as const,
    security: ["settings", "security"] as const,
    ai: ["settings", "ai"] as const,
    notifications: ["settings", "notifications"] as const,
    billing: ["settings", "billing"] as const,
  },
  invoices: ["invoices"] as const,
};

/* ---------------------------------- reads --------------------------------- */

export function useDocuments(filters: DocumentFilters = {}) {
  return useQuery({
    queryKey: queryKeys.documents(filters),
    queryFn: () => getDocuments(filters),
  });
}

export function useDocument(id: string) {
  return useQuery({
    queryKey: queryKeys.document(id),
    queryFn: () => getDocument(id),
    enabled: Boolean(id),
  });
}

export function useDocumentPages(id: string, enabled = true) {
  return useQuery({
    queryKey: queryKeys.documentPages(id),
    queryFn: () => getDocumentPages(id),
    enabled: Boolean(id) && enabled,
  });
}

export function useDocumentPermissions(id: string, enabled = true) {
  return useQuery({
    queryKey: queryKeys.documentPermissions(id),
    queryFn: () => getDocumentPermissions(id),
    enabled: Boolean(id) && enabled,
  });
}

export function useDocumentActivity(id: string, enabled = true) {
  return useQuery({
    queryKey: queryKeys.documentActivity(id),
    queryFn: () => getDocumentActivity(id),
    enabled: Boolean(id) && enabled,
  });
}

export function useNotifications() {
  return useQuery({
    queryKey: queryKeys.notifications,
    queryFn: () => getNotifications(15),
    refetchInterval: 60_000,
  });
}

export function useCollections() {
  return useQuery({ queryKey: queryKeys.collections, queryFn: getCollections });
}

export function useUsers() {
  return useQuery({ queryKey: queryKeys.users, queryFn: getUsers });
}

export function useConversations() {
  const orgId = useUIStore((state) => state.activeOrganizationId);
  const userId = useAuthStore((state) => state.user?.id ?? "");
  return useQuery({
    queryKey: [...queryKeys.conversations, orgId, userId] as const,
    queryFn: getConversations,
  });
}

export function useConversation(id: string) {
  const orgId = useUIStore((state) => state.activeOrganizationId);
  const userId = useAuthStore((state) => state.user?.id ?? "");
  return useQuery({
    queryKey: [...queryKeys.conversation(id), orgId, userId] as const,
    queryFn: ({ signal }) => getConversation(id, signal),
    enabled: Boolean(id),
  });
}

export function useDashboard() {
  return useQuery({ queryKey: queryKeys.dashboard, queryFn: getDashboardStats });
}

export function useUsage(range: TimeRange, custom?: UsageWindow) {
  return useQuery({
    queryKey: queryKeys.usage(range, custom),
    queryFn: () => getUsage(range, custom),
  });
}

export function useActivitySeries(range: TimeRange) {
  return useQuery({
    queryKey: queryKeys.activity(range),
    queryFn: () => getActivitySeries(range),
  });
}

export function useAuditLogs(
  filters: AuditFilters,
  options: { enabled?: boolean } = {},
) {
  return useQuery({
    queryKey: queryKeys.audit(filters),
    queryFn: () => getAuditLogs(filters),
    enabled: options.enabled ?? true,
  });
}

export function useApiKeys() {
  return useQuery({ queryKey: queryKeys.apiKeys, queryFn: getApiKeys });
}

export function useGeneralSettings() {
  return useQuery({ queryKey: queryKeys.settings.general, queryFn: getGeneralSettings });
}

export function useSecuritySettings() {
  return useQuery({ queryKey: queryKeys.settings.security, queryFn: getSecuritySettings });
}

export function useAISettings() {
  return useQuery({ queryKey: queryKeys.settings.ai, queryFn: getAISettings });
}

export function useNotificationSettings() {
  return useQuery({
    queryKey: queryKeys.settings.notifications,
    queryFn: getNotificationSettings,
  });
}

export function useBillingSettings() {
  return useQuery({ queryKey: queryKeys.settings.billing, queryFn: getBillingSettings });
}

export function useInvoices() {
  return useQuery({ queryKey: queryKeys.invoices, queryFn: getInvoices });
}

/* -------------------------------- mutations ------------------------------- */

type MutationOptions<TData, TVars> = {
  onSuccess?: (data: TData, variables: TVars) => void;
  onError?: (error: Error) => void;
};

export function useUploadDocument(options?: MutationOptions<Awaited<ReturnType<typeof uploadDocument>>, Parameters<typeof uploadDocument>[0]>) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: uploadDocument,
    ...options,
    onSuccess: (data, vars) => {
      void queryClient.invalidateQueries({ queryKey: ["documents"] });
      void queryClient.invalidateQueries({ queryKey: queryKeys.collections });
      void queryClient.invalidateQueries({ queryKey: queryKeys.dashboard });
      options?.onSuccess?.(data, vars);
    },
  });
}

export function useDeleteDocument(options?: MutationOptions<void, string>) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: deleteDocument,
    ...options,
    onSuccess: (data, vars) => {
      void queryClient.invalidateQueries({ queryKey: ["documents"] });
      void queryClient.invalidateQueries({ queryKey: queryKeys.collections });
      void queryClient.invalidateQueries({ queryKey: queryKeys.dashboard });
      options?.onSuccess?.(data, vars);
    },
  });
}

export function useUpdateDocument(
  options?: MutationOptions<
    Awaited<ReturnType<typeof updateDocument>>,
    Parameters<typeof updateDocument>
  >,
) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: ([id, patch]: [string, Parameters<typeof updateDocument>[1]]) =>
      updateDocument(id, patch),
    ...options,
    onSuccess: (data, vars) => {
      void queryClient.invalidateQueries({ queryKey: ["documents"] });
      void queryClient.invalidateQueries({ queryKey: queryKeys.document(vars[0]) });
      void queryClient.invalidateQueries({ queryKey: queryKeys.documentActivity(vars[0]) });
      void queryClient.invalidateQueries({ queryKey: queryKeys.collections });
      void queryClient.invalidateQueries({ queryKey: queryKeys.dashboard });
      options?.onSuccess?.(data, vars);
    },
  });
}

export function useReingestDocument() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: ({
      id,
      file,
      onProgress,
    }: {
      id: string;
      file: File;
      onProgress?: (fraction: number) => void;
    }) => reingestDocumentFile(id, file, onProgress),
    onSuccess: (_data, vars) => {
      void queryClient.invalidateQueries({ queryKey: ["documents"] });
      void queryClient.invalidateQueries({ queryKey: queryKeys.document(vars.id) });
      void queryClient.invalidateQueries({ queryKey: queryKeys.documentPages(vars.id) });
      void queryClient.invalidateQueries({ queryKey: queryKeys.documentActivity(vars.id) });
      void queryClient.invalidateQueries({ queryKey: queryKeys.collections });
      void queryClient.invalidateQueries({ queryKey: queryKeys.dashboard });
      toast.success("Document re-indexed.");
    },
    onError: (error) => toast.error(error.message || "Re-indexing failed."),
  });
}

export function useUpdateDocumentPermissions() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: ({
      id,
      scope,
      targets,
    }: {
      id: string;
      scope: "everyone" | "members" | "roles" | "users";
      targets: string[];
    }) => updateDocumentPermissions(id, scope, targets),
    onSuccess: (_data, variables) => {
      void queryClient.invalidateQueries({
        queryKey: queryKeys.documentPermissions(variables.id),
      });
      void queryClient.invalidateQueries({
        queryKey: queryKeys.documentRevocations(variables.id),
      });
      void queryClient.invalidateQueries({ queryKey: queryKeys.document(variables.id) });
      toast.success("Document permissions updated.");
    },
    onError: (error) => toast.error(error.message || "Permission update failed."),
  });
}

export function useDocumentRevocations(id: string, enabled = true) {
  return useQuery({
    queryKey: queryKeys.documentRevocations(id),
    queryFn: () => getDocumentRevocations(id),
    enabled: Boolean(id) && enabled,
  });
}

export function useRevokeDocumentAccess() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: ({
      id,
      userId,
      reason,
    }: {
      id: string;
      userId: string;
      reason?: string;
    }) => revokeDocumentAccess(id, { userId, reason }),
    onSuccess: (_data, variables) => {
      void queryClient.invalidateQueries({
        queryKey: queryKeys.documentRevocations(variables.id),
      });
      void queryClient.invalidateQueries({
        queryKey: queryKeys.documentPermissions(variables.id),
      });
      void queryClient.invalidateQueries({
        queryKey: queryKeys.documentActivity(variables.id),
      });
      void queryClient.invalidateQueries({ queryKey: queryKeys.conversations });
      toast.success("User access revoked and outbox sync queued.");
    },
    onError: (error) => toast.error(error.message || "Could not revoke access."),
  });
}

export function useGrantDocumentAccess() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: ({
      id,
      userId,
      permissionLevel,
    }: {
      id: string;
      userId: string;
      permissionLevel?: "READ" | "WRITE" | "ADMIN";
    }) => grantDocumentAccess(id, { userId, permissionLevel }),
    onSuccess: (_data, variables) => {
      void queryClient.invalidateQueries({
        queryKey: queryKeys.documentRevocations(variables.id),
      });
      void queryClient.invalidateQueries({
        queryKey: queryKeys.documentPermissions(variables.id),
      });
      void queryClient.invalidateQueries({
        queryKey: queryKeys.documentActivity(variables.id),
      });
      toast.success("User access granted.");
    },
    onError: (error) => toast.error(error.message || "Could not grant access."),
  });
}

export function useMessageLineage(messageId: string, enabled = false) {
  const orgId = useUIStore((state) => state.activeOrganizationId);
  const userId = useAuthStore((state) => state.user?.id ?? "");
  return useQuery({
    queryKey: [...queryKeys.messageLineage(messageId), orgId, userId] as const,
    queryFn: () => getMessageLineage(messageId),
    enabled: Boolean(messageId) && enabled,
  });
}

export function useRevalidateMessage() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (messageId: string) => revalidateMessage(messageId),
    onSuccess: (data) => {
      void queryClient.invalidateQueries({
        queryKey: queryKeys.messageLineage(data.messageId),
      });
      void queryClient.invalidateQueries({ queryKey: queryKeys.conversations });
      if (data.conversationId) {
        void queryClient.invalidateQueries({
          queryKey: queryKeys.conversation(data.conversationId),
        });
      }
      toast.success("Answer evidence revalidated against current permissions.");
    },
    onError: (error) => toast.error(error.message || "Revalidation failed."),
  });
}

export function useDownloadDocument() {
  return useMutation({
    mutationFn: ({ id }: { id: string; name: string }) => downloadDocument(id),
  });
}

export function useCreateCollection() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: createCollection,
    onSuccess: (data) => {
      void queryClient.invalidateQueries({ queryKey: queryKeys.collections });
      void queryClient.invalidateQueries({ queryKey: queryKeys.dashboard });
      toast.success(`Collection “${data.name}” created.`);
    },
    onError: (error) => toast.error(error.message || "Failed to create collection."),
  });
}

export function useUpdateCollection() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: ({
      id,
      patch,
    }: {
      id: string;
      patch: Parameters<typeof updateCollection>[1];
    }) => updateCollection(id, patch),
    onSuccess: (data) => {
      void queryClient.invalidateQueries({ queryKey: queryKeys.collections });
      void queryClient.invalidateQueries({ queryKey: ["documents"] });
      toast.success(`Collection “${data.name}” updated.`);
    },
    onError: (error) => toast.error(error.message || "Failed to update collection."),
  });
}

export function useDeleteCollection() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: deleteCollection,
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: queryKeys.collections });
      void queryClient.invalidateQueries({ queryKey: ["documents"] });
      void queryClient.invalidateQueries({ queryKey: queryKeys.dashboard });
      toast.success("Collection deleted. Its documents were kept as unfiled.");
    },
    onError: (error) => toast.error(error.message || "Failed to delete collection."),
  });
}

export function useAssignCollectionDocuments() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: ({
      collectionId,
      documentIds,
    }: {
      collectionId: string;
      documentIds: string[];
    }) => assignCollectionDocuments(collectionId, documentIds),
    onSuccess: (data) => {
      void queryClient.invalidateQueries({ queryKey: queryKeys.collections });
      void queryClient.invalidateQueries({ queryKey: ["documents"] });
      toast.success(`Assigned documents to “${data.name}”.`);
    },
    onError: (error) => toast.error(error.message || "Failed to assign documents."),
  });
}

export function useInviteUser(options?: MutationOptions<Awaited<ReturnType<typeof inviteUser>>, Parameters<typeof inviteUser>[0]>) {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: inviteUser,
    ...options,
    onSuccess: (data, vars) => {
      void queryClient.invalidateQueries({ queryKey: queryKeys.users });
      if (data.inviteToken && typeof window !== "undefined") {
        const inviteUrl = `${window.location.origin}/accept-invite?token=${encodeURIComponent(data.inviteToken)}`;
        toast.success(`Invitation created for ${data.email}.`, {
          description: "Share the accept-invite link with your teammate.",
          action: {
            label: "Copy invite link",
            onClick: () => {
              void copyToClipboard(inviteUrl);
            },
          },
        });
      } else {
        toast.success(`Invitation sent to ${data.email}.`);
      }
      options?.onSuccess?.(data, vars);
    },
    onError: (error) => {
      toast.error(error.message || "Failed to send invitation.");
      options?.onError?.(error);
    },
  });
}

export function useUpdateUserRole() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: ({ id, role }: { id: string; role: Parameters<typeof updateUserRole>[1] }) =>
      updateUserRole(id, role),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: queryKeys.users });
      toast.success("Role updated.");
    },
    onError: (error) => toast.error(error.message || "Failed to update role."),
  });
}

export function useUpdateUserStatus() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: ({ id, status }: { id: string; status: Parameters<typeof updateUserStatus>[1] }) =>
      updateUserStatus(id, status),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: queryKeys.users });
      toast.success("User status updated.");
    },
    onError: (error) => toast.error(error.message || "Failed to update user."),
  });
}

export function useRemoveUser() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: removeUser,
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: queryKeys.users });
      toast.success("User removed.");
    },
    onError: (error) => toast.error(error.message || "Failed to remove user."),
  });
}

export function useCreateApiKey() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: createApiKey,
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: queryKeys.apiKeys });
    },
  });
}

export function useRevokeApiKey() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: revokeApiKey,
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: queryKeys.apiKeys });
      toast.success("API key revoked.");
    },
    onError: (error) => toast.error(error.message || "Failed to revoke key."),
  });
}

export function useRotateApiKey() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: rotateApiKey,
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: queryKeys.apiKeys });
      toast.success("API key rotated. Copy the new key now.");
    },
    onError: (error) => toast.error(error.message || "Failed to rotate key."),
  });
}

export function useCreateConversation() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: ({ title, collectionId }: { title: string; collectionId: string | null }) =>
      createConversation(title, collectionId),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: queryKeys.conversations });
    },
  });
}

export function useDeleteConversation() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: deleteConversation,
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: queryKeys.conversations });
      toast.success("Conversation cleared.");
    },
  });
}

export function useSaveGeneralSettings() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: saveGeneralSettings,
    onSuccess: (data) => {
      void queryClient.setQueryData(queryKeys.settings.general, data);
      toast.success("Organization settings saved.");
    },
    onError: (error) => toast.error(error.message || "Failed to save settings."),
  });
}

export function useSaveSecuritySettings() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: saveSecuritySettings,
    onSuccess: (data) => {
      void queryClient.setQueryData(queryKeys.settings.security, data);
      toast.success("Security settings saved.");
    },
    onError: (error) => toast.error(error.message || "Failed to save settings."),
  });
}

export function useSaveAISettings() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: saveAISettings,
    onSuccess: (data) => {
      void queryClient.setQueryData(queryKeys.settings.ai, data);
      toast.success("AI configuration saved.");
    },
    onError: (error) => toast.error(error.message || "Failed to save settings."),
  });
}

export function useSaveNotificationSettings() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: saveNotificationSettings,
    onSuccess: (data) => {
      void queryClient.setQueryData(queryKeys.settings.notifications, data);
      toast.success("Notification settings saved.");
    },
    onError: (error) => toast.error(error.message || "Failed to save settings."),
  });
}

export function useSaveBillingSettings() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: saveBillingSettings,
    onSuccess: (data) => {
      void queryClient.setQueryData(queryKeys.settings.billing, data);
      toast.success("Billing settings saved.");
    },
    onError: (error) => toast.error(error.message || "Failed to save settings."),
  });
}

export function useKbSecurityOverview(enabled = true) {
  return useQuery({
    queryKey: queryKeys.kbSecurityOverview,
    queryFn: getKbSecurityOverview,
    enabled,
  });
}

export function useKbDocumentSecurityDetail(documentId: string, enabled = false) {
  return useQuery({
    queryKey: queryKeys.kbDocumentSecurity(documentId),
    queryFn: () => getKbDocumentSecurityDetail(documentId),
    enabled: Boolean(documentId) && enabled,
  });
}

export function useReviewKbDocument() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: ({
      documentId,
      action,
      note,
    }: {
      documentId: string;
      action: AdminReviewAction;
      note?: string;
    }) => reviewKbDocument(documentId, { action, note }),
    onSuccess: (_data, vars) => {
      void queryClient.invalidateQueries({ queryKey: queryKeys.kbSecurityOverview });
      void queryClient.invalidateQueries({
        queryKey: queryKeys.kbDocumentSecurity(vars.documentId),
      });
      void queryClient.invalidateQueries({ queryKey: ["documents"] });
      void queryClient.invalidateQueries({ queryKey: queryKeys.document(vars.documentId) });
      toast.success("Security decision recorded.");
    },
    onError: (error) => toast.error(error.message || "Security review failed."),
  });
}

export function useRescanKbDocument() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (documentId: string) => rescanKbDocument(documentId),
    onSuccess: (_data, documentId) => {
      void queryClient.invalidateQueries({ queryKey: queryKeys.kbSecurityOverview });
      void queryClient.invalidateQueries({
        queryKey: queryKeys.kbDocumentSecurity(documentId),
      });
      void queryClient.invalidateQueries({ queryKey: ["documents"] });
      toast.success("Document security rescan completed.");
    },
    onError: (error) => toast.error(error.message || "Rescan failed."),
  });
}

export function useResolveKbConflict() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: ({
      conflictId,
      reviewStatus,
      resolutionNote,
    }: {
      conflictId: string;
      reviewStatus: "RESOLVED" | "DISMISSED_HISTORICAL" | "SUPERSEDED";
      resolutionNote?: string;
    }) => resolveKbConflict(conflictId, { reviewStatus, resolutionNote }),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: queryKeys.kbSecurityOverview });
      toast.success("Conflict status updated.");
    },
    onError: (error) => toast.error(error.message || "Failed to resolve conflict."),
  });
}

export function useVerifyMessageClaims() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (messageId: string) => verifyMessageClaims(messageId),
    onSuccess: (data) => {
      void queryClient.invalidateQueries({ queryKey: queryKeys.messageLineage(data.messageId) });
      if (data.conversationId) {
        void queryClient.invalidateQueries({
          queryKey: queryKeys.conversation(data.conversationId),
        });
      }
      toast.success(
        `Verified ${data.claims.length} claim(s): ${data.supportedCount} supported, ${data.flaggedCount} flagged.`,
      );
    },
    onError: (error) => toast.error(error.message || "Claim verification failed."),
  });
}

export function useCleveOverview(enabled = true) {
  return useQuery({
    queryKey: queryKeys.cleveOverview,
    queryFn: getCleveOverview,
    enabled,
  });
}

export function useDeletionOverview(enabled = true) {
  return useQuery({
    queryKey: queryKeys.deletionOverview,
    queryFn: getDeletionOverview,
    enabled,
  });
}

export function useRetryDeletionJob() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (jobId: string) => retryDeletionJob(jobId),
    onSuccess: (job) => {
      void queryClient.invalidateQueries({ queryKey: queryKeys.deletionOverview });
      toast.success(`Deletion job ${job.status.toLowerCase().replaceAll("_", " ")}.`);
    },
    onError: (error) => toast.error(error.message || "Deletion verification retry failed."),
  });
}

export function useIsolationOverview(
  scope: "tenant" | "global" = "tenant",
  enabled = true,
) {
  return useQuery({
    queryKey: queryKeys.isolationOverview(scope),
    queryFn: () => getIsolationOverview(scope),
    enabled,
  });
}

export function useRunIsolationSelfCheck() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: () => runIsolationSelfCheck(),
    onSuccess: (res) => {
      void queryClient.invalidateQueries({ queryKey: ["security", "ctild"] });
      toast.success(
        `Isolation self-check ${res.status}: ${res.checksPassed}/${res.checksRun} boundaries verified.`,
      );
    },
    onError: (error) => toast.error(error.message || "Isolation self-check failed."),
  });
}
