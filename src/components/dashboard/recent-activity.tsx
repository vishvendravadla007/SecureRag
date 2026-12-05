import { FileUp, KeyRound, Pencil, UserPlus, MessageSquare, ShieldCheck, History } from "lucide-react";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { timeAgo } from "@/lib/utils";
import type { ActivityEvent } from "@/lib/types";

const iconByType = {
  upload: FileUp,
  invite: UserPlus,
  api_key: KeyRound,
  update: Pencil,
  query: MessageSquare,
  permission: ShieldCheck,
} as const;

export function RecentActivity({ activity }: { activity: ActivityEvent[] }) {
  return (
    <Card className="shadow-[0_1px_2px_rgba(0,0,0,0.03)]">
      <CardHeader>
        <CardTitle className="text-base font-semibold">Recent activity</CardTitle>
        <CardDescription>What&apos;s happening across your organization</CardDescription>
      </CardHeader>
      <CardContent>
        {activity.length === 0 ? (
          <div className="flex flex-col items-center justify-center rounded-lg border border-dashed py-10 text-center">
            <History className="mb-2 h-7 w-7 text-muted-foreground/60" />
            <p className="text-sm font-medium">No activity recorded yet</p>
            <p className="mt-1 text-xs text-muted-foreground">
              Document uploads, queries, and security changes will appear here.
            </p>
          </div>
        ) : (
          <ol className="relative space-y-5 border-l pl-6">
            {activity.map((event) => {
              const Icon = iconByType[event.type] ?? Pencil;
              return (
                <li key={event.id} className="relative">
                  <span className="absolute -left-[31px] flex h-5 w-5 items-center justify-center rounded-full border bg-background">
                    <Icon className="h-3 w-3 text-primary" />
                  </span>
                  <p className="text-sm leading-snug">
                    <span className="font-medium">{event.actor}</span>{" "}
                    <span className="text-muted-foreground">{event.action}</span>{" "}
                    <span className="font-medium">{event.target}</span>
                  </p>
                  <p className="mt-0.5 text-xs text-muted-foreground">{timeAgo(event.timestamp)}</p>
                </li>
              );
            })}
          </ol>
        )}
      </CardContent>
    </Card>
  );
}
