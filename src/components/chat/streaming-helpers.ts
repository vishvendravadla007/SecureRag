import { ApiError } from "@/lib/api/client";
import type { ChatMessage, Conversation } from "@/lib/types";

export type StreamStage = "retrieving" | "generating" | "cached" | "verifying" | "streaming";

export function resolveStreamStageLabel(stage: StreamStage): string {
  switch (stage) {
    case "retrieving":
      return "Retrieving authorized passages…";
    case "generating":
      return "Generating grounded answer (verifying before display)…";
    case "cached":
      return "Verifying cached answer permissions…";
    case "verifying":
      return "Verifying claims & citations with CLEVE/RELE…";
    case "streaming":
      return "Streaming verified answer…";
  }
}

const NO_RETRY_ERROR_CODES = new Set([
  "DOCUMENT_ACCESS_REVOKED",
  "TENANT_ACCESS_REVOKED",
  "TENANT_ACCESS_DENIED",
  "NO_MEMBERSHIP",
  "INVALID_EVIDENCE_CITATION",
  "INSUFFICIENT_ROLE",
]);

export interface ClassifiedChatError {
  message: string;
  code?: string;
  retryable: boolean;
  authRevoked: boolean;
}

export function classifyChatError(error: unknown): ClassifiedChatError {
  if (error instanceof ApiError) {
    const details = error.details as { code?: unknown } | undefined;
    const code = typeof details?.code === "string" ? details.code : undefined;
    const authRevoked =
      error.status === 401 ||
      error.status === 403 ||
      (code !== undefined && NO_RETRY_ERROR_CODES.has(code));
    const message = error.message.trim()
      ? error.message
      : authRevoked
        ? "Access to supporting evidence was revoked or is no longer authorized."
        : "Unable to complete your request. Please retry in a moment.";
    return {
      message,
      code,
      retryable: !authRevoked,
      authRevoked,
    };
  }
  return {
    message: formatChatErrorMessage(error),
    retryable: true,
    authRevoked: false,
  };
}

export function formatChatErrorMessage(error: unknown): string {
  if (error instanceof ApiError && error.message.trim()) {
    return error.message;
  }
  if (error instanceof Error && error.message.trim() && !/fetch/i.test(error.message)) {
    return error.message;
  }
  return "Unable to complete your request. Please retry in a moment.";
}

export interface TokenBatcher {
  push: (token: string) => void;
  flush: () => void;
  cancel: () => void;
}

/**
 * Coalesces rapid streaming token deltas per animation frame (~16ms) while
 * flushing the very first token synchronously so Time-To-First-Token stays 0ms.
 */
export function createTokenBatcher(onFlush: (delta: string) => void): TokenBatcher {
  let buffer = "";
  let firstFlushed = false;
  let scheduledKind: "raf" | "timeout" | null = null;
  let scheduledId: number | ReturnType<typeof setTimeout> | null = null;

  const clearScheduled = () => {
    if (scheduledKind === "raf" && scheduledId !== null && typeof cancelAnimationFrame === "function") {
      cancelAnimationFrame(scheduledId as number);
    } else if (scheduledKind === "timeout" && scheduledId !== null) {
      clearTimeout(scheduledId as ReturnType<typeof setTimeout>);
    }
    scheduledKind = null;
    scheduledId = null;
  };

  const flushNow = () => {
    clearScheduled();
    if (!buffer) return;
    const chunk = buffer;
    buffer = "";
    onFlush(chunk);
  };

  return {
    push(token: string) {
      if (!token) return;
      if (!firstFlushed) {
        firstFlushed = true;
        onFlush(token);
        return;
      }
      buffer += token;
      if (scheduledKind !== null) return;
      if (typeof requestAnimationFrame === "function") {
        scheduledKind = "raf";
        scheduledId = requestAnimationFrame(flushNow);
      } else {
        scheduledKind = "timeout";
        scheduledId = setTimeout(flushNow, 16);
      }
    },
    flush() {
      flushNow();
    },
    cancel() {
      buffer = "";
      clearScheduled();
    },
  };
}

export function appendMessageToken(
  conversations: Conversation[] | null,
  conversationId: string,
  messageId: string,
  delta: string,
): Conversation[] | null {
  if (!conversations || !delta) return conversations;
  return conversations.map((item) =>
    item.id === conversationId
      ? {
          ...item,
          messages: item.messages.map((message) =>
            message.id === messageId
              ? {
                  ...message,
                  provisional: false,
                  verified: true,
                  error: undefined,
                  errorCode: undefined,
                  errorRetryable: undefined,
                  cancelled: false,
                  content: message.content + delta,
                }
              : message,
          ),
        }
      : item,
  );
}

export function patchMessageInConversations(
  conversations: Conversation[] | null,
  conversationId: string,
  messageId: string,
  patch: Partial<ChatMessage>,
): Conversation[] | null {
  if (!conversations) return conversations;
  return conversations.map((item) =>
    item.id === conversationId
      ? {
          ...item,
          messages: item.messages.map((message) =>
            message.id === messageId ? { ...message, ...patch } : message,
          ),
          updatedAt: new Date().toISOString(),
        }
      : item,
  );
}

export function removeMessagePairOrAssistant(
  conversations: Conversation[] | null,
  conversationId: string,
  assistantId: string,
): Conversation[] | null {
  if (!conversations) return conversations;
  return conversations.map((item) => {
    if (item.id !== conversationId) return item;
    const filtered = item.messages.filter((message) => message.id !== assistantId);
    return {
      ...item,
      messages: filtered,
      messageCount: filtered.length,
    };
  });
}

/**
 * Replaces local conversation state with authoritative backend conversations
 * whenever refetched, preserving only an actively streaming conversation turn
 * until its stream settles.
 */
export interface ChatScopeGuard {
  currentKey: () => string;
  epoch: () => number;
  syncScope: (orgId: string, userId: string) => boolean;
  isStale: (requestEpoch: number) => boolean;
}

export function createChatScopeGuard(initialOrgId = "", initialUserId = ""): ChatScopeGuard {
  let key = `${initialOrgId}:${initialUserId}`;
  let currentEpoch = 0;
  return {
    currentKey: () => key,
    epoch: () => currentEpoch,
    syncScope(orgId: string, userId: string): boolean {
      const nextKey = `${orgId}:${userId}`;
      if (nextKey === key) return false;
      key = nextKey;
      currentEpoch += 1;
      return true;
    },
    isStale: (requestEpoch: number) => requestEpoch !== currentEpoch,
  };
}

export function mergeRefetchedConversations(
  local: Conversation[] | null,
  remote: Conversation[],
  inFlightConversationId: string | null,
): Conversation[] {
  if (!inFlightConversationId || !local) {
    return remote;
  }
  const activeLocal = local.find((item) => item.id === inFlightConversationId);
  if (!activeLocal) {
    return remote;
  }
  return remote.map((item) => (item.id === inFlightConversationId ? activeLocal : item));
}
