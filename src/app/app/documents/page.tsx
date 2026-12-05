"use client";

import * as React from "react";
import { useSearchParams } from "next/navigation";
import { toast } from "sonner";
import { FileText, FolderPlus, Upload } from "lucide-react";
import { PageHeader } from "@/components/common/page-header";
import { Button } from "@/components/ui/button";
import { EmptyState } from "@/components/common/empty-state";
import { ErrorState } from "@/components/common/error-state";
import {
  DocumentFilters,
  emptyFilterState,
  type DocumentFilterState,
} from "@/components/documents/document-filters";
import { DocumentTable } from "@/components/documents/document-table";
import { UploadDialog } from "@/components/documents/upload-dialog";
import { CreateCollectionDialog } from "@/components/collections/create-collection-dialog";
import {
  useCollections,
  useDeleteDocument,
  useDocuments,
  useUpdateDocument,
} from "@/lib/queries";
import { useDebounce } from "@/hooks/use-client";
import { downloadDocument } from "@/lib/api/documents";
import { saveBlob } from "@/lib/download";
import type { DocumentRecord } from "@/lib/types";
import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from "@/components/ui/alert-dialog";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Label } from "@/components/ui/label";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";

export default function DocumentsPage() {
  return (
    <React.Suspense
      fallback={
        <div className="mx-auto w-full max-w-[1500px] space-y-5 p-4 sm:p-6 lg:p-8">
          <div className="h-9 w-40 animate-pulse rounded-md bg-muted" />
          <div className="h-28 w-full animate-pulse rounded-xl bg-muted" />
          <div className="h-96 w-full animate-pulse rounded-xl bg-muted" />
        </div>
      }
    >
      <DocumentsContent />
    </React.Suspense>
  );
}

function DocumentsContent() {
  const searchParams = useSearchParams();
  const initialCollection = searchParams.get("collection") ?? "all";

  const [filters, setFilters] = React.useState<DocumentFilterState>({
    ...emptyFilterState,
    collectionId: initialCollection,
  });
  const [uploadOpen, setUploadOpen] = React.useState(false);
  const [collectionDialogOpen, setCollectionDialogOpen] = React.useState(false);
  const [pendingDelete, setPendingDelete] = React.useState<DocumentRecord | null>(null);
  const [pendingMove, setPendingMove] = React.useState<DocumentRecord | null>(null);
  const [targetCollectionId, setTargetCollectionId] = React.useState("");
  const [page, setPage] = React.useState(1);
  const [pageSize, setPageSize] = React.useState(10);

  React.useEffect(() => {
    const paramCollection = searchParams.get("collection") ?? "all";
    setFilters((current) =>
      current.collectionId === paramCollection
        ? current
        : { ...current, collectionId: paramCollection },
    );
  }, [searchParams]);

  const debouncedSearch = useDebounce(filters.search, 300);
  const collections = useCollections();

  const queryFilters = {
    search: debouncedSearch || undefined,
    collectionId: filters.collectionId,
    department: filters.department,
    classification: filters.classification,
    fileType: filters.fileType,
    status: filters.status,
  };

  const documents = useDocuments(queryFilters);
  const deleteDocument = useDeleteDocument();
  const updateDocument = useUpdateDocument();

  const applyDateFilter = (list: DocumentRecord[]) => {
    if (filters.uploaded === "any") return list;
    const windowMs =
      filters.uploaded === "24h"
        ? 86_400_000
        : filters.uploaded === "7d"
          ? 7 * 86_400_000
          : 30 * 86_400_000;
    const cutoff = Date.now() - windowMs;
    return list.filter((doc) => new Date(doc.createdAt).getTime() >= cutoff);
  };

  const visibleDocuments = applyDateFilter(documents.data ?? []);
  const totalPages = Math.max(1, Math.ceil(visibleDocuments.length / pageSize));
  const currentPage = Math.min(page, totalPages);
  const pagedDocuments = visibleDocuments.slice(
    (currentPage - 1) * pageSize,
    currentPage * pageSize,
  );
  const rangeStart = visibleDocuments.length === 0 ? 0 : (currentPage - 1) * pageSize + 1;
  const rangeEnd = Math.min(currentPage * pageSize, visibleDocuments.length);

  React.useEffect(() => {
    setPage(1);
  }, [filters, pageSize]);
  const hasActiveFilters = Boolean(
    filters.search ||
      filters.collectionId !== "all" ||
      filters.department !== "all" ||
      filters.classification !== "all" ||
      filters.fileType !== "all" ||
      filters.status !== "all" ||
      filters.uploaded !== "any",
  );

  const openMoveDialog = (document: DocumentRecord) => {
    setPendingMove(document);
    setTargetCollectionId(document.collectionId ?? "");
  };

  const handleMove = () => {
    if (!pendingMove || !targetCollectionId) return;
    updateDocument.mutate([pendingMove.id, { collectionId: targetCollectionId }], {
      onSuccess: () => {
        toast.success(`Moved “${pendingMove.name}” to selected collection.`);
        setPendingMove(null);
      },
      onError: (error) => toast.error(error.message || "Could not move document."),
    });
  };

  const handleDelete = () => {
    if (!pendingDelete) return;
    deleteDocument.mutate(pendingDelete.id, {
      onSuccess: () => {
        toast.success(`“${pendingDelete.name}” deleted.`);
        setPendingDelete(null);
      },
      onError: (error) => toast.error(error.message || "Failed to delete document."),
    });
  };

  const handleArchive = (document: DocumentRecord) => {
    updateDocument.mutate(
      [document.id, { status: "archived" }],
      { onSuccess: () => toast.success(`“${document.name}” archived.`) },
    );
  };

  const handleDownload = async (document: DocumentRecord) => {
    try {
      const blob = await downloadDocument(document.id);
      saveBlob(blob, document.name);
      toast.success("Download started.");
    } catch (error) {
      toast.error(error instanceof Error ? error.message : "Download failed.");
    }
  };

  return (
    <div className="mx-auto w-full max-w-[1500px] space-y-5 p-4 sm:p-6 lg:p-8">
      <PageHeader
        title="Documents"
        description="Upload, classify and control access to your organization's knowledge."
        actions={
          <>
            <Button variant="outline" onClick={() => setCollectionDialogOpen(true)}>
              <FolderPlus className="mr-2 h-4 w-4" />
              New collection
            </Button>
            <Button onClick={() => setUploadOpen(true)}>
              <Upload className="mr-2 h-4 w-4" />
              Upload documents
            </Button>
          </>
        }
      />

      <DocumentFilters
        value={filters}
        onChange={setFilters}
        collections={collections.data ?? []}
      />

      <div className="overflow-hidden rounded-xl border bg-card">
        {documents.isError ? (
          <div className="p-6">
            <ErrorState
              title="We couldn't load your documents"
              description="The documents service didn't respond. Your files are safe."
              onRetry={() => void documents.refetch()}
            />
          </div>
        ) : (
          <DocumentTable
            documents={pagedDocuments}
            isPending={documents.isPending}
            onDelete={setPendingDelete}
            onArchive={handleArchive}
            onDownload={(document) => void handleDownload(document)}
            onAssignCollection={openMoveDialog}
            emptyState={
              <div className="p-6">
                <EmptyState
                  icon={FileText}
                  title={hasActiveFilters ? "No matching documents" : "No documents yet"}
                  description={
                    hasActiveFilters
                      ? "Try adjusting your search or clearing the active filters."
                      : "Upload your organization's first document to start building your knowledge base."
                  }
                  action={
                    hasActiveFilters ? (
                      <Button variant="outline" onClick={() => setFilters({ ...emptyFilterState })}>
                        Clear filters
                      </Button>
                    ) : (
                      <Button onClick={() => setUploadOpen(true)}>
                        <Upload className="mr-2 h-4 w-4" />
                        Upload document
                      </Button>
                    )
                  }
                />
              </div>
            }
          />
        )}
      </div>

      {visibleDocuments.length > 0 ? (
        <div
          className="flex flex-wrap items-center justify-between gap-3 rounded-xl border bg-card px-4 py-3 text-sm"
          aria-label="Documents pagination"
        >
          <p className="text-muted-foreground tabular-nums">
            Showing <span className="font-medium text-foreground">{rangeStart}</span>–
            <span className="font-medium text-foreground">{rangeEnd}</span> of{" "}
            <span className="font-medium text-foreground">{visibleDocuments.length}</span> documents
          </p>
          <div className="flex flex-wrap items-center gap-2">
            <Select
              value={String(pageSize)}
              onValueChange={(value) => setPageSize(Number(value))}
            >
              <SelectTrigger className="h-8 w-[110px] text-xs" aria-label="Rows per page">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="10">10 / page</SelectItem>
                <SelectItem value="20">20 / page</SelectItem>
                <SelectItem value="50">50 / page</SelectItem>
              </SelectContent>
            </Select>
            <Button
              variant="outline"
              size="sm"
              onClick={() => setPage((p) => Math.max(1, p - 1))}
              disabled={currentPage <= 1}
              aria-label="Previous page"
            >
              Previous
            </Button>
            <span className="px-2 text-xs tabular-nums text-muted-foreground">
              Page {currentPage} of {totalPages}
            </span>
            <Button
              variant="outline"
              size="sm"
              onClick={() => setPage((p) => Math.min(totalPages, p + 1))}
              disabled={currentPage >= totalPages}
              aria-label="Next page"
            >
              Next
            </Button>
          </div>
        </div>
      ) : null}

      <UploadDialog
        open={uploadOpen}
        onOpenChange={setUploadOpen}
        onUploaded={() => void documents.refetch()}
      />
      <CreateCollectionDialog open={collectionDialogOpen} onOpenChange={setCollectionDialogOpen} />

      <Dialog
        open={Boolean(pendingMove)}
        onOpenChange={(open) => {
          if (!open) setPendingMove(null);
        }}
      >
        <DialogContent className="max-w-md">
          <DialogHeader>
            <DialogTitle>Move to collection</DialogTitle>
            <DialogDescription>
              Assign “{pendingMove?.name}” to a collection in your organization.
            </DialogDescription>
          </DialogHeader>
          <div className="space-y-2 py-2">
            <Label htmlFor="move-doc-collection">Destination collection</Label>
            <Select value={targetCollectionId} onValueChange={setTargetCollectionId}>
              <SelectTrigger id="move-doc-collection" aria-label="Destination collection">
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
          <DialogFooter>
            <Button variant="outline" onClick={() => setPendingMove(null)}>
              Cancel
            </Button>
            <Button
              disabled={
                !targetCollectionId ||
                targetCollectionId === pendingMove?.collectionId ||
                updateDocument.isPending
              }
              onClick={handleMove}
            >
              {updateDocument.isPending ? "Moving…" : "Move document"}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      <AlertDialog
        open={Boolean(pendingDelete)}
        onOpenChange={(open) => {
          if (!open) setPendingDelete(null);
        }}
      >
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>Delete this document?</AlertDialogTitle>
            <AlertDialogDescription>
              “{pendingDelete?.name}” will be permanently removed along with its indexed chunks.
              Answers that cite this document will no longer reference it.
            </AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel>Cancel</AlertDialogCancel>
            <AlertDialogAction
              onClick={(event) => {
                event.preventDefault();
                handleDelete();
              }}
              className="bg-destructive text-white hover:bg-destructive/90"
            >
              Delete document
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </div>
  );
}
