"use client";

import * as React from "react";
import Link from "next/link";
import {
  CheckCircle2,
  CopyCheck,
  FileSearch,
  GitCompare,
  Lock,
  RefreshCw,
  ShieldAlert,
  ShieldCheck,
  ShieldX,
  XCircle,
} from "lucide-react";
import { PageHeader } from "@/components/common/page-header";
import { EmptyState } from "@/components/common/empty-state";
import { ErrorState } from "@/components/common/error-state";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import {
  Sheet,
  SheetContent,
  SheetDescription,
  SheetHeader,
  SheetTitle,
} from "@/components/ui/sheet";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import {
  useKbDocumentSecurityDetail,
  useKbSecurityOverview,
  useRescanKbDocument,
  useResolveKbConflict,
  useReviewKbDocument,
} from "@/lib/queries";
import {
  CleveOverviewTab,
  CtildOverviewTab,
  DdveOverviewTab,
} from "@/components/security/multi-engine-panels";
import { useAuthStore } from "@/stores/ui";
import { formatDateTime, timeAgo } from "@/lib/utils";
import type { KbRiskLevel, KbSecurityStatus } from "@/lib/types";

function riskBadgeVariant(level: KbRiskLevel) {
  if (level === "CRITICAL" || level === "HIGH") return "destructive" as const;
  if (level === "MEDIUM") return "secondary" as const;
  return "outline" as const;
}

function statusBadgeVariant(status: KbSecurityStatus) {
  if (status === "QUARANTINED" || status === "REJECTED" || status === "ANALYSIS_FAILED") {
    return "destructive" as const;
  }
  if (status === "RESTRICTED" || status === "MONITORED") return "secondary" as const;
  return "outline" as const;
}

export default function KbSecurityPage() {
  const currentRole = useAuthStore((state) => state.user?.role);
  const isAdmin = currentRole === "owner" || currentRole === "admin";

  const overview = useKbSecurityOverview(isAdmin);
  const [selectedDocId, setSelectedDocId] = React.useState<string | null>(null);
  const detail = useKbDocumentSecurityDetail(selectedDocId ?? "", Boolean(selectedDocId));

  const reviewMutation = useReviewKbDocument();
  const rescanMutation = useRescanKbDocument();
  const resolveConflictMutation = useResolveKbConflict();

  const [search, setSearch] = React.useState("");
  const [statusFilter, setStatusFilter] = React.useState("all");
  const [reviewNote, setReviewNote] = React.useState("");

  if (!isAdmin) {
    return (
      <div className="mx-auto w-full max-w-[1500px] p-4 sm:p-6 lg:p-8">
        <ErrorState
          variant="forbidden"
          title="Administrator access required"
          description="Only organization owners and administrators can inspect poisoning signals, quarantined documents, and conflict reviews."
        />
      </div>
    );
  }

  const data = overview.data;
  const filteredAssessments = (data?.assessments ?? []).filter((item) => {
    const q = search.trim().toLowerCase();
    if (
      q &&
      !item.documentName.toLowerCase().includes(q) &&
      !item.uploaderName.toLowerCase().includes(q)
    ) {
      return false;
    }
    if (statusFilter !== "all" && item.verificationStatus !== statusFilter) {
      return false;
    }
    return true;
  });

  const activeDetail = detail.data;

  return (
    <div className="mx-auto w-full max-w-[1500px] space-y-6 p-4 sm:p-6 lg:p-8">
      <PageHeader
        title="Knowledge Base Security (KBPDE)"
        description="Inspect cryptographic provenance, poisoning signals, quarantined chunks, and conflicting policy claims before evidence reaches the LLM."
        actions={
          <Button
            variant="outline"
            size="sm"
            onClick={() => void overview.refetch()}
            disabled={overview.isFetching}
          >
            <RefreshCw className={`mr-1.5 h-3.5 w-3.5 ${overview.isFetching ? "animate-spin" : ""}`} />
            Refresh
          </Button>
        }
      />

      {overview.isError ? (
        <ErrorState
          title="Couldn't load KB security overview"
          description="The KBPDE endpoint returned an error. Try refreshing in a moment."
          onRetry={() => void overview.refetch()}
        />
      ) : (
        <>
          <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
            <KpiCard
              label="Documents Analyzed"
              value={data?.totalDocumentsAnalyzed ?? 0}
              sub={`${data?.verifiedDocuments ?? 0} verified`}
              icon={FileSearch}
            />
            <KpiCard
              label="Quarantined"
              value={data?.quarantinedDocuments ?? 0}
              sub={`${data?.suspiciousDocuments ?? 0} suspicious total`}
              icon={ShieldX}
              danger={(data?.quarantinedDocuments ?? 0) > 0}
            />
            <KpiCard
              label="Open Conflicts"
              value={data?.conflictingClaims ?? 0}
              sub={`${data?.duplicateDocuments ?? 0} exact duplicate(s)`}
              icon={GitCompare}
              danger={(data?.conflictingClaims ?? 0) > 0}
            />
            <KpiCard
              label="Pending Reviews"
              value={data?.pendingReviews ?? 0}
              sub={`${data?.highRiskChunks ?? 0} flagged chunk(s)`}
              icon={ShieldAlert}
              danger={(data?.pendingReviews ?? 0) > 0}
            />
          </div>

          <Tabs defaultValue="assessments" className="space-y-4">
            <TabsList className="flex h-auto w-full flex-wrap justify-start gap-1 p-1">
              <TabsTrigger value="assessments">Document Assessments</TabsTrigger>
              <TabsTrigger value="conflicts">
                Conflicting Claims ({data?.conflictingClaims ?? 0})
              </TabsTrigger>
              <TabsTrigger value="alerts">
                Recent Alerts ({(data?.recentAlerts ?? []).length})
              </TabsTrigger>
              <TabsTrigger value="cleve">Claim Verification (CLEVE)</TabsTrigger>
              <TabsTrigger value="ddve">Deletion Verification (DDVE)</TabsTrigger>
              <TabsTrigger value="ctild">Tenant Isolation (CTILD)</TabsTrigger>
            </TabsList>

            <TabsContent value="assessments" className="space-y-4">
              <Card>
                <CardHeader className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
                  <div>
                    <CardTitle className="text-base">Document Integrity &amp; Risk Assessments</CardTitle>
                    <CardDescription>
                      PostgreSQL enforces quarantine exclusions fail-closed across vector, lexical,
                      and hybrid retrieval.
                    </CardDescription>
                  </div>
                  <div className="flex flex-wrap gap-2">
                    <Input
                      placeholder="Search document or uploader…"
                      value={search}
                      onChange={(e) => setSearch(e.target.value)}
                      className="h-9 w-56"
                    />
                    <Select value={statusFilter} onValueChange={setStatusFilter}>
                      <SelectTrigger className="h-9 w-44" aria-label="Filter security status">
                        <SelectValue placeholder="All statuses" />
                      </SelectTrigger>
                      <SelectContent>
                        <SelectItem value="all">All statuses</SelectItem>
                        <SelectItem value="QUARANTINED">Quarantined</SelectItem>
                        <SelectItem value="RESTRICTED">Restricted</SelectItem>
                        <SelectItem value="MONITORED">Monitored</SelectItem>
                        <SelectItem value="VERIFIED">Verified</SelectItem>
                        <SelectItem value="APPROVED">Approved</SelectItem>
                        <SelectItem value="REJECTED">Rejected</SelectItem>
                        <SelectItem value="ANALYSIS_FAILED">Analysis failed</SelectItem>
                      </SelectContent>
                    </Select>
                  </div>
                </CardHeader>
                <CardContent>
                  {overview.isPending ? (
                    <div className="h-40 animate-pulse rounded-lg bg-muted/40" />
                  ) : filteredAssessments.length === 0 ? (
                    <EmptyState
                      icon={ShieldCheck}
                      title="No analyzed documents match"
                      description="Upload documents or clear your filters to inspect provenance and poisoning signals."
                    />
                  ) : (
                    <div className="overflow-x-auto rounded-lg border">
                      <Table>
                        <TableHeader>
                          <TableRow>
                            <TableHead>Document</TableHead>
                            <TableHead>Uploader</TableHead>
                            <TableHead>Integrity</TableHead>
                            <TableHead>Risk / Trust</TableHead>
                            <TableHead>Status</TableHead>
                            <TableHead>Signals</TableHead>
                            <TableHead className="text-right">Investigate</TableHead>
                          </TableRow>
                        </TableHeader>
                        <TableBody>
                          {filteredAssessments.map((item) => (
                            <TableRow key={item.id}>
                              <TableCell className="max-w-[240px]">
                                <p className="truncate font-medium">{item.documentName}</p>
                                <p className="text-xs text-muted-foreground">
                                  v{item.versionNumber} · {timeAgo(item.uploadedAt)}
                                </p>
                              </TableCell>
                              <TableCell className="text-xs text-muted-foreground">
                                {item.uploaderName || "—"}
                              </TableCell>
                              <TableCell className="text-xs font-mono">
                                {item.integrityStatus}
                              </TableCell>
                              <TableCell className="text-xs">
                                <div className="flex items-center gap-1.5">
                                  <Badge variant={riskBadgeVariant(item.riskLevel)}>
                                    Risk {item.riskScore}
                                  </Badge>
                                  <span className="text-muted-foreground">
                                    Trust {item.trustScore}
                                  </span>
                                </div>
                              </TableCell>
                              <TableCell>
                                <Badge variant={statusBadgeVariant(item.verificationStatus)}>
                                  {item.verificationStatus}
                                </Badge>
                              </TableCell>
                              <TableCell className="text-xs text-muted-foreground">
                                {item.signalCount} signal(s) · {item.conflictCount} conflict(s)
                              </TableCell>
                              <TableCell className="text-right">
                                <Button
                                  size="sm"
                                  variant="outline"
                                  onClick={() => {
                                    setReviewNote("");
                                    setSelectedDocId(item.documentId);
                                  }}
                                >
                                  Review
                                </Button>
                              </TableCell>
                            </TableRow>
                          ))}
                        </TableBody>
                      </Table>
                    </div>
                  )}
                </CardContent>
              </Card>
            </TabsContent>

            <TabsContent value="conflicts" className="space-y-4">
              {(data?.openConflicts ?? []).length === 0 ? (
                <Card>
                  <CardContent className="py-10">
                    <EmptyState
                      icon={CheckCircle2}
                      title="No conflicting policy claims detected"
                      description="Cross-document numeric and policy comparisons have found no unresolved contradictions."
                    />
                  </CardContent>
                </Card>
              ) : (
                <div className="grid gap-4">
                  {(data?.openConflicts ?? []).map((conflict) => (
                    <Card key={conflict.id}>
                      <CardHeader className="flex flex-row items-start justify-between gap-4 space-y-0">
                        <div>
                          <CardTitle className="text-sm font-semibold">
                            Topic: {conflict.claimTopic}
                          </CardTitle>
                          <CardDescription>
                            {(conflict.contextMetadata.scope_analysis as string) ??
                              "Cross-document claim variance"}
                          </CardDescription>
                        </div>
                        <div className="flex flex-wrap items-center gap-2">
                          {conflict.isLegitimateScopedDifference ? (
                            <Badge variant="outline">Scoped historical/regional difference</Badge>
                          ) : null}
                          <Badge variant={riskBadgeVariant(conflict.severity)}>
                            {conflict.severity}
                          </Badge>
                          <Badge variant="secondary">{conflict.reviewStatus}</Badge>
                        </div>
                      </CardHeader>
                      <CardContent className="space-y-4 text-xs">
                        <div className="grid gap-3 md:grid-cols-2">
                          <div className="rounded-lg border bg-muted/20 p-3">
                            <p className="mb-1 font-semibold">
                              {conflict.docAName ?? "Existing Document"}{" "}
                              {conflict.valueA ? `(${conflict.valueA})` : ""}
                            </p>
                            <p className="text-muted-foreground">{conflict.statementA}</p>
                          </div>
                          <div className="rounded-lg border bg-muted/20 p-3">
                            <p className="mb-1 font-semibold">
                              {conflict.docBName ?? "Uploaded Document"}{" "}
                              {conflict.valueB ? `(${conflict.valueB})` : ""}
                            </p>
                            <p className="text-muted-foreground">{conflict.statementB}</p>
                          </div>
                        </div>

                        {conflict.reviewStatus === "OPEN" ? (
                          <div className="flex flex-wrap gap-2">
                            <Button
                              size="sm"
                              variant="outline"
                              disabled={resolveConflictMutation.isPending}
                              onClick={() =>
                                resolveConflictMutation.mutate({
                                  conflictId: conflict.id,
                                  reviewStatus: "RESOLVED",
                                  resolutionNote: "Verified by administrator.",
                                })
                              }
                            >
                              Mark resolved
                            </Button>
                            <Button
                              size="sm"
                              variant="ghost"
                              disabled={resolveConflictMutation.isPending}
                              onClick={() =>
                                resolveConflictMutation.mutate({
                                  conflictId: conflict.id,
                                  reviewStatus: "DISMISSED_HISTORICAL",
                                  resolutionNote: "Legitimate historical or scoped variation.",
                                })
                              }
                            >
                              Dismiss as historical/scoped
                            </Button>
                            <Button
                              size="sm"
                              variant="ghost"
                              disabled={resolveConflictMutation.isPending}
                              onClick={() =>
                                resolveConflictMutation.mutate({
                                  conflictId: conflict.id,
                                  reviewStatus: "SUPERSEDED",
                                  resolutionNote: "Older document superseded by newer version.",
                                })
                              }
                            >
                              Mark superseded
                            </Button>
                          </div>
                        ) : null}
                      </CardContent>
                    </Card>
                  ))}
                </div>
              )}
            </TabsContent>

            <TabsContent value="alerts">
              <Card>
                <CardHeader>
                  <CardTitle className="text-base">Recent Poisoning &amp; Anomaly Signals</CardTitle>
                </CardHeader>
                <CardContent>
                  {(data?.recentAlerts ?? []).length === 0 ? (
                    <EmptyState
                      icon={CopyCheck}
                      title="No recent anomaly alerts"
                      description="Suspicious signals recorded during ingestion or rescanning appear here."
                    />
                  ) : (
                    <div className="space-y-3">
                      {(data?.recentAlerts ?? []).map((alert) => (
                        <div
                          key={alert.id}
                          className="flex flex-col justify-between gap-2 rounded-lg border p-3 text-xs sm:flex-row sm:items-center"
                        >
                          <div className="space-y-1">
                            <div className="flex flex-wrap items-center gap-2">
                              <Badge variant={riskBadgeVariant(alert.severity)}>
                                {alert.severity} (+{alert.scoreContribution})
                              </Badge>
                              <span className="font-semibold">{alert.title}</span>
                              <span className="font-mono text-muted-foreground">
                                {alert.signalType}
                              </span>
                            </div>
                            <p className="text-muted-foreground">{alert.description}</p>
                          </div>
                          <Button
                            size="sm"
                            variant="outline"
                            onClick={() => setSelectedDocId(alert.documentId)}
                          >
                            Inspect doc
                          </Button>
                        </div>
                      ))}
                    </div>
                  )}
                </CardContent>
              </Card>
            </TabsContent>

            <TabsContent value="cleve">
              <CleveOverviewTab />
            </TabsContent>

            <TabsContent value="ddve">
              <DdveOverviewTab />
            </TabsContent>

            <TabsContent value="ctild">
              <CtildOverviewTab />
            </TabsContent>
          </Tabs>
        </>
      )}

      {/* Investigation & Admin Action Sheet */}
      <Sheet open={Boolean(selectedDocId)} onOpenChange={(open) => !open && setSelectedDocId(null)}>
        <SheetContent className="w-full overflow-y-auto sm:max-w-2xl">
          <SheetHeader>
            <SheetTitle>
              {activeDetail?.assessment.documentName ?? "Document Security Inspection"}
            </SheetTitle>
            <SheetDescription>
              SHA-256 provenance history, chunk poisoning signals, and administrator remediation.
            </SheetDescription>
          </SheetHeader>

          {detail.isPending || !activeDetail ? (
            <div className="mt-6 h-48 animate-pulse rounded-lg bg-muted/40" />
          ) : (
            <div className="mt-6 space-y-6 text-xs">
              <div className="rounded-lg border bg-muted/20 p-4 space-y-2">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex items-center gap-2">
                    <Badge variant={riskBadgeVariant(activeDetail.assessment.riskLevel)}>
                      Risk {activeDetail.assessment.riskScore}/100 ({activeDetail.assessment.riskLevel})
                    </Badge>
                    <Badge variant="outline">
                      Trust {activeDetail.assessment.trustScore}/100
                    </Badge>
                  </div>
                  <Badge variant={statusBadgeVariant(activeDetail.assessment.verificationStatus)}>
                    {activeDetail.assessment.verificationStatus}
                  </Badge>
                </div>
                <p className="text-muted-foreground">{activeDetail.assessment.explanation}</p>
                <div className="flex flex-wrap gap-3 pt-1 text-[11px] text-muted-foreground">
                  <Link
                    href={`/app/documents/${activeDetail.assessment.documentId}`}
                    className="underline hover:text-foreground"
                  >
                    Open document detail
                  </Link>
                  <Link href="/app/audit-logs" className="underline hover:text-foreground">
                    View audit trail
                  </Link>
                </div>
              </div>

              {/* Admin Action Controls */}
              <div className="space-y-3 rounded-lg border p-4">
                <Label htmlFor="kbpde-admin-note" className="text-xs font-semibold">
                  Administrator Decision &amp; Audit Note
                </Label>
                <Input
                  id="kbpde-admin-note"
                  placeholder="Optional justification recorded in the audit log…"
                  value={reviewNote}
                  onChange={(e) => setReviewNote(e.target.value)}
                />
                <div className="flex flex-wrap gap-2">
                  <Button
                    size="sm"
                    disabled={reviewMutation.isPending}
                    onClick={() =>
                      reviewMutation.mutate({
                        documentId: activeDetail.assessment.documentId,
                        action: "approve",
                        note: reviewNote || undefined,
                      })
                    }
                  >
                    <CheckCircle2 className="mr-1.5 h-3.5 w-3.5" />
                    Approve
                  </Button>
                  <Button
                    size="sm"
                    variant="destructive"
                    disabled={reviewMutation.isPending}
                    onClick={() =>
                      reviewMutation.mutate({
                        documentId: activeDetail.assessment.documentId,
                        action: "quarantine",
                        note: reviewNote || undefined,
                      })
                    }
                  >
                    <Lock className="mr-1.5 h-3.5 w-3.5" />
                    Quarantine
                  </Button>
                  <Button
                    size="sm"
                    variant="outline"
                    disabled={reviewMutation.isPending}
                    onClick={() =>
                      reviewMutation.mutate({
                        documentId: activeDetail.assessment.documentId,
                        action: "false_positive",
                        note: reviewNote || undefined,
                      })
                    }
                  >
                    Mark False Positive
                  </Button>
                  <Button
                    size="sm"
                    variant="ghost"
                    disabled={reviewMutation.isPending}
                    onClick={() =>
                      reviewMutation.mutate({
                        documentId: activeDetail.assessment.documentId,
                        action: "reject",
                        note: reviewNote || undefined,
                      })
                    }
                  >
                    <XCircle className="mr-1.5 h-3.5 w-3.5" />
                    Reject
                  </Button>
                  <Button
                    size="sm"
                    variant="secondary"
                    disabled={rescanMutation.isPending}
                    onClick={() => rescanMutation.mutate(activeDetail.assessment.documentId)}
                  >
                    <RefreshCw className="mr-1.5 h-3.5 w-3.5" />
                    Rescan
                  </Button>
                </div>
              </div>

              {/* Signals Breakdown */}
              <div className="space-y-2">
                <h4 className="font-semibold">Detected Anomalies &amp; Signals</h4>
                {activeDetail.signals.length === 0 ? (
                  <p className="text-muted-foreground">No suspicious signals recorded.</p>
                ) : (
                  <div className="space-y-2">
                    {activeDetail.signals.map((sig) => (
                      <div key={sig.id} className="rounded-lg border p-3">
                        <div className="flex items-center justify-between gap-2">
                          <span className="font-semibold">{sig.title}</span>
                          <Badge variant={riskBadgeVariant(sig.severity)}>
                            +{sig.scoreContribution}
                          </Badge>
                        </div>
                        <p className="mt-1 text-muted-foreground">{sig.description}</p>
                      </div>
                    ))}
                  </div>
                )}
              </div>

              {/* Provenance Version History */}
              <div className="space-y-2">
                <h4 className="font-semibold">Cryptographic Provenance &amp; Versions</h4>
                <div className="space-y-2">
                  {activeDetail.provenanceHistory.map((prov) => (
                    <div key={prov.id} className="rounded-lg border p-3">
                      <div className="flex items-center justify-between">
                        <span className="font-medium">
                          Version {prov.versionNumber} · {prov.integrityStatus}
                        </span>
                        <span className="text-muted-foreground">
                          {formatDateTime(prov.uploadTimestamp)}
                        </span>
                      </div>
                      <p className="mt-1 font-mono text-[11px] text-muted-foreground">
                        SHA-256: {prov.fileHash}
                      </p>
                      {prov.hashChangedFromPrevious ? (
                        <p className="mt-1 text-amber-500">
                          Hash changed compared to previous version
                        </p>
                      ) : null}
                    </div>
                  ))}
                </div>
              </div>
            </div>
          )}
        </SheetContent>
      </Sheet>
    </div>
  );
}

function KpiCard({
  label,
  value,
  sub,
  icon: Icon,
  danger,
}: {
  label: string;
  value: number;
  sub: string;
  icon: React.ComponentType<{ className?: string }>;
  danger?: boolean;
}) {
  return (
    <Card>
      <CardContent className="flex items-start justify-between p-4">
        <div className="space-y-1">
          <p className="text-xs text-muted-foreground">{label}</p>
          <p className={`text-2xl font-bold ${danger ? "text-destructive" : ""}`}>{value}</p>
          <p className="text-xs text-muted-foreground">{sub}</p>
        </div>
        <span className="flex h-9 w-9 items-center justify-center rounded-lg bg-muted/60 text-muted-foreground">
          <Icon className="h-4 w-4" />
        </span>
      </CardContent>
    </Card>
  );
}
