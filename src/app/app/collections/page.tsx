"use client";

import * as React from "react";
import { useRouter } from "next/navigation";
import {
  Building2,
  Eye,
  FolderOpen,
  FolderPlus,
  Lock,
  MoreHorizontal,
  Pencil,
  Search,
  Trash2,
  Users,
} from "lucide-react";
import { PageHeader } from "@/components/common/page-header";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { Card, CardContent } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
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
import { EmptyState } from "@/components/common/empty-state";
import { ErrorState } from "@/components/common/error-state";
import { CreateCollectionDialog } from "@/components/collections/create-collection-dialog";
import { EditCollectionDialog } from "@/components/collections/edit-collection-dialog";
import { CollectionDetailSheet } from "@/components/collections/collection-detail-sheet";
import { useCollections, useDeleteCollection } from "@/lib/queries";
import { useAuthStore } from "@/stores/ui";
import { formatBytes, formatNumber, timeAgo } from "@/lib/utils";
import type { Collection } from "@/lib/types";

const visibilityMeta = {
  everyone: { icon: Building2, label: "Everyone" },
  members: { icon: Users, label: "Members" },
  restricted: { icon: Lock, label: "Restricted" },
} as const;

export default function CollectionsPage() {
  const router = useRouter();
  const [open, setOpen] = React.useState(false);
  const [search, setSearch] = React.useState("");
  const [visibility, setVisibility] = React.useState<"all" | Collection["visibility"]>("all");
  const [detailTarget, setDetailTarget] = React.useState<Collection | null>(null);
  const [editTarget, setEditTarget] = React.useState<Collection | null>(null);
  const [deleteTarget, setDeleteTarget] = React.useState<Collection | null>(null);

  const collections = useCollections();
  const removeCollection = useDeleteCollection();
  const role = useAuthStore((state) => state.user?.role);
  const canManage = role === "owner" || role === "admin" || role === "manager";

  const filtered = (collections.data ?? []).filter((collection) => {
    const q = search.trim().toLowerCase();
    const matchesSearch =
      !q ||
      collection.name.toLowerCase().includes(q) ||
      collection.description.toLowerCase().includes(q) ||
      collection.owner.toLowerCase().includes(q);
    const matchesVisibility = visibility === "all" || collection.visibility === visibility;
    return matchesSearch && matchesVisibility;
  });

  // Keep detailTarget synchronized when query refreshes
  const activeDetail = detailTarget
    ? (collections.data ?? []).find((c) => c.id === detailTarget.id) ?? detailTarget
    : null;

  return (
    <div className="mx-auto w-full max-w-[1500px] space-y-6 p-4 sm:p-6 lg:p-8">
      <PageHeader
        title="Collections"
        description="Organize documents into permissioned knowledge areas the assistant can search."
        actions={
          canManage ? (
            <Button onClick={() => setOpen(true)}>
              <FolderPlus className="mr-2 h-4 w-4" />
              New collection
            </Button>
          ) : undefined
        }
      />

      <div className="flex flex-col gap-3 sm:flex-row sm:items-center">
        <div className="relative flex-1">
          <Search className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-muted-foreground" />
          <Input
            value={search}
            onChange={(event) => setSearch(event.target.value)}
            placeholder="Search collections by name, description or owner…"
            className="pl-9"
            aria-label="Search collections"
          />
        </div>
        <Select
          value={visibility}
          onValueChange={(value) => setVisibility(value as typeof visibility)}
        >
          <SelectTrigger className="w-full sm:w-44" aria-label="Filter by visibility">
            <SelectValue placeholder="Visibility" />
          </SelectTrigger>
          <SelectContent>
            <SelectItem value="all">All visibility</SelectItem>
            <SelectItem value="everyone">Everyone</SelectItem>
            <SelectItem value="members">Members</SelectItem>
            <SelectItem value="restricted">Restricted</SelectItem>
          </SelectContent>
        </Select>
      </div>

      {collections.isError ? (
        <ErrorState
          title="We couldn't load your collections"
          description="The collections service didn't respond."
          onRetry={() => void collections.refetch()}
        />
      ) : collections.isPending ? (
        <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-3">
          {Array.from({ length: 6 }).map((_, index) => (
            <div key={index} className="h-44 animate-pulse rounded-xl border bg-muted/40" />
          ))}
        </div>
      ) : filtered.length === 0 ? (
        <EmptyState
          icon={FolderOpen}
          title={search || visibility !== "all" ? "No matching collections" : "No collections yet"}
          description={
            search || visibility !== "all"
              ? "Try a different search term or clear the visibility filter."
              : "Collections group related documents and inherit a single permission set."
          }
          action={
            search || visibility !== "all" ? (
              <Button
                variant="outline"
                onClick={() => {
                  setSearch("");
                  setVisibility("all");
                }}
              >
                Clear filters
              </Button>
            ) : canManage ? (
              <Button onClick={() => setOpen(true)}>Create collection</Button>
            ) : undefined
          }
        />
      ) : (
        <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-3">
          {filtered.map((collection) => (
            <CollectionCard
              key={collection.id}
              collection={collection}
              canManage={canManage}
              onInspect={() => setDetailTarget(collection)}
              onOpenDocuments={() => router.push(`/app/documents?collection=${collection.id}`)}
              onEdit={() => setEditTarget(collection)}
              onDelete={() => setDeleteTarget(collection)}
            />
          ))}
        </div>
      )}

      <CreateCollectionDialog open={open} onOpenChange={setOpen} />
      <EditCollectionDialog
        collection={editTarget}
        onOpenChange={(next) => {
          if (!next) setEditTarget(null);
        }}
      />
      <CollectionDetailSheet
        collection={activeDetail}
        onOpenChange={(next) => {
          if (!next) setDetailTarget(null);
        }}
        onEdit={(collection) => setEditTarget(collection)}
        onDelete={(collection) => setDeleteTarget(collection)}
      />

      <AlertDialog
        open={Boolean(deleteTarget)}
        onOpenChange={(next) => {
          if (!next) setDeleteTarget(null);
        }}
      >
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>Delete “{deleteTarget?.name}”?</AlertDialogTitle>
            <AlertDialogDescription>
              The collection will be removed, while its documents are kept as unfiled in your
              organization.
            </AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel>Cancel</AlertDialogCancel>
            <AlertDialogAction
              className="bg-destructive text-white hover:bg-destructive/90"
              disabled={removeCollection.isPending}
              onClick={(event) => {
                event.preventDefault();
                if (!deleteTarget) return;
                removeCollection.mutate(deleteTarget.id, {
                  onSuccess: () => setDeleteTarget(null),
                });
              }}
            >
              {removeCollection.isPending ? "Deleting…" : "Delete collection"}
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </div>
  );
}

function CollectionCard({
  collection,
  canManage,
  onInspect,
  onOpenDocuments,
  onEdit,
  onDelete,
}: {
  collection: Collection;
  canManage: boolean;
  onInspect: () => void;
  onOpenDocuments: () => void;
  onEdit: () => void;
  onDelete: () => void;
}) {
  const meta = visibilityMeta[collection.visibility];
  const Icon = meta.icon;

  return (
    <Card className="group gap-0 py-0 transition-all hover:border-primary/40 hover:shadow-md">
      <CardContent className="p-5">
        <div className="flex items-start justify-between gap-3">
          <button
            type="button"
            onClick={onInspect}
            className="flex h-10 w-10 items-center justify-center rounded-lg transition-transform group-hover:scale-105"
            style={{ backgroundColor: `${collection.color}1a`, color: collection.color }}
            aria-label={`Inspect ${collection.name}`}
          >
            <FolderOpen className="h-5 w-5" />
          </button>

          <div className="flex items-center gap-1.5">
            <Badge variant="outline" className="gap-1.5 text-muted-foreground">
              <Icon className="h-3 w-3" />
              {meta.label}
            </Badge>

            <DropdownMenu>
              <DropdownMenuTrigger asChild>
                <Button
                  variant="ghost"
                  size="icon"
                  className="h-8 w-8 text-muted-foreground"
                  aria-label={`Actions for ${collection.name}`}
                >
                  <MoreHorizontal className="h-4 w-4" />
                </Button>
              </DropdownMenuTrigger>
              <DropdownMenuContent align="end" className="w-48">
                <DropdownMenuItem onClick={onInspect}>
                  <Eye className="mr-2 h-4 w-4" />
                  Details &amp; assign docs
                </DropdownMenuItem>
                <DropdownMenuItem onClick={onOpenDocuments}>
                  <FolderOpen className="mr-2 h-4 w-4" />
                  Open documents
                </DropdownMenuItem>
                {canManage ? (
                  <>
                    <DropdownMenuItem onClick={onEdit}>
                      <Pencil className="mr-2 h-4 w-4" />
                      Rename / edit
                    </DropdownMenuItem>
                    <DropdownMenuSeparator />
                    <DropdownMenuItem
                      className="text-destructive focus:text-destructive"
                      onClick={onDelete}
                    >
                      <Trash2 className="mr-2 h-4 w-4" />
                      Delete collection
                    </DropdownMenuItem>
                  </>
                ) : null}
              </DropdownMenuContent>
            </DropdownMenu>
          </div>
        </div>

        <button type="button" onClick={onInspect} className="mt-4 block w-full text-left">
          <h2 className="text-base font-semibold tracking-tight group-hover:text-primary">
            {collection.name}
          </h2>
          <p className="mt-1 line-clamp-2 min-h-10 text-sm text-muted-foreground">
            {collection.description || "No description"}
          </p>
        </button>

        <div className="mt-4 flex items-center justify-between border-t pt-3 text-xs text-muted-foreground">
          <span className="font-medium text-foreground">
            {formatNumber(collection.documentCount)} documents
            {collection.storageBytes ? ` · ${formatBytes(collection.storageBytes)}` : ""}
          </span>
          <span>{timeAgo(collection.updatedAt)}</span>
        </div>
        <p className="mt-2 text-xs text-muted-foreground">
          Owner · {collection.owner || "Workspace"}
        </p>
      </CardContent>
    </Card>
  );
}
