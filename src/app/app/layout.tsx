"use client";

import * as React from "react";
import { useEffect } from "react";
import { useRouter } from "next/navigation";
import { useQueryClient } from "@tanstack/react-query";
import { AppShell } from "@/components/layout/app-shell";
import { useAuthStore, useUIStore } from "@/stores/ui";
import { getMe } from "@/lib/api/auth";

export default function AppLayout({ children }: { children: React.ReactNode }) {
  const router = useRouter();
  const queryClient = useQueryClient();
  const user = useAuthStore((state) => state.user);
  const authLogin = useAuthStore((state) => state.login);
  const [hydrating, setHydrating] = React.useState(true);
  const [slowLoad, setSlowLoad] = React.useState(false);

  React.useEffect(() => {
    if (!hydrating) return;
    const timer = window.setTimeout(() => setSlowLoad(true), 5000);
    return () => window.clearTimeout(timer);
  }, [hydrating]);

  useEffect(() => {
    // Always revalidate against the server, even when a user is persisted:
    // localStorage is only a cache, and this also refreshes the in-memory
    // access token used for the Bearer fallback.
    let cancelled = false;
    (async () => {
      try {
        const session = await getMe();
        if (cancelled) return;
        const previousOrg = useUIStore.getState().activeOrganizationId;
        const previousUser = useAuthStore.getState().user?.id;
        if (
          (previousOrg && previousOrg !== session.user.organizationId) ||
          (previousUser && previousUser !== session.user.id)
        ) {
          queryClient.clear();
        }
        authLogin(session.user, session.organizations);
        useUIStore.getState().setActiveOrganization(session.user.organizationId);
      } catch {
        if (cancelled) return;
        queryClient.clear();
        useAuthStore.getState().logout();
        router.replace("/login");
      } finally {
        if (!cancelled) setHydrating(false);
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [router, authLogin, queryClient]);

  if (hydrating || !user) {
    return (
      <div className="flex min-h-screen items-center justify-center bg-background">
        <div className="flex flex-col items-center gap-3">
          <span
            className="h-6 w-6 animate-spin rounded-full border-2 border-primary border-t-transparent"
            aria-hidden="true"
          />
          <p className="text-sm text-muted-foreground">Loading your workspace…</p>
          {slowLoad ? (
            <p className="text-xs text-muted-foreground">
              Connecting to the workspace server… this may take a few seconds if waking up.
            </p>
          ) : null}
        </div>
      </div>
    );
  }

  return <AppShell>{children}</AppShell>;
}


