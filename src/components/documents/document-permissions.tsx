"use client";

import * as React from "react";
import { Button } from "@/components/ui/button";
import { Label } from "@/components/ui/label";
import { RadioGroup, RadioGroupItem } from "@/components/ui/radio-group";
import { Checkbox } from "@/components/ui/checkbox";
import { Badge } from "@/components/ui/badge";
import {
  useDocumentPermissions,
  useUpdateDocumentPermissions,
  useUsers,
} from "@/lib/queries";
import { useAuthStore } from "@/stores/ui";
import { roleLabels } from "@/lib/mock/users";
import type { Role } from "@/lib/types";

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

  const [scope, setScope] = React.useState<Scope>("members");
  const [roles, setRoles] = React.useState<Role[]>([]);
  const [selectedUsers, setSelectedUsers] = React.useState<string[]>([]);
  const [loadedPolicy, setLoadedPolicy] = React.useState<string | null>(null);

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
    </div>
  );
}
