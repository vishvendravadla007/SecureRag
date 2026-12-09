"use client";

import * as React from "react";
import { RotateCcw, ShieldAlert, ShieldCheck, UserPlus, UserX } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Label } from "@/components/ui/label";
import { RadioGroup, RadioGroupItem } from "@/components/ui/radio-group";
import { Checkbox } from "@/components/ui/checkbox";
import { Badge } from "@/components/ui/badge";
import { Input } from "@/components/ui/input";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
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
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import {
  useDocumentPermissions,
  useDocumentRevocations,
  useGrantDocumentAccess,
  useRevokeDocumentAccess,
  useUpdateDocumentPermissions,
  useUsers,
} from "@/lib/queries";
import { useAuthStore } from "@/stores/ui";
import { roleLabels } from "@/lib/mock/users";
import { timeAgo } from "@/lib/utils";
import type { PermissionLevel, Role } from "@/lib/types";

type Scope = "members" | "roles" | "users";

const scopes: { value: Scope; label: string; description: string }[] = [
  {
    value: "members",
    label: "Organization members",
    description: "Every active member of this organization can read this document.",
  },
  {
    value: "roles",
    label: "Specific roles",
    description: "Restrict access to one or more roles.",
  },
  {
    value: "users",
    label: "Specific users",
    description: "Grant access to named individuals only.",
  },
];

const roleOptions: Role[] = ["admin", "manager", "member", "viewer"];

export function DocumentPermissions({ documentId }: { documentId: string }) {
  const policy = useDocumentPermissions(documentId);
  const users = useUsers();
  const mutation = useUpdateDocumentPermissions();
  const currentRole = useAuthStore((state) => state.user?.role);
  const canManage =
    currentRole === "owner" || currentRole === "admin" || currentRole === "manager";
  const revocations = useDocumentRevocations(documentId, canManage);
  const revokeMutation = useRevokeDocumentAccess();
  const grantMutation = useGrantDocumentAccess();

  const [scope, setScope] = React.useState<Scope>("members");
  const [roles, setRoles] = React.useState<Role[]>([]);
  const [selectedUsers, setSelectedUsers] = React.useState<string[]>([]);
  const [loadedPolicy, setLoadedPolicy] = React.useState<string | null>(null);
  const [grantUserId, setGrantUserId] = React.useState<string>("");
  const [grantLevel, setGrantLevel] = React.useState<PermissionLevel>("READ");
  const [revokeTarget, setRevokeTarget] = React.useState<{
    userId: string;
    label: string;
  } | null>(null);
  const [revokeReason, setRevokeReason] = React.useState("");

  React.useEffect(() => {
    const data = policy.data;
    if (!data) return;
    // Hydrate the form once per fetched policy (including after a save).
    setScope(data.scope === "roles" || data.scope === "users" ? data.scope : "members");
    setRoles(data.scope === "roles" ? (data.targets as Role[]) : []);
    setSelectedUsers(data.scope === "users" ? data.targets : []);
    setLoadedPolicy(JSON.stringify(data));
  }, [policy.data]);

  const toggle = <T,>(list: T[], value: T): T[] =>
    list.includes(value) ? list.filter((item) => item !== value) : [...list, value];

  const save = () => {
    mutation.mutate({
      id: documentId,
      scope,
      targets: scope === "roles" ? roles : scope === "users" ? selectedUsers : [],
    });
  };

  const selectableUsers = (users.data ?? []).filter((user) => user.status !== "disabled");
  const missingSelection =
    (scope === "roles" && roles.length === 0) ||
    (scope === "users" && selectedUsers.length === 0);

  if (policy.isError) {
    return (
      <p className="text-sm text-muted-foreground" role="alert">
        We couldn&apos;t load this document&apos;s access policy. Refresh the page and try again.
      </p>
    );
  }

  if (policy.isPending || !loadedPolicy) {
    return <div className="h-40 animate-pulse rounded-lg border bg-muted/40" />;
  }

  if (!canManage) {
    return (
      <div className="space-y-3 text-sm">
        <p className="text-muted-foreground">
          Only owners, admins and managers can change document access. The current policy is shown
          below.
        </p>
        <Badge variant="secondary" className="font-normal">
          {scope === "members"
            ? "All organization members"
            : scope === "roles"
              ? `Roles: ${roles.map((role) => roleLabels[role]).join(", ") || "none"}`
              : `${selectedUsers.length} named user(s)`}
        </Badge>
      </div>
    );
  }

  return (
    <div className="space-y-6">
      <div className="space-y-3">
        <div>
          <h3 className="text-sm font-semibold">Who can access this document?</h3>
          <p className="mt-1 text-sm text-muted-foreground">
            The backend enforces this policy for search and chat. Saving replaces the current
            grants and is recorded in the audit log.
          </p>
        </div>

        <RadioGroup
          value={scope}
          onValueChange={(value) => setScope(value as Scope)}
          className="gap-2"
          aria-label="Document access scope"
        >
          {scopes.map((option) => (
            <label
              key={option.value}
              className="flex cursor-pointer items-start gap-3 rounded-lg border p-3.5 transition-colors hover:bg-muted/50 has-[button[data-state=checked]]:border-primary/50 has-[button[data-state=checked]]:bg-primary/5"
            >
              <RadioGroupItem
                value={option.value}
                id={`scope-${option.value}`}
                className="mt-0.5"
              />
              <span className="min-w-0">
                <span className="block text-sm font-medium">{option.label}</span>
                <span className="block text-xs text-muted-foreground">{option.description}</span>
              </span>
            </label>
          ))}
        </RadioGroup>
      </div>

      {scope === "roles" ? (
        <div className="space-y-2.5 rounded-lg border p-4">
          <Label className="text-sm font-semibold">Roles with access</Label>
          <div className="grid gap-2.5 sm:grid-cols-2">
            {roleOptions.map((role) => (
              <label key={role} className="flex items-center gap-2.5 text-sm">
                <Checkbox
                  checked={roles.includes(role)}
                  onCheckedChange={() => setRoles((current) => toggle(current, role))}
                />
                <span className="capitalize">{roleLabels[role]}</span>
              </label>
            ))}
          </div>
        </div>
      ) : null}

      {scope === "users" ? (
        <div className="space-y-2.5 rounded-lg border p-4">
          <Label className="text-sm font-semibold">Users with access</Label>
          {users.isPending ? (
            <p className="text-sm text-muted-foreground">Loading organization members…</p>
          ) : users.isError ? (
            <p className="text-sm text-destructive" role="alert">
              Couldn&apos;t load organization members.
            </p>
          ) : selectableUsers.length === 0 ? (
            <p className="text-sm text-muted-foreground">No active members found.</p>
          ) : (
            <div className="grid gap-2.5 sm:grid-cols-2">
              {selectableUsers.map((user) => (
                <label key={user.id} className="flex items-center gap-2.5 text-sm">
                  <Checkbox
                    checked={selectedUsers.includes(user.id)}
                    onCheckedChange={() =>
                      setSelectedUsers((current) => toggle(current, user.id))
                    }
                  />
                  <span className="min-w-0">
                    <span className="block truncate">{user.name}</span>
                    <span className="block truncate text-xs text-muted-foreground">
                      {user.email}
                    </span>
                  </span>
                </label>
              ))}
            </div>
          )}
        </div>
      ) : null}

      <div className="flex flex-wrap items-center gap-3">
        <Button
          onClick={save}
          disabled={mutation.isPending || missingSelection || users.isPending}
        >
          {mutation.isPending ? "Saving…" : "Save permissions"}
        </Button>
        {missingSelection ? (
          <p className="text-xs text-warning" role="status">
            Select at least one {scope === "roles" ? "role" : "user"} before saving.
          </p>
        ) : (
          <p className="text-xs text-muted-foreground">
            Changes take effect for the next search or chat request.
          </p>
        )}
      </div>

      {/* RELE Individual Access & Revocation Management */}
      <div className="space-y-4 border-t pt-6">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div>
            <h3 className="flex items-center gap-2 text-sm font-semibold">
              <ShieldCheck className="h-4 w-4 text-primary" />
              User Access &amp; Revocation Ledger
            </h3>
            <p className="mt-1 text-xs text-muted-foreground">
              Revoking a user blocks document retrieval, vector/lexical search, and unvalidated
              cached answers immediately while preserving shared embeddings for other users.
            </p>
          </div>
          {revocations.data?.events?.[0] ? (
            <Badge
              variant={
                revocations.data.events[0].status === "COMPLETED"
                  ? "outline"
                  : revocations.data.events[0].status === "FAILED"
                    ? "destructive"
                    : "secondary"
              }
              className="text-[11px]"
            >
              Outbox: {revocations.data.events[0].status}
            </Badge>
          ) : null}
        </div>

        {/* Direct User Grant / Restore Form */}
        <div className="flex flex-col gap-2 rounded-lg border bg-muted/20 p-3 sm:flex-row sm:items-end">
          <div className="min-w-0 flex-1 space-y-1">
            <Label htmlFor="rele-grant-user" className="text-xs text-muted-foreground">
              Member
            </Label>
            <Select value={grantUserId} onValueChange={setGrantUserId}>
              <SelectTrigger id="rele-grant-user" aria-label="Select member to grant or revoke">
                <SelectValue placeholder="Choose a member…" />
              </SelectTrigger>
              <SelectContent>
                {selectableUsers.map((u) => (
                  <SelectItem key={u.id} value={u.id}>
                    {u.name} ({u.email})
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </div>

          <div className="w-full space-y-1 sm:w-32">
            <Label htmlFor="rele-grant-level" className="text-xs text-muted-foreground">
              Level
            </Label>
            <Select
              value={grantLevel}
              onValueChange={(value) => setGrantLevel(value as PermissionLevel)}
            >
              <SelectTrigger id="rele-grant-level" aria-label="Permission level">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="READ">READ</SelectItem>
                <SelectItem value="WRITE">WRITE</SelectItem>
                <SelectItem value="ADMIN">ADMIN</SelectItem>
              </SelectContent>
            </Select>
          </div>

          <div className="flex gap-2">
            <Button
              type="button"
              variant="secondary"
              size="sm"
              className="h-9 gap-1.5"
              disabled={!grantUserId || grantMutation.isPending}
              onClick={() => {
                if (!grantUserId) return;
                grantMutation.mutate({
                  id: documentId,
                  userId: grantUserId,
                  permissionLevel: grantLevel,
                });
              }}
            >
              <UserPlus className="h-3.5 w-3.5" />
              Grant access
            </Button>
            <Button
              type="button"
              variant="destructive"
              size="sm"
              className="h-9 gap-1.5"
              disabled={!grantUserId || revokeMutation.isPending}
              onClick={() => {
                const picked = selectableUsers.find((u) => u.id === grantUserId);
                if (!picked) return;
                setRevokeReason("");
                setRevokeTarget({ userId: picked.id, label: picked.name || picked.email });
              }}
            >
              <UserX className="h-3.5 w-3.5" />
              Revoke access
            </Button>
          </div>
        </div>

        {/* Access Entries Table */}
        {revocations.isPending ? (
          <div className="h-24 animate-pulse rounded-lg border bg-muted/40" />
        ) : (revocations.data?.entries ?? []).length === 0 ? (
          <p className="text-xs text-muted-foreground">
            No explicit user grants or revocations recorded yet.
          </p>
        ) : (
          <div className="overflow-x-auto rounded-lg border">
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead>Principal</TableHead>
                  <TableHead>Level</TableHead>
                  <TableHead>Status</TableHead>
                  <TableHead>Updated</TableHead>
                  <TableHead>Sync</TableHead>
                  <TableHead className="text-right">Action</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {(revocations.data?.entries ?? []).map((entry) => (
                  <TableRow key={entry.id}>
                    <TableCell className="text-xs">
                      {entry.userName ? (
                        <div>
                          <p className="font-medium">{entry.userName}</p>
                          <p className="text-muted-foreground">{entry.userEmail}</p>
                        </div>
                      ) : entry.role ? (
                        <span className="capitalize">Role: {entry.role}</span>
                      ) : (
                        <span>All organization members</span>
                      )}
                      {entry.revocationReason ? (
                        <p className="mt-0.5 text-[11px] text-destructive">
                          Reason: {entry.revocationReason}
                        </p>
                      ) : null}
                    </TableCell>
                    <TableCell className="text-xs font-mono">
                      {entry.permissionLevel}
                    </TableCell>
                    <TableCell>
                      <Badge
                        variant={entry.status === "REVOKED" ? "destructive" : "secondary"}
                        className="text-[11px]"
                      >
                        {entry.status}
                      </Badge>
                    </TableCell>
                    <TableCell className="text-xs text-muted-foreground">
                      {entry.revokedAt
                        ? `Revoked ${timeAgo(entry.revokedAt)}`
                        : `Granted ${timeAgo(entry.grantedAt)}`}
                    </TableCell>
                    <TableCell className="text-xs">
                      {entry.latestSyncStatus ? (
                        <Badge
                          variant={
                            entry.latestSyncStatus === "COMPLETED"
                              ? "outline"
                              : entry.latestSyncStatus === "FAILED"
                                ? "destructive"
                                : "secondary"
                          }
                          className="text-[10px]"
                        >
                          {entry.latestSyncStatus}
                        </Badge>
                      ) : (
                        <span className="text-muted-foreground">—</span>
                      )}
                    </TableCell>
                    <TableCell className="text-right">
                      {entry.userId ? (
                        entry.status === "ACTIVE" ? (
                          <Button
                            type="button"
                            variant="ghost"
                            size="sm"
                            className="h-7 text-xs text-destructive hover:text-destructive"
                            onClick={() => {
                              setRevokeReason("");
                              setRevokeTarget({
                                userId: entry.userId!,
                                label: entry.userName || entry.userEmail || entry.userId!,
                              });
                            }}
                          >
                            Revoke
                          </Button>
                        ) : (
                          <Button
                            type="button"
                            variant="ghost"
                            size="sm"
                            className="h-7 gap-1 text-xs"
                            disabled={grantMutation.isPending}
                            onClick={() =>
                              grantMutation.mutate({
                                id: documentId,
                                userId: entry.userId!,
                                permissionLevel: entry.permissionLevel,
                              })
                            }
                          >
                            <RotateCcw className="h-3 w-3" />
                            Restore
                          </Button>
                        )
                      ) : null}
                    </TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          </div>
        )}
      </div>

      {/* Revoke Confirmation Dialog */}
      <AlertDialog
        open={Boolean(revokeTarget)}
        onOpenChange={(open) => !open && setRevokeTarget(null)}
      >
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle className="flex items-center gap-2">
              <ShieldAlert className="h-4 w-4 text-destructive" />
              Revoke document access?
            </AlertDialogTitle>
            <AlertDialogDescription>
              <strong>{revokeTarget?.label}</strong> will immediately lose access to this document,
              its search results, vector/lexical retrieval chunks, and unvalidated historical answers.
              Other authorized users will keep access.
            </AlertDialogDescription>
          </AlertDialogHeader>
          <div className="space-y-1.5">
            <Label htmlFor="revoke-reason-input" className="text-xs">
              Revocation reason (optional, logged to audit trail)
            </Label>
            <Input
              id="revoke-reason-input"
              placeholder="e.g. Project transfer or access review"
              value={revokeReason}
              onChange={(event) => setRevokeReason(event.target.value)}
            />
          </div>
          <AlertDialogFooter>
            <AlertDialogCancel>Cancel</AlertDialogCancel>
            <AlertDialogAction
              className="bg-destructive text-destructive-foreground hover:bg-destructive/90"
              disabled={revokeMutation.isPending}
              onClick={() => {
                if (!revokeTarget) return;
                revokeMutation.mutate({
                  id: documentId,
                  userId: revokeTarget.userId,
                  reason: revokeReason.trim() || undefined,
                });
                setRevokeTarget(null);
              }}
            >
              Confirm revocation
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </div>
  );
}
