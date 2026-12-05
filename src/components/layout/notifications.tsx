"use client";

import * as React from "react";
import { useRouter } from "next/navigation";
import {
  Bell,
  FileText,
  KeyRound,
  Settings,
  ShieldAlert,
  UserPlus,
  type LucideIcon,
} from "lucide-react";
import { Button } from "@/components/ui/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuGroup,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu";
import { useNotifications } from "@/lib/queries";
import { timeAgo } from "@/lib/utils";
import type { NotificationItem } from "@/lib/types";

const iconByKind: Record<NotificationItem["kind"], LucideIcon> = {
  document: FileText,
  user: UserPlus,
  api_key: KeyRound,
  security: ShieldAlert,
  system: Settings,
};

export function Notifications() {
  const router = useRouter();
  const notifications = useNotifications();
  const [readIds, setReadIds] = React.useState<Set<string>>(() => new Set());

  const items = notifications.data ?? [];
  const unread = items.filter((item) => !readIds.has(item.id)).length;

  const markAllRead = () => {
    setReadIds(new Set(items.map((item) => item.id)));
  };

  const handleSelect = (item: NotificationItem) => {
    setReadIds((current) => {
      const next = new Set(current);
      next.add(item.id);
      return next;
    });
    if (item.href) {
      router.push(item.href);
    }
  };

  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <Button variant="ghost" size="icon" aria-label="Notifications" className="relative">
          <Bell className="h-[1.15rem] w-[1.15rem]" />
          {unread > 0 ? (
            <span
              className="absolute right-1.5 top-1.5 h-2 w-2 rounded-full bg-primary"
              aria-hidden="true"
            />
          ) : null}
        </Button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="end" className="w-80">
        <DropdownMenuLabel className="flex items-center justify-between">
          <span>Notifications</span>
          <span className="text-xs font-normal text-muted-foreground">
            {notifications.isPending
              ? "Loading…"
              : unread > 0
                ? `${unread} new`
                : "All caught up"}
          </span>
        </DropdownMenuLabel>
        <DropdownMenuSeparator />
        {items.length === 0 ? (
          <div className="px-3 py-6 text-center text-xs text-muted-foreground">
            {notifications.isError
              ? "Could not load notifications."
              : "No recent workspace activity."}
          </div>
        ) : (
          <DropdownMenuGroup className="max-h-80 overflow-y-auto">
            {items.map((item) => {
              const Icon = iconByKind[item.kind] ?? Settings;
              const isRead = readIds.has(item.id);
              return (
                <DropdownMenuItem
                  key={item.id}
                  className="cursor-pointer items-start gap-3 py-2.5"
                  onSelect={() => handleSelect(item)}
                >
                  <span
                    className={`mt-0.5 flex h-8 w-8 shrink-0 items-center justify-center rounded-md ${
                      item.status === "failure"
                        ? "bg-destructive/10 text-destructive"
                        : "bg-secondary text-secondary-foreground"
                    }`}
                  >
                    <Icon className="h-4 w-4" />
                  </span>
                  <span className="min-w-0 flex-1">
                    <span
                      className={
                        isRead
                          ? "block text-sm leading-snug text-muted-foreground"
                          : "block text-sm font-medium leading-snug"
                      }
                    >
                      {item.title}
                    </span>
                    <span className="block text-xs text-muted-foreground">{item.detail}</span>
                    <span className="mt-0.5 block text-xs text-muted-foreground/70">
                      {timeAgo(item.timestamp)}
                    </span>
                  </span>
                  {isRead ? null : (
                    <span className="mt-1.5 h-1.5 w-1.5 shrink-0 rounded-full bg-primary" />
                  )}
                </DropdownMenuItem>
              );
            })}
          </DropdownMenuGroup>
        )}
        <DropdownMenuSeparator />
        <DropdownMenuItem
          className="justify-center text-xs text-muted-foreground"
          disabled={unread === 0}
          onSelect={markAllRead}
        >
          Mark all as read
        </DropdownMenuItem>
      </DropdownMenuContent>
    </DropdownMenu>
  );
}
