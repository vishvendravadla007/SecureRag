"use client";

import { Check, Minus } from "lucide-react";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { Badge } from "@/components/ui/badge";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { permissionLabels, permissionMatrix as matrix } from "@/lib/mock/settings";
import { roleLabels } from "@/lib/mock/users";
import type { PermissionKey, Role } from "@/lib/types";

const roles: Role[] = ["owner", "admin", "manager", "member", "viewer"];

/**
 * Read-only reference. The backend owns authorization; this matrix mirrors the
 * server's role hierarchy so users can see what each role can do. Editing role
 * capabilities is not exposed by the API, so the UI must not pretend to save.
 */
export function PermissionMatrix() {
  const enabledCount = (role: Role) =>
    (Object.keys(matrix) as PermissionKey[]).filter((key) => matrix[key][role]).length;

  return (
    <Card>
      <CardHeader className="flex-row flex-wrap items-start justify-between gap-4 space-y-0">
        <div className="space-y-1.5">
          <CardTitle className="text-base font-semibold">Permission matrix</CardTitle>
          <CardDescription>
            Read-only reference of the capabilities enforced by the backend for each role.
          </CardDescription>
        </div>
        <Badge variant="outline" className="text-muted-foreground">
          Read-only
        </Badge>
      </CardHeader>

      <CardContent className="space-y-5">
        <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-5">
          {roles.map((role) => (
            <div
              key={role}
              className="rounded-lg border bg-muted/30 px-3.5 py-3 text-center"
            >
              <p className="text-sm font-semibold capitalize">{roleLabels[role]}</p>
              <p className="mt-0.5 text-xs text-muted-foreground">
                {enabledCount(role)} of {Object.keys(matrix).length} permissions
              </p>
            </div>
          ))}
        </div>

        <div className="overflow-x-auto rounded-lg border">
          <Table>
            <TableHeader>
              <TableRow className="hover:bg-transparent">
                <TableHead className="min-w-[220px]">Permission</TableHead>
                {roles.map((role) => (
                  <TableHead key={role} className="w-24 text-center capitalize">
                    {roleLabels[role]}
                  </TableHead>
                ))}
              </TableRow>
            </TableHeader>
            <TableBody>
              {(Object.keys(permissionLabels) as PermissionKey[]).map((permission) => (
                <TableRow key={permission}>
                  <TableCell className="font-medium">
                    {permissionLabels[permission]}
                  </TableCell>
                  {roles.map((role) => {
                    const granted = matrix[permission][role];
                    return (
                      <TableCell key={role} className="text-center">
                        {granted ? (
                          <Check
                            className="mx-auto h-4 w-4 text-success"
                            aria-label={`${permissionLabels[permission]} granted to ${roleLabels[role]}`}
                          />
                        ) : (
                          <Minus
                            className="mx-auto h-4 w-4 text-muted-foreground"
                            aria-label={`${permissionLabels[permission]} not granted to ${roleLabels[role]}`}
                          />
                        )}
                      </TableCell>
                    );
                  })}
                </TableRow>
              ))}
            </TableBody>
          </Table>
        </div>

        <div className="flex flex-wrap items-center gap-4 text-xs text-muted-foreground">
          <span className="inline-flex items-center gap-1.5">
            <Check className="h-3.5 w-3.5 text-success" /> Granted
          </span>
          <span className="inline-flex items-center gap-1.5">
            <Minus className="h-3.5 w-3.5" /> Not granted
          </span>
        </div>
      </CardContent>
    </Card>
  );
}
