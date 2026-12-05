"use client";

import * as React from "react";
import Link from "next/link";
import {
  CheckCircle2,
  ExternalLink,
  FileText,
  FolderPlus,
  HardDrive,
  Loader2,
  Pencil,
  Trash2,
} from "lucide-react";
import {
  Sheet,
  SheetContent,
  SheetDescription,
  SheetHeader,
  SheetTitle,
} from "@/components/ui/sheet";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { Checkbox } from "@/components/ui/checkbox";
import { DocumentStatusBadge } from "@/components/common/status-badge";
import { useAssignCollectionDocuments, useDocuments } from "@/lib/queries";
import { useAuthStore } from "@/stores/ui";
import { formatBytes, formatNumber, timeAgo } from "@/lib/utils";
import type { Collection } from "@/lib/types";

interface CollectionDetailSheetProps {
  collection: Collection | null;
  onOpenChange: (open: boolean) => void;
  onEdit: (collection: Collection) => void;
  onDelete: (collection: Collection) => void;
}

export function CollectionDetailSheet({
  collection,
  onOpenChange,
  onEdit,
  onDelete,
}: CollectionDetailSheetProps) {
  const allDocs = useDocuments();
  const assign = useAssignCollectionDocuments();
  const role = useAuthStore((state) => state.user?.role);
  const canManage = role === "owner" || role === "admin" || role === "manager";

  const [assignMode, setAssignMode] = React.useState(false);
  const [selectedIds, setSelectedIds] = React.useState<string[]>([]);

  React.useEffect(() => {
    setAssignMode(false);
    setSelectedIds([]);
  }, [collection?.id]);

  if (!collection) {
    return (
      <Sheet open={false} onOpenChange={onOpenChange}>
        <SheetContent />
      </Sheet>
    );
  }

  const docsInCollection = (allDocs.data ?? []).filter((d) => d.collectionId === collection.id);
  const assignableDocs = (allDocs.data ?? []).filter((d) => d.collectionId !== collection.id);

  const toggleDoc = (id: string) =>
    setSelectedIds((prev) =>
      prev.includes(id) ? prev.filter((item) => item !== id) : [...prev, id],
    );

  const submitAssign = () => {
    if (selectedIds.length === 0) return;
    assign.mutate(
      { collectionId: collection.id, documentIds: selectedIds },
      {
        onSuccess: () => {
          setSelectedIds([]);
          setAssignMode(false);
        },
      },
    );
  };

  return (
    <Sheet open={Boolean(collection)} onOpenChange={onOpenChange}>
      <SheetContent className="flex w-full flex-col gap-0 p-0 sm:max-w-lg">
        <SheetHeader className="border-b px-5 py-4">
          <div className="flex items-start justify-between gap-3">
            <div className="min-w-0">
              <SheetTitle className="truncate text-base">{collection.name}</SheetTitle>
              <SheetDescription className="mt-1">
                {collection.description || "No description provided."}
              </SheetDescription>
            </div>
            <Badge variant="outline" className="shrink-0 capitalize">
              {collection.visibility}
            </Badge>
          </div>
          <div className="flex flex-wrap items-center gap-2 pt-3">
            <Button variant="outline" size="sm" asChild>
              <Link href={`/app/documents?collection=${collection.id}`}>
                <ExternalLink className="mr-1.5 h-3.5 w-3.5" />
                View in Documents
              </Link>
            </Button>
            {canManage ? (
              <>
                <Button
                  variant="outline"
                  size="sm"
                  onClick={() => {
                    onOpenChange(false);
                    onEdit(collection);
                  }}
                >
                  <Pencil className="mr-1.5 h-3.5 w-3.5" />
                  Rename
                </Button>
                <Button
                  variant="outline"
                  size="sm"
                  className="text-destructive hover:bg-destructive/10"
                  onClick={() => {
                    onOpenChange(false);
                    onDelete(collection);
                  }}
                >
                  <Trash2 className="mr-1.5 h-3.5 w-3.5" />
                  Delete
                </Button>
              </>
            ) : null}
          </div>
        </SheetHeader>

        <div className="scrollbar-thin flex-1 space-y-5 overflow-y-auto p-5">
          <div className="grid grid-cols-2 gap-3">
            <StatPill label="Total documents" value={formatNumber(collection.documentCount)} />
            <StatPill
              label="Storage used"
              value={formatBytes(collection.storageBytes ?? 0)}
              icon={HardDrive}
            />
            <StatPill
              label="Indexed & ready"
              value={formatNumber(collection.readyCount ?? 0)}
              icon={CheckCircle2}
            />
            <StatPill
              label="Processing / failed"
              value={`${formatNumber(collection.processingCount ?? 0)} / ${formatNumber(
                collection.failedCount ?? 0,
              )}`}
            />
          </div>

          <div className="flex items-center justify-between rounded-lg border bg-muted/30 px-3.5 py-2.5 text-xs text-muted-foreground">
            <span>Owner: {collection.owner || "Workspace"}</span>
            <span>Updated {timeAgo(collection.updatedAt)}</span>
          </div>

          <div className="space-y-3">
            <div className="flex items-center justify-between">
              <h3 className="text-sm font-semibold">
                Documents ({docsInCollection.length})
              </h3>
              {canManage ? (
                <Button
                  variant="outline"
                  size="sm"
                  onClick={() => setAssignMode((prev) => !prev)}
                >
                  <FolderPlus className="mr-1.5 h-3.5 w-3.5" />
                  {assignMode ? "Done assigning" : "Assign documents"}
                </Button>
              ) : null}
            </div>

            {assignMode ? (
              <div className="space-y-3 rounded-lg border bg-muted/20 p-3.5">
                <p className="text-xs font-medium text-muted-foreground">
                  Select documents from other collections to move into “{collection.name}”:
                </p>
                {allDocs.isPending ? (
                  <p className="text-xs text-muted-foreground">Loading documents…</p>
                ) : assignableDocs.length === 0 ? (
                  <p className="text-xs text-muted-foreground">
                    All accessible documents are already in this collection.
                  </p>
                ) : (
                  <div className="max-h-48 space-y-2 overflow-y-auto pr-1">
                    {assignableDocs.map((doc) => (
                      <label
                        key={doc.id}
                        className="flex cursor-pointer items-center gap-2.5 rounded-md border bg-background px-2.5 py-2 text-xs hover:bg-muted/40"
                      >
                        <Checkbox
                          checked={selectedIds.includes(doc.id)}
                          onCheckedChange={() => toggleDoc(doc.id)}
                        />
                        <span className="min-w-0 flex-1 truncate font-medium">{doc.name}</span>
                        <span className="shrink-0 text-muted-foreground">
                          {doc.collectionName}
                        </span>
                      </label>
                    ))}
                  </div>
                )}
                <div className="flex justify-end gap-2">
                  <Button
                    size="sm"
                    variant="ghost"
                    onClick={() => {
                      setAssignMode(false);
                      setSelectedIds([]);
                    }}
                  >
                    Cancel
                  </Button>
                  <Button
                    size="sm"
                    disabled={selectedIds.length === 0 || assign.isPending}
                    onClick={submitAssign}
                  >
                    {assign.isPending ? (
                      <>
                        <Loader2 className="mr-1.5 h-3.5 w-3.5 animate-spin" />
                        Assigning…
                      </>
                    ) : (
                      `Assign (${selectedIds.length})`
                    )}
                  </Button>
                </div>
              </div>
            ) : null}

            {docsInCollection.length === 0 ? (
              <div className="rounded-lg border border-dashed py-8 text-center">
                <FileText className="mx-auto mb-2 h-6 w-6 text-muted-foreground/60" />
                <p className="text-xs text-muted-foreground">
                  No documents in this collection yet.
                </p>
              </div>
            ) : (
              <ul className="space-y-2">
                {docsInCollection.map((doc) => (
                  <li key={doc.id}>
                    <Link
                      href={`/app/documents/${doc.id}`}
                      onClick={() => onOpenChange(false)}
                      className="flex items-center justify-between gap-3 rounded-lg border bg-card px-3 py-2.5 transition-colors hover:border-primary/40 hover:bg-muted/30"
                    >
                      <div className="min-w-0">
                        <p className="truncate text-sm font-medium">{doc.name}</p>
                        <p className="text-xs text-muted-foreground">
                          {formatBytes(doc.sizeBytes)} · {doc.chunkCount} chunks
                        </p>
                      </div>
                      <DocumentStatusBadge status={doc.status} />
                    </Link>
                  </li>
                ))}
              </ul>
            )}
          </div>
        </div>
      </SheetContent>
    </Sheet>
  );
}

function StatPill({
  label,
  value,
  icon: Icon,
}: {
  label: string;
  value: string;
  icon?: React.ComponentType<{ className?: string }>;
}) {
  return (
    <div className="rounded-lg border bg-muted/20 px-3.5 py-2.5">
      <p className="flex items-center gap-1.5 text-xs text-muted-foreground">
        {Icon ? <Icon className="h-3.5 w-3.5" /> : null}
        {label}
      </p>
      <p className="mt-1 text-base font-semibold tabular-nums">{value}</p>
    </div>
  );
}
