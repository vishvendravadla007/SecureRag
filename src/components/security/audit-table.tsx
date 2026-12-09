"use client";

import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { Badge } from "@/components/ui/badge";
import { cn, formatDateTime, formatTime } from "@/lib/utils";
import type { AuditAction, AuditEvent } from "@/lib/types";

const actionTone: Record<AuditAction, string> = {
  LOGIN: "bg-chart-2/15 text-chart-2",
  LOGOUT: "bg-muted text-muted-foreground",
  DOCUMENT_UPLOAD: "bg-primary/10 text-primary",
  DOCUMENT_VIEW: "bg-muted text-muted-foreground",
  DOCUMENT_UPDATE: "bg-chart-1/15 text-chart-1",
  DOCUMENT_INDEXED: "bg-success/10 text-success",
  DOCUMENT_DOWNLOAD: "bg-chart-2/15 text-chart-2",
  DOCUMENT_DELETE: "bg-destructive/10 text-destructive",
  INGESTION_FAILED: "bg-destructive/10 text-destructive",
  QUERY: "bg-chart-3/15 text-chart-3",
  USER_INVITED: "bg-chart-5/15 text-chart-5",
  USER_ACTIVATED: "bg-success/10 text-success",
  USER_REMOVED: "bg-destructive/10 text-destructive",
  PERMISSION_CHANGED: "bg-warning/15 text-warning",
  DOCUMENT_ACCESS_REVOKED: "bg-destructive/10 text-destructive",
  DOCUMENT_ACCESS_GRANTED: "bg-success/10 text-success",
  REVOCATION_EVENT_PROCESSED: "bg-primary/10 text-primary",
  REVOCATION_SYNC_FAILED: "bg-destructive/10 text-destructive",
  EVIDENCE_REVALIDATED: "bg-chart-2/15 text-chart-2",
  KBPDE_INTEGRITY_CHECKED: "bg-primary/10 text-primary",
  KBPDE_DUPLICATE_DETECTED: "bg-warning/15 text-warning",
  KBPDE_CONFLICT_DETECTED: "bg-warning/15 text-warning",
  KBPDE_ANOMALY_DETECTED: "bg-warning/15 text-warning",
  KBPDE_QUARANTINED: "bg-destructive/10 text-destructive",
  KBPDE_ADMIN_DECISION: "bg-success/10 text-success",
  KBPDE_RESCAN: "bg-primary/10 text-primary",
  KBPDE_ANALYSIS_FAILED: "bg-destructive/10 text-destructive",
  KBPDE_RETRIEVAL_EXCLUDED: "bg-chart-3/15 text-chart-3",
  CLEVE_ANSWER_VALIDATED: "bg-primary/10 text-primary",
  CLEVE_MESSAGE_VERIFIED: "bg-success/10 text-success",
  DDVE_DELETION_VERIFIED: "bg-success/10 text-success",
  DDVE_DELETION_PARTIAL: "bg-warning/15 text-warning",
  DDVE_DELETION_FAILED: "bg-destructive/10 text-destructive",
  CTILD_ISOLATION_EVENT: "bg-warning/15 text-warning",
  CTILD_ENUMERATION_ALERT: "bg-destructive/10 text-destructive",
  API_KEY_CREATED: "bg-chart-1/15 text-chart-1",
  API_KEY_ROTATED: "bg-primary/10 text-primary",
  API_KEY_REVOKED: "bg-destructive/10 text-destructive",
  COLLECTION_CREATE: "bg-primary/10 text-primary",
  COLLECTION_UPDATE: "bg-chart-1/15 text-chart-1",
  COLLECTION_DELETE: "bg-destructive/10 text-destructive",
  SETTINGS_UPDATED: "bg-warning/15 text-warning",
  PASSWORD_CHANGED: "bg-warning/15 text-warning",
  TENANT_RENAMED: "bg-chart-5/15 text-chart-5",
};

interface AuditTableProps {
  events: AuditEvent[];
  isPending?: boolean;
  onSelect: (event: AuditEvent) => void;
  emptyState?: React.ReactNode;
}

export function AuditTable({ events, isPending, onSelect, emptyState }: AuditTableProps) {
  if (isPending) {
    return (
      <div className="space-y-3 p-4">
        {Array.from({ length: 8 }).map((_, index) => (
          <div key={index} className="flex animate-pulse items-center gap-4">
            <span className="h-4 w-16 rounded bg-muted" />
            <span className="h-4 w-32 rounded bg-muted" />
            <span className="h-4 flex-1 rounded bg-muted" />
            <span className="h-4 w-24 rounded bg-muted" />
          </div>
        ))}
      </div>
    );
  }

  if (events.length === 0) return <>{emptyState}</>;

  return (
    <>
      <div className="hidden overflow-x-auto md:block">
        <Table>
          <TableHeader>
            <TableRow className="hover:bg-transparent">
              <TableHead className="w-24">Timestamp</TableHead>
              <TableHead>User</TableHead>
              <TableHead>Action</TableHead>
              <TableHead>Resource</TableHead>
              <TableHead>IP address</TableHead>
              <TableHead className="text-right">Status</TableHead>
            </TableRow>
          </TableHeader>
          <TableBody>
            {events.map((event) => (
              <TableRow
                key={event.id}
                onClick={() => onSelect(event)}
                onKeyDown={(keyboardEvent) => {
                  if (keyboardEvent.key === "Enter") onSelect(event);
                }}
                tabIndex={0}
                className="cursor-pointer"
                aria-label={`Open details for ${event.action}`}
              >
                <TableCell className="whitespace-nowrap text-sm tabular-nums">
                  {formatTime(event.timestamp)}
                </TableCell>
                <TableCell>
                  <p className="text-sm font-medium">{event.user}</p>
                  <p className="text-xs text-muted-foreground">{event.userEmail}</p>
                </TableCell>
                <TableCell>
                  <span
                    className={cn(
                      "inline-flex rounded-md px-2 py-1 font-mono text-[11px] font-medium",
                      actionTone[event.action],
                    )}
                  >
                    {event.action}
                  </span>
                </TableCell>
                <TableCell className="max-w-[220px] truncate text-sm text-muted-foreground">
                  {event.resource}
                </TableCell>
                <TableCell className="whitespace-nowrap text-sm tabular-nums text-muted-foreground">
                  {event.ipAddress}
                </TableCell>
                <TableCell className="text-right">
                  <Badge
                    variant="outline"
                    className={cn(
                      "font-medium",
                      event.status === "success"
                        ? "border-success/30 bg-success/10 text-success"
                        : "border-destructive/30 bg-destructive/10 text-destructive",
                    )}
                  >
                    {event.status.toUpperCase()}
                  </Badge>
                </TableCell>
              </TableRow>
            ))}
          </TableBody>
        </Table>
      </div>

      <div className="divide-y md:hidden">
        {events.map((event) => (
          <button
            key={event.id}
            type="button"
            onClick={() => onSelect(event)}
            className="w-full p-4 text-left"
          >
            <div className="flex items-center justify-between gap-3">
              <span
                className={cn(
                  "inline-flex rounded-md px-2 py-1 font-mono text-[11px] font-medium",
                  actionTone[event.action],
                )}
              >
                {event.action}
              </span>
              <Badge
                variant="outline"
                className={cn(
                  event.status === "success"
                    ? "border-success/30 bg-success/10 text-success"
                    : "border-destructive/30 bg-destructive/10 text-destructive",
                )}
              >
                {event.status.toUpperCase()}
              </Badge>
            </div>
            <p className="mt-2 truncate text-sm font-medium">{event.resource}</p>
            <p className="mt-0.5 text-xs text-muted-foreground">
              {event.user} · {formatDateTime(event.timestamp)} · {event.ipAddress}
            </p>
          </button>
        ))}
      </div>
    </>
  );
}
