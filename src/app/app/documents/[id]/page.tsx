"use client";

import * as React from "react";
import { useParams } from "next/navigation";
import { AlertTriangle, Check, History, Lock, RefreshCw, ShieldCheck } from "lucide-react";
import { toast } from "sonner";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Label } from "@/components/ui/label";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { Skeleton } from "@/components/common/skeletons";
import { ErrorState } from "@/components/common/error-state";
import { DocumentDetailHeader } from "@/components/documents/document-detail-header";
import { DocumentPermissions } from "@/components/documents/document-permissions";
import {
  useCollections,
  useDocument,
  useDocumentActivity,
  useDocumentPages,
  useReingestDocument,
  useUpdateDocument,
} from "@/lib/queries";
import { useAuthStore, useUIStore } from "@/stores/ui";
import { formatDate, formatDateTime, timeAgo } from "@/lib/utils";
import type { Classification } from "@/lib/types";

const activityLabels: Record<string, string> = {
  DOCUMENT_UPLOAD: "Uploaded and queued for indexing",
  DOCUMENT_INDEXED: "Indexed into the vector store",
  DOCUMENT_DOWNLOAD: "Downloaded",
  DOCUMENT_UPDATE: "Details updated",
  DOCUMENT_DELETE: "Deleted",
  PERMISSION_CHANGED: "Access policy updated",
  DOCUMENT_ACCESS_REVOKED: "User access revoked",
  DOCUMENT_ACCESS_GRANTED: "User access granted",
  REVOCATION_EVENT_PROCESSED: "Revocation synchronized",
  REVOCATION_SYNC_FAILED: "Revocation sync failed",
  EVIDENCE_REVALIDATED: "Evidence revalidated",
  KBPDE_INTEGRITY_CHECKED: "Integrity check completed",
  KBPDE_DUPLICATE_DETECTED: "Duplicate file detected",
  KBPDE_CONFLICT_DETECTED: "Conflicting claim detected",
  KBPDE_ANOMALY_DETECTED: "Content anomaly detected",
  KBPDE_QUARANTINED: "Quarantined by KBPDE",
  KBPDE_ADMIN_DECISION: "Security review recorded",
  KBPDE_RESCAN: "Security rescan completed",
  KBPDE_ANALYSIS_FAILED: "Security analysis failed",
  KBPDE_RETRIEVAL_EXCLUDED: "Quarantined source excluded",
  INGESTION_FAILED: "Indexing failed",
};

export default function DocumentDetailPage() {
  const params = useParams<{ id: string }>();
  const id = params.id;
  const [tab, setTab] = React.useState("overview");
  const { data, isPending, isError, refetch } = useDocument(id);
  const pages = useDocumentPages(id, tab === "content");
  const activity = useDocumentActivity(id, tab === "activity");
  const collections = useCollections();
  const updateDocument = useUpdateDocument();
  const reingest = useReingestDocument();
  const reingestInputRef = React.useRef<HTMLInputElement>(null);
  const currentUser = useAuthStore((state) => state.user);
  const currentRole = currentUser?.role;
  const canEdit =
    currentRole === "owner" ||
    currentRole === "admin" ||
    currentRole === "manager" ||
    (currentRole === "member" && data?.owner === currentUser?.name);
  // The permissions copy references the active organization, not a hardcoded tenant.
  const organizations = useAuthStore((state) => state.organizations);
  const activeOrgId = useUIStore((state) => state.activeOrganizationId);
  const activeOrg = organizations.find((org) => org.id === activeOrgId) ?? organizations[0];
  const orgName = activeOrg?.name ?? "your organization";

  if (isPending) {
    return (
      <div className="mx-auto w-full max-w-[1500px] space-y-5 p-4 sm:p-6 lg:p-8">
        <Skeleton className="h-4 w-32" />
        <Skeleton className="h-9 w-96" />
        <Skeleton className="h-28 w-full" />
        <Skeleton className="h-64 w-full" />
      </div>
    );
  }

  if (isError || !data) {
    return (
      <div className="mx-auto w-full max-w-[1500px] p-4 sm:p-6 lg:p-8">
        <ErrorState
          variant="not-found"
          title="Document not found"
          description="The document may have been deleted or you may not have permission to access it."
          onRetry={() => void refetch()}
        />
      </div>
    );
  }

  return (
    <div className="mx-auto w-full max-w-[1500px] space-y-6 p-4 sm:p-6 lg:p-8">
      <DocumentDetailHeader id={id} />

      <Tabs value={tab} onValueChange={setTab} className="space-y-4">
        <TabsList className="h-10 w-full justify-start overflow-x-auto sm:w-auto">
          <TabsTrigger value="overview">Overview</TabsTrigger>
          <TabsTrigger value="content">Content</TabsTrigger>
          <TabsTrigger value="permissions">Permissions</TabsTrigger>
          <TabsTrigger value="activity">Activity</TabsTrigger>
        </TabsList>

        <TabsContent value="overview" className="space-y-4">
          <div className="grid gap-4 lg:grid-cols-3">
            <Card className="lg:col-span-2">
              <CardHeader>
                <CardTitle className="text-base font-semibold">About this document</CardTitle>
                <CardDescription>
                  Extracted metadata and indexing state for {data.name}
                </CardDescription>
              </CardHeader>
              <CardContent className="space-y-4 text-sm">
                <p className="text-muted-foreground">
                  This document belongs to the <span className="font-medium text-foreground">{data.collectionName}</span>{" "}
                  collection and is classified as{" "}
                  <span className="font-medium text-foreground capitalize">{data.classification}</span>.
                  {data.status === "ready"
                    ? " It is fully indexed and available to the assistant with citation support."
                    : data.status === "processing"
                      ? " Indexing is still in progress — answers may not cite it yet."
                      : data.status === "failed"
                        ? " Processing failed. Retry the upload to index this file."
                        : " It is archived and excluded from new answers."}
                </p>

                <div className="grid gap-3 sm:grid-cols-2">
                  <InfoRow label="Department" value={data.department} />
                  <InfoRow label="Classification" value={data.classification} capitalize />
                  <InfoRow label="Pages detected" value={String(data.pageCount)} />
                  <InfoRow label="Chunks indexed" value={String(data.chunkCount)} />
                  <InfoRow
                    label="Integrity & Trust"
                    value={`${data.securityStatus ?? "VERIFIED"} (Trust ${data.trustScore ?? 100}/100 · Risk ${data.riskScore ?? 0}/100 · v${data.versionNumber ?? 1})`}
                  />
                  <InfoRow
                    label="SHA-256 Digest"
                    value={
                      data.contentSha256 ? `${data.contentSha256.slice(0, 20)}…` : "Not hashed yet"
                    }
                  />
                </div>

                {canEdit ? (
                  <div className="grid gap-3 border-t pt-4 sm:grid-cols-2">
                    <div className="space-y-1.5">
                      <Label htmlFor="doc-detail-collection" className="text-xs text-muted-foreground">
                        Assigned collection
                      </Label>
                      <Select
                        value={data.collectionId ?? ""}
                        onValueChange={(value) =>
                          updateDocument.mutate(
                            [data.id, { collectionId: value }],
                            {
                              onSuccess: () => toast.success("Collection updated."),
                              onError: (err) => toast.error(err.message || "Update failed."),
                            },
                          )
                        }
                        disabled={updateDocument.isPending}
                      >
                        <SelectTrigger id="doc-detail-collection" aria-label="Assigned collection">
                          <SelectValue placeholder="Select a collection" />
                        </SelectTrigger>
                        <SelectContent>
                          {(collections.data ?? []).map((collection) => (
                            <SelectItem key={collection.id} value={collection.id}>
                              {collection.name}
                            </SelectItem>
                          ))}
                        </SelectContent>
                      </Select>
                    </div>

                    <div className="space-y-1.5">
                      <Label htmlFor="doc-detail-class" className="text-xs text-muted-foreground">
                        Classification
                      </Label>
                      <Select
                        value={data.classification}
                        onValueChange={(value) =>
                          updateDocument.mutate(
                            [data.id, { classification: value as Classification }],
                            {
                              onSuccess: () => toast.success("Classification updated."),
                              onError: (err) => toast.error(err.message || "Update failed."),
                            },
                          )
                        }
                        disabled={updateDocument.isPending}
                      >
                        <SelectTrigger id="doc-detail-class" aria-label="Classification">
                          <SelectValue />
                        </SelectTrigger>
                        <SelectContent>
                          <SelectItem value="public">Public</SelectItem>
                          <SelectItem value="internal">Internal</SelectItem>
                          <SelectItem value="confidential">Confidential</SelectItem>
                          <SelectItem value="restricted">Restricted</SelectItem>
                        </SelectContent>
                      </Select>
                    </div>
                  </div>
                ) : null}

                {canEdit && (data.status === "failed" || data.status === "processing") ? (
                  <div className="flex flex-wrap items-center justify-between gap-3 rounded-lg border bg-muted/30 p-3">
                    <p className="text-xs text-muted-foreground">
                      Need to replace or re-index the file content? Upload a new version below.
                    </p>
                    <input
                      ref={reingestInputRef}
                      type="file"
                      accept=".pdf,.docx,.txt,.md,.csv,.json"
                      className="hidden"
                      onChange={(event) => {
                        const file = event.target.files?.[0];
                        if (file) {
                          reingest.mutate({ id: data.id, file });
                        }
                        event.target.value = "";
                      }}
                    />
                    <Button
                      variant="outline"
                      size="sm"
                      disabled={reingest.isPending}
                      onClick={() => reingestInputRef.current?.click()}
                    >
                      <RefreshCw className="mr-1.5 h-3.5 w-3.5" />
                      {reingest.isPending ? "Re-indexing…" : "Re-upload & index"}
                    </Button>
                  </div>
                ) : null}
              </CardContent>
            </Card>

            <Card>
              <CardHeader>
                <CardTitle className="flex items-center gap-2 text-base font-semibold">
                  <ShieldCheck className="h-4 w-4 text-success" />
                  Security posture
                </CardTitle>
                <CardDescription>Applies to this document</CardDescription>
              </CardHeader>
              <CardContent className="space-y-3 text-sm">
                <SecurityRow label="Organization isolated" value="Enforced by API" status="active" />
                <SecurityRow label="Access controlled" value="Backend policy" status="active" />
                <SecurityRow label="Citation tracking" value="Enabled" status="active" />
                <SecurityRow
                  label="Encryption at rest"
                  value="Not verified"
                  status="attention"
                />
              </CardContent>
            </Card>
          </div>
        </TabsContent>

        <TabsContent value="content" className="space-y-4">
          {pages.isPending ? (
            <div className="space-y-3">
              <Skeleton className="h-40 w-full" />
              <Skeleton className="h-40 w-full" />
            </div>
          ) : pages.isError ? (
            <ErrorState
              title="We couldn't extract this document"
              description="The content endpoint failed. Try again in a moment."
              onRetry={() => void pages.refetch()}
            />
          ) : (
            <div className="space-y-4">
              {pages.data?.map((page) => (
                <Card key={page.pageNumber}>
                  <CardHeader className="flex-row items-center justify-between space-y-0">
                    <CardTitle className="text-sm font-semibold">{page.title}</CardTitle>
                    <Badge variant="outline" className="text-muted-foreground">
                      Page {page.pageNumber}
                    </Badge>
                  </CardHeader>
                  <CardContent className="space-y-3 text-sm leading-relaxed text-muted-foreground">
                    {page.paragraphs.map((paragraph) => (
                      <p key={paragraph.id}>
                        {paragraph.highlight ? (
                          <>
                            {paragraph.text.split(paragraph.highlight).map((part, index, all) => (
                              <React.Fragment key={index}>
                                {part}
                                {index < all.length - 1 ? (
                                  <mark className="rounded bg-warning/25 px-0.5 text-foreground">
                                    {paragraph.highlight}
                                  </mark>
                                ) : null}
                              </React.Fragment>
                            ))}
                          </>
                        ) : (
                          paragraph.text
                        )}
                      </p>
                    ))}
                  </CardContent>
                </Card>
              ))}
            </div>
          )}
        </TabsContent>

        <TabsContent value="permissions">
          <Card>
            <CardHeader>
              <CardTitle className="flex items-center gap-2 text-base font-semibold">
                <Lock className="h-4 w-4 text-primary" />
                Document permissions
              </CardTitle>
              <CardDescription>
                Decide who inside {orgName} can retrieve this document.
              </CardDescription>
            </CardHeader>
            <CardContent>
              <DocumentPermissions documentId={data.id} />
            </CardContent>
          </Card>
        </TabsContent>

        <TabsContent value="activity">
          <Card>
            <CardHeader>
              <CardTitle className="flex items-center gap-2 text-base font-semibold">
                <History className="h-4 w-4 text-primary" />
                Document activity
              </CardTitle>
              <CardDescription>
                Created {formatDate(data.createdAt)} · updated {timeAgo(data.updatedAt)}
              </CardDescription>
            </CardHeader>
            <CardContent>
              {activity.isPending ? (
                <div className="space-y-3">
                  {Array.from({ length: 3 }).map((_, index) => (
                    <div key={index} className="h-10 animate-pulse rounded-md bg-muted/60" />
                  ))}
                </div>
              ) : activity.isError ? (
                <p className="text-sm text-destructive" role="alert">
                  We couldn&apos;t load the activity history. Check your access and try again.
                </p>
              ) : (activity.data ?? []).length === 0 ? (
                <p className="text-sm text-muted-foreground">
                  No recorded activity for this document yet.
                </p>
              ) : (
                <ol className="space-y-4 border-l pl-5">
                  {(activity.data ?? []).map((event) => (
                    <li key={event.id} className="relative">
                      <span className="absolute -left-[26px] top-1.5 h-2.5 w-2.5 rounded-full border bg-background" />
                      <p className="text-sm">
                        {activityLabels[event.action] ?? event.action} by {event.user}
                        {event.status === "failure" ? (
                          <span className="ml-2 text-xs font-medium text-destructive">
                            failed
                          </span>
                        ) : null}
                      </p>
                      <p className="text-xs text-muted-foreground">
                        {formatDateTime(event.timestamp)}
                      </p>
                    </li>
                  ))}
                </ol>
              )}
            </CardContent>
          </Card>
        </TabsContent>
      </Tabs>
    </div>
  );
}

function InfoRow({ label, value, capitalize }: { label: string; value: string; capitalize?: boolean }) {
  return (
    <div className="rounded-lg border bg-muted/30 px-3.5 py-2.5">
      <p className="text-xs text-muted-foreground">{label}</p>
      <p className={`mt-0.5 text-sm font-medium ${capitalize ? "capitalize" : ""}`}>{value}</p>
    </div>
  );
}

function SecurityRow({
  label,
  value,
  status,
}: {
  label: string;
  value: string;
  status: "active" | "attention";
}) {
  return (
    <div className="flex items-center justify-between gap-3">
      <span className="text-muted-foreground">{label}</span>
      <span className="flex items-center gap-1.5 font-medium">
        {value}
        {status === "active" ? (
          <Check className="h-3.5 w-3.5 text-success" aria-hidden="true" />
        ) : (
          <AlertTriangle className="h-3.5 w-3.5 text-warning" aria-hidden="true" />
        )}
      </span>
    </div>
  );
}
