"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import {
  AlertTriangle,
  ArrowUpRight,
  CheckCircle2,
  FileText,
  FolderKanban,
  FolderOpen,
  HardDrive,
  MessageSquareQuote,
  Sparkles,
  Upload,
  Users,
} from "lucide-react";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { PageHeader } from "@/components/common/page-header";
import { StatCard } from "@/components/dashboard/stat-card";
import { QueryActivityChart } from "@/components/dashboard/query-activity-chart";
import { RetrievalPerformanceGrid } from "@/components/dashboard/retrieval-performance";
import { RecentActivity } from "@/components/dashboard/recent-activity";
import { StatCardsSkeleton, CardSkeleton } from "@/components/common/skeletons";
import { ErrorState } from "@/components/common/error-state";
import { SecurityIndicator } from "@/components/common/security-indicators";
import { useCollections, useDashboard } from "@/lib/queries";
import { ApiError, USE_MOCKS } from "@/lib/api/client";
import { formatNumber, greetingFor, greetingName, timeAgo } from "@/lib/utils";
import { useAuthStore } from "@/stores/ui";

function dashboardErrorDescription(error: unknown): string {
  if (error instanceof ApiError) {
    if (error.status >= 500) {
      return `The analytics service returned a server error (${error.status}). Try again in a moment.`;
    }
    if (error.status === 401 || error.status === 403) {
      return "Your workspace session could not access analytics. Refresh or sign in again.";
    }
    if (error.status > 0) {
      return `${error.message} (HTTP ${error.status}).`;
    }
  }
  return "The analytics service didn't respond in time (it may still be waking up). Your data is safe — try again in a moment.";
}

export default function DashboardPage() {
  const router = useRouter();
  const user = useAuthStore((state) => state.user);
  const { data, isPending, isError, isFetching, error, refetch } = useDashboard();
  const collections = useCollections();

  const processedCount = data?.stats.processedDocuments?.value ?? 0;
  const failedCount = data?.stats.failedDocuments?.value ?? 0;
  const collectionsCount = data?.stats.collections?.value ?? collections.data?.length ?? 0;
  const storageValue = data?.stats.storage.value ?? 0;
  const storageQuota = data?.stats.storage.quota ?? 10;

  return (
    <div className="mx-auto w-full max-w-[1500px] space-y-6 p-4 sm:p-6 lg:p-8">
      <PageHeader
        title={`${greetingFor()}, ${greetingName(user?.name)}`}
        description="Real-time overview of your organization's documents, retrieval quality, and security posture."
        actions={
          <>
            <Button variant="outline" onClick={() => router.push("/app/documents")}>
              <Upload className="mr-2 h-4 w-4" />
              Upload documents
            </Button>
            <Button onClick={() => router.push("/app/chat")}>
              <Sparkles className="mr-2 h-4 w-4" />
              Ask the assistant
            </Button>
          </>
        }
      />

      <div className="flex flex-wrap items-center gap-2">
        <SecurityIndicator label="Organization isolated" />
        <SecurityIndicator label="Secure connection" />
        <SecurityIndicator label="Access controlled" />
        <SecurityIndicator label="Citations enabled" />
      </div>

      {isError ? (
        <ErrorState
          title="We couldn't load your dashboard"
          description={dashboardErrorDescription(error)}
          isRetrying={isFetching}
          onRetry={() => {
            void refetch();
            if (collections.isError) void collections.refetch();
          }}
        />
      ) : isPending || !data ? (
        <StatCardsSkeleton />
      ) : (
        <div className="space-y-4">
          <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-4">
            <StatCard
              label="Total documents"
              value={formatNumber(data.stats.documents.value)}
              icon={FileText}
              delta={data.stats.documents.delta}
              deltaLabel="vs. prior week"
              hint={`${formatNumber(processedCount)} ready · ${formatNumber(failedCount)} failed`}
            />
            <StatCard
              label="Total collections"
              value={formatNumber(collectionsCount)}
              icon={FolderKanban}
              hint="knowledge areas"
            />
            <StatCard
              label="Total queries"
              value={formatNumber(data.stats.queries.value)}
              icon={MessageSquareQuote}
              delta={data.stats.queries.delta}
              deltaLabel="vs. prior week"
            />
            <StatCard
              label="Storage usage"
              value={`${storageValue.toFixed(storageValue > 0 && storageValue < 0.1 ? 3 : 2)} GB`}
              icon={HardDrive}
              hint={`of ${storageQuota} GB`}
              progress={Math.min(100, (storageValue / Math.max(storageQuota, 0.1)) * 100)}
              progressLabel={`${storageValue.toFixed(2)} GB of ${storageQuota} GB used`}
            />
          </div>

          <div className="grid gap-4 sm:grid-cols-3">
            <StatCard
              label="Processed documents"
              value={formatNumber(processedCount)}
              icon={CheckCircle2}
              hint="indexed and searchable"
            />
            <StatCard
              label="Failed documents"
              value={formatNumber(failedCount)}
              icon={AlertTriangle}
              hint={failedCount > 0 ? "needs re-upload or review" : "all healthy"}
            />
            <StatCard
              label="Active members"
              value={formatNumber(data.stats.users.value)}
              icon={Users}
              hint="organization seats"
            />
          </div>
        </div>
      )}

      <div className="grid gap-4 xl:grid-cols-3">
        <QueryActivityChart />
        {data ? (
          <RetrievalPerformanceGrid data={data.performance} />
        ) : (
          <Card>
            <CardSkeleton className="border-0" />
          </Card>
        )}
      </div>

      <div className="grid gap-4 xl:grid-cols-3">
        {data ? (
          <RecentActivity activity={data.activity} />
        ) : (
          <Card>
            <CardSkeleton className="border-0" />
          </Card>
        )}

        <Card className="xl:col-span-2 shadow-[0_1px_2px_rgba(0,0,0,0.03)]">
          <CardHeader className="flex-row items-start justify-between space-y-0">
            <div className="space-y-1.5">
              <CardTitle className="text-base font-semibold">Collections overview</CardTitle>
              <CardDescription>Where your knowledge lives</CardDescription>
            </div>
            <Button variant="ghost" size="sm" asChild>
              <Link href="/app/collections">
                View all
                <ArrowUpRight className="ml-1.5 h-4 w-4" />
              </Link>
            </Button>
          </CardHeader>
          <CardContent>
            {collections.isPending ? (
              <div className="grid gap-3 sm:grid-cols-2">
                {Array.from({ length: 4 }).map((_, index) => (
                  <CardSkeleton key={index} className="p-4" />
                ))}
              </div>
            ) : (collections.data ?? []).length === 0 ? (
              <div className="flex flex-col items-center justify-center rounded-lg border border-dashed py-10 text-center">
                <FolderOpen className="mb-2 h-8 w-8 text-muted-foreground/60" />
                <p className="text-sm font-medium">No collections yet</p>
                <p className="mt-1 text-xs text-muted-foreground">
                  Create a collection to organize and permission your documents.
                </p>
                <Button variant="outline" size="sm" className="mt-4" asChild>
                  <Link href="/app/collections">Manage collections</Link>
                </Button>
              </div>
            ) : (
              <div className="grid gap-3 sm:grid-cols-2">
                {collections.data?.slice(0, 6).map((collection) => (
                  <Link
                    key={collection.id}
                    href={`/app/documents?collection=${collection.id}`}
                    className="group rounded-lg border bg-muted/30 p-4 transition-colors hover:border-primary/40 hover:bg-background"
                  >
                    <div className="flex items-start justify-between gap-3">
                      <span
                        className="flex h-9 w-9 items-center justify-center rounded-md"
                        style={{ backgroundColor: `${collection.color}1a`, color: collection.color }}
                      >
                        <FolderOpen className="h-4.5 w-4.5" />
                      </span>
                      <span className="text-xs text-muted-foreground">
                        {timeAgo(collection.updatedAt)}
                      </span>
                    </div>
                    <p className="mt-3 text-sm font-semibold">{collection.name}</p>
                    <p className="mt-0.5 text-xs text-muted-foreground">
                      {formatNumber(collection.documentCount)} documents · {collection.visibility}
                    </p>
                  </Link>
                ))}
              </div>
            )}
          </CardContent>
        </Card>
      </div>

      {USE_MOCKS ? (
        <p className="pb-4 text-xs text-muted-foreground">
          Demo mode active (<code className="rounded bg-muted px-1.5 py-0.5 font-mono text-[11px]">NEXT_PUBLIC_USE_MOCKS=true</code>).
        </p>
      ) : null}
    </div>
  );
}
