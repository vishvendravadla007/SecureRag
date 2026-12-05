import * as React from "react";
import type { Metadata } from "next";
import { ChatWindow } from "@/components/chat/chat-window";

export const metadata: Metadata = {
  title: "AI Chat",
};

export default function ChatPage() {
  return (
    <React.Suspense
      fallback={
        <div className="flex h-[calc(100vh-3.5rem)] items-center justify-center">
          <div className="h-8 w-8 animate-spin rounded-full border-2 border-primary border-t-transparent" />
        </div>
      }
    >
      <ChatWindow />
    </React.Suspense>
  );
}
