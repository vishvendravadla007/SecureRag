"use client";

import * as React from "react";
import {
  CheckCircle2,
  Lock,
  RefreshCw,
  ShieldAlert,
  ShieldCheck,
  Trash2,
} from "lucide-react";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { EmptyState } from "@/components/common/empty-state";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import {
  useCleveOverview,
  useDeletionOverview,
  useIsolationOverview,
  useRetryDeletionJob,
  useRunIsolationSelfCheck,
} from "@/lib/queries";
import { timeAgo } from "@/lib/utils";

export function CleveOverviewTab() {
  const query = useCleveOverview(true);
  const data = query.data;

  return (
    <div className="space-y-4">
      <div className="grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-6">
        <StatChip label="Total Claims" value={data?.totalClaims ?? 0} />
        <StatChip label="Supported" value={data?.supportedClaims ?? 0} />
        <StatChip label="Partial" value={data?.partiallySupportedClaims ?? 0} />
        <StatChip label="Insufficient" value={data?.insufficientClaims ?? 0} warn />
        <StatChip label="Contradicted" value={data?.contradictedClaims ?? 0} danger />
        <StatChip label="Conflicting" value={data?.conflictingClaims ?? 0} warn />
      </div>

      <Card>
        <CardHeader>
          <CardTitle className="text-base">Real-Time Claim Verification Log (CLEVE)</CardTitle>
          <CardDescription>
            Claims extracted from AI answers and checked against authorized supporting chunks,
            numerical consistency, and knowledge conflicts.
          </CardDescription>
        </CardHeader>
        <CardContent>
          {query.isPending ? (
            <div className="h-32 animate-pulse rounded-lg bg-muted/40" />
          ) : !data || data.recentClaims.length === 0 ? (
            <EmptyState
              icon={ShieldCheck}
              title="No verified claims recorded yet"
              description="Ask questions in chat to generate grounded claims verified by CLEVE."
            />
          ) : (
            <div className="overflow-x-auto rounded-lg border">
              <Table>
                <TableHeader>
                  <TableRow>
                    <TableHead>Claim</TableHead>
                    <TableHead>CLEVE Status</TableHead>
                    <TableHead>RELE Status</TableHead>
                    <TableHead>Trust</TableHead>
                    <TableHead>Score</TableHead>
                    <TableHead>Recorded</TableHead>
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {data.recentClaims.map((cl) => (
                    <TableRow key={cl.id}>
                      <TableCell className="max-w-[380px]">
                        <p className="truncate font-medium">{cl.claimText}</p>
                        {cl.verificationExplanation ? (
                          <p className="truncate text-xs text-muted-foreground">
                            {cl.verificationExplanation}
                          </p>
                        ) : null}
                      </TableCell>
                      <TableCell>
                        <Badge
                          variant={
                            cl.cleveStatus === "SUPPORTED"
                              ? "outline"
                              : cl.cleveStatus === "PARTIALLY_SUPPORTED" ||
                                  cl.cleveStatus === "NOT_VERIFIABLE"
                                ? "secondary"
                                : "destructive"
                          }
                        >
                          {cl.cleveStatus}
                        </Badge>
                      </TableCell>
                      <TableCell>
                        <Badge variant="outline">{cl.verificationStatus}</Badge>
                      </TableCell>
                      <TableCell className="text-xs">{cl.evidenceTrustStatus}</TableCell>
                      <TableCell className="text-xs">
                        {Math.round(cl.verificationScore * 100)}%
                      </TableCell>
                      <TableCell className="text-xs text-muted-foreground">
                        {timeAgo(cl.createdAt)}
                      </TableCell>
                    </TableRow>
                  ))}
                </TableBody>
              </Table>
            </div>
          )}
        </CardContent>
      </Card>
    </div>
  );
}

export function DdveOverviewTab() {
  const query = useDeletionOverview(true);
  const retryMutation = useRetryDeletionJob();
  const data = query.data;

  return (
    <div className="space-y-4">
      <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
        <StatChip label="Deletion Jobs" value={data?.totalJobs ?? 0} />
        <StatChip label="Verified Deleted" value={data?.verifiedDeleted ?? 0} />
        <StatChip label="Pending / Partial" value={(data?.pendingOrInProgress ?? 0) + (data?.partiallyCompleted ?? 0)} warn />
        <StatChip label="Failed" value={data?.failed ?? 0} danger />
      </div>

      <Card>
        <CardHeader className="flex flex-row items-center justify-between gap-2">
          <div>
            <CardTitle className="text-base">
              Distributed Data Deletion Verification (DDVE)
            </CardTitle>
            <CardDescription>
              Tracks multi-store purge state across PostgreSQL, Qdrant, Lexical/FTS5, Object
              Storage, RELE Cache, and Evidence Lineage with SHA-256 checksummed reports.
            </CardDescription>
          </div>
          <Button
            size="sm"
            variant="outline"
            onClick={() => void query.refetch()}
            disabled={query.isFetching}
          >
            <RefreshCw className={`mr-1.5 h-3.5 w-3.5 ${query.isFetching ? "animate-spin" : ""}`} />
            Refresh
          </Button>
        </CardHeader>
        <CardContent>
          {query.isPending ? (
            <div className="h-32 animate-pulse rounded-lg bg-muted/40" />
          ) : !data || data.jobs.length === 0 ? (
            <EmptyState
              icon={Trash2}
              title="No deletion verification jobs yet"
              description="Deleting a document records a tamper-evident DDVE purge & verification report."
            />
          ) : (
            <div className="overflow-x-auto rounded-lg border">
              <Table>
                <TableHeader>
                  <TableRow>
                    <TableHead>Document</TableHead>
                    <TableHead>Status</TableHead>
                    <TableHead>Stores Verified</TableHead>
                    <TableHead>Report Digest</TableHead>
                    <TableHead>Requested</TableHead>
                    <TableHead className="text-right">Action</TableHead>
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {data.jobs.map((job) => {
                    const comps = Object.entries(job.componentStates || {});
                    return (
                      <TableRow key={job.id}>
                        <TableCell className="max-w-[240px]">
                          <p className="truncate font-medium">{job.documentName}</p>
                          <p className="font-mono text-[11px] text-muted-foreground">
                            {job.sourceDocumentId}
                          </p>
                        </TableCell>
                        <TableCell>
                          <Badge
                            variant={
                              job.status === "VERIFIED_DELETED"
                                ? "outline"
                                : job.status === "FAILED"
                                  ? "destructive"
                                  : "secondary"
                            }
                          >
                            {job.status}
                          </Badge>
                        </TableCell>
                        <TableCell>
                          <div className="flex flex-wrap gap-1">
                            {comps.map(([name, info]) => {
                              const vs = String(info?.verification_status || "PENDING");
                              const ok = vs === "VERIFIED_ABSENT" || vs === "SKIPPED_UNCONFIGURED";
                              return (
                                <Badge
                                  key={name}
                                  variant={ok ? "outline" : "destructive"}
                                  className="text-[10px]"
                                >
                                  {name}: {vs === "SKIPPED_UNCONFIGURED" ? "N/A" : vs}
                                </Badge>
                              );
                            })}
                          </div>
                        </TableCell>
                        <TableCell className="font-mono text-[11px]">
                          {job.reportSha256 ? (
                            <span className="inline-flex items-center gap-1">
                              {job.checksumValid ? (
                                <CheckCircle2 className="h-3.5 w-3.5 text-emerald-500" />
                              ) : null}
                              {job.reportSha256.slice(0, 12)}…
                            </span>
                          ) : (
                            "—"
                          )}
                        </TableCell>
                        <TableCell className="text-xs text-muted-foreground">
                          {timeAgo(job.requestedAt)}
                        </TableCell>
                        <TableCell className="text-right">
                          {job.status !== "VERIFIED_DELETED" ? (
                            <Button
                              size="sm"
                              variant="secondary"
                              disabled={retryMutation.isPending}
                              onClick={() => retryMutation.mutate(job.id)}
                            >
                              Retry
                            </Button>
                          ) : (
                            <span className="text-xs text-muted-foreground">Verified</span>
                          )}
                        </TableCell>
                      </TableRow>
                    );
                  })}
                </TableBody>
              </Table>
            </div>
          )}
        </CardContent>
      </Card>
    </div>
  );
}

export function CtildOverviewTab() {
  const [scope, setScope] = React.useState<"tenant" | "global">("tenant");
  const query = useIsolationOverview(scope, true);
  const selfCheckMutation = useRunIsolationSelfCheck();
  const data = query.data;

  return (
    <div className="space-y-4">
      <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
        <StatChip label="Isolation Events" value={data?.totalEvents ?? 0} />
        <StatChip label="Blocked Probes" value={data?.blockedCount ?? 0} />
        <StatChip label="Active Alerts" value={data?.alertCount ?? 0} danger={(data?.alertCount ?? 0) > 0} />
        <StatChip label="Last 24h" value={data?.eventsLast24h ?? 0} />
      </div>

      <Card>
        <CardHeader className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
          <div>
            <CardTitle className="text-base">
              Cross-Tenant Information Leakage Monitor (CTILD)
            </CardTitle>
            <CardDescription>
              Captures foreign tenant header denials, cross-tenant resource UUID probes, and
              runtime vector/cache isolation alerts.
            </CardDescription>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            {data?.isPlatformAdmin ? (
              <Button
                size="sm"
                variant={scope === "global" ? "default" : "outline"}
                onClick={() => setScope((s) => (s === "tenant" ? "global" : "tenant"))}
              >
                <Lock className="mr-1.5 h-3.5 w-3.5" />
                Scope: {scope === "global" ? "Platform Global" : "Current Tenant"}
              </Button>
            ) : null}
            <Button
              size="sm"
              variant="secondary"
              disabled={selfCheckMutation.isPending}
              onClick={() => selfCheckMutation.mutate()}
            >
              <ShieldCheck className="mr-1.5 h-3.5 w-3.5" />
              {selfCheckMutation.isPending ? "Running…" : "Run Self-Check"}
            </Button>
          </div>
        </CardHeader>
        <CardContent className="space-y-4">
          {selfCheckMutation.data ? (
            <div className="rounded-lg border bg-muted/30 p-3 text-xs">
              <div className="flex items-center justify-between">
                <span className="font-semibold">
                  Self-Check Result: {selfCheckMutation.data.status} (
                  {selfCheckMutation.data.checksPassed}/{selfCheckMutation.data.checksRun} passed)
                </span>
                <span className="text-muted-foreground">
                  {timeAgo(selfCheckMutation.data.testedAt)}
                </span>
              </div>
              <div className="mt-2 flex flex-wrap gap-1.5">
                {selfCheckMutation.data.verifiedBoundaries.map((b) => (
                  <Badge key={b} variant="outline" className="text-[10px]">
                    {b}
                  </Badge>
                ))}
              </div>
            </div>
          ) : null}

          {query.isPending ? (
            <div className="h-32 animate-pulse rounded-lg bg-muted/40" />
          ) : !data || data.events.length === 0 ? (
            <EmptyState
              icon={ShieldAlert}
              title="No cross-tenant probes detected"
              description="All tenant boundary checks are clean and zero cross-tenant anomalies have occurred."
            />
          ) : (
            <div className="overflow-x-auto rounded-lg border">
              <Table>
                <TableHeader>
                  <TableRow>
                    <TableHead>Event</TableHead>
                    <TableHead>Severity</TableHead>
                    <TableHead>Principal</TableHead>
                    <TableHead>Endpoint</TableHead>
                    <TableHead>Blocked</TableHead>
                    <TableHead>Time</TableHead>
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {data.events.map((ev) => (
                    <TableRow key={ev.id}>
                      <TableCell>
                        <p className="font-medium">{ev.eventType}</p>
                        {ev.resourceType ? (
                          <p className="text-xs text-muted-foreground">
                            {ev.resourceType}: {ev.resourceId ?? "—"}
                          </p>
                        ) : null}
                      </TableCell>
                      <TableCell>
                        <Badge
                          variant={
                            ev.severity === "CRITICAL" || ev.severity === "HIGH"
                              ? "destructive"
                              : "secondary"
                          }
                        >
                          {ev.severity}
                        </Badge>
                      </TableCell>
                      <TableCell className="text-xs">
                        {ev.userEmail ?? "[unauthenticated]"}
                      </TableCell>
                      <TableCell className="max-w-[220px] truncate font-mono text-xs">
                        {ev.endpoint ?? "—"}
                      </TableCell>
                      <TableCell>
                        <Badge variant="outline">{ev.blocked ? "BLOCKED" : "FLAGGED"}</Badge>
                      </TableCell>
                      <TableCell className="text-xs text-muted-foreground">
                        {timeAgo(ev.createdAt)}
                      </TableCell>
                    </TableRow>
                  ))}
                </TableBody>
              </Table>
            </div>
          )}
        </CardContent>
      </Card>
    </div>
  );
}

function StatChip({
  label,
  value,
  warn,
  danger,
}: {
  label: string;
  value: number;
  warn?: boolean;
  danger?: boolean;
}) {
  return (
    <Card>
      <CardContent className="p-3">
        <p className="text-xs text-muted-foreground">{label}</p>
        <p
          className={`mt-1 text-xl font-bold ${
            danger && value > 0
              ? "text-destructive"
              : warn && value > 0
                ? "text-amber-500"
                : ""
          }`}
        >
          {value}
        </p>
      </CardContent>
    </Card>
  );
}
