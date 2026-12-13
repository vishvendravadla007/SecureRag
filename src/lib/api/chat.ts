import { USE_MOCKS, ApiError, request, streamRequest } from "./client";
import {
  answerFor,
  conversations as mockConversations,
} from "@/lib/mock/conversations";
import { latency } from "@/lib/mock/utils";
import type {
  ChatMessage,
  CleveMessageVerifyResponse,
  Conversation,
  MessageLineageResponse,
  MessageRevalidationResponse,
} from "@/lib/types";

export async function getConversations(): Promise<Conversation[]> {
  if (USE_MOCKS) {
    await latency(250, 550);
    return [...mockConversations].sort(
      (a, b) => new Date(b.updatedAt).getTime() - new Date(a.updatedAt).getTime(),
    );
  }
  return request<Conversation[]>("/chat/conversations");
}

export async function getConversation(id: string, signal?: AbortSignal): Promise<Conversation> {
  if (USE_MOCKS) {
    await latency(200, 450);
    const found = mockConversations.find((item) => item.id === id);
    if (!found) throw new Error("Conversation not found");
    return found;
  }
  return request<Conversation>(`/chat/conversations/${id}`, { signal });
}

export async function createConversation(title: string, collectionId: string | null): Promise<Conversation> {
  if (USE_MOCKS) {
    await latency(250, 500);
    const conversation: Conversation = {
      id: `conv_${Math.random().toString(36).slice(2, 9)}`,
      title,
      collectionId,
      updatedAt: new Date().toISOString(),
      messageCount: 0,
      messages: [],
    };
    mockConversations.unshift(conversation);
    return conversation;
  }
  return request<Conversation>("/chat/conversations", {
    method: "POST",
    body: { title, collectionId },
  });
}

export async function deleteConversation(id: string): Promise<void> {
  if (USE_MOCKS) {
    await latency(200, 400);
    const index = mockConversations.findIndex((item) => item.id === id);
    if (index >= 0) mockConversations.splice(index, 1);
    return;
  }
  await request(`/chat/conversations/${id}`, { method: "DELETE" });
}

export type BackendStreamStage =
  | "retrieving"
  | "generating"
  | "verifying"
  | "streaming"
  | "cached";

export interface StreamHandlers {
  onToken: (token: string) => void;
  onCitations: (citations: ChatMessage["citations"]) => void;
  onMeta: (meta: {
    model: string;
    latencyMs: number;
    tokenCount: number;
    stage?: BackendStreamStage;
    provisional?: boolean;
    verified?: boolean;
    cached?: boolean;
    hasConflictingEvidence?: boolean;
  }) => void;
  onFinalMessage?: (message: ChatMessage) => void;
  signal?: AbortSignal;
}

export interface ChatResult {
  id?: string;
  content: string;
  citations: ChatMessage["citations"];
  model: string;
  latencyMs: number;
  tokenCount: number;
  provisional?: boolean;
  verified?: boolean;
  revalidationRequired?: boolean;
  hasConflictingEvidence?: boolean;
  revokedCitationCount?: number;
  claims?: ChatMessage["claims"];
}

/** The optimistic messages the UI already rendered while the answer loads. */
export interface PendingMessages {
  user: ChatMessage;
  assistant: ChatMessage;
}

async function feedTokens(content: string, handlers: StreamHandlers): Promise<string> {
  const chunks = content.match(/\S+\s*/g) ?? [];
  let produced = "";
  for (const chunk of chunks) {
    if (handlers.signal?.aborted) {
      handlers.onToken("");
      break;
    }
    produced += chunk;
    handlers.onToken(chunk);
    await new Promise((resolve) => setTimeout(resolve, 12 + Math.random() * 26));
  }
  return produced;
}

function persistMockDraft(
  conversationId: string,
  pending: PendingMessages,
  result: ChatResult,
): void {
  const conversation = mockConversations.find((item) => item.id === conversationId);
  if (!conversation) return;
  conversation.messages.push(pending.user, { ...pending.assistant, ...result });
  conversation.messageCount = conversation.messages.length;
  conversation.updatedAt = new Date().toISOString();
  if (conversation.title === "New conversation") {
    conversation.title = pending.user.content.slice(0, 48);
  }
}

async function consumeSSEStream(
  response: Response,
  handlers: StreamHandlers,
): Promise<ChatResult> {
  if (!response.body) {
    throw new ApiError("Streaming response body is unavailable.", 503);
  }

  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  let accumulated = "";
  let currentEvent = "message";
  let dataLines: string[] = [];
  let finalMessage: ChatMessage | null = null;
  let metaModel = "assistant";
  let metaConflicts = false;
  let streamVerifiedReady = false;

  const flushFrame = () => {
    if (dataLines.length === 0) {
      currentEvent = "message";
      return;
    }
    const rawData = dataLines.join("\n").trim();
    const eventName = currentEvent;
    currentEvent = "message";
    dataLines = [];
    if (!rawData) return;

    let payload: Record<string, unknown>;
    try {
      payload = JSON.parse(rawData) as Record<string, unknown>;
    } catch {
      throw new ApiError("Malformed streaming payload received from server.", 503);
    }

    if (eventName === "status") {
      if (typeof payload.model === "string" && payload.model) {
        metaModel = payload.model;
      }
      metaConflicts = Boolean(payload.hasConflictingEvidence);
      const rawStage = typeof payload.stage === "string" ? payload.stage : undefined;
      const stage: BackendStreamStage | undefined =
        rawStage === "retrieving" ||
        rawStage === "generating" ||
        rawStage === "verifying" ||
        rawStage === "streaming" ||
        rawStage === "cached"
          ? rawStage
          : payload.cached
            ? "cached"
            : undefined;
      if (payload.provisional === true && payload.verified === true) {
        throw new ApiError("Contradictory stream verification metadata received.", 503);
      }
      if (
        (stage === "generating" || stage === "verifying" || stage === "cached") &&
        payload.verified === true
      ) {
        throw new ApiError("Contradictory pre-release verification metadata received.", 503);
      }
      if (stage === "streaming") {
        if (payload.provisional !== false || payload.verified !== true) {
          throw new ApiError("Contradictory streaming release metadata received.", 503);
        }
        streamVerifiedReady = true;
      } else {
        streamVerifiedReady = false;
      }
      const isProvisional = Boolean(payload.provisional);
      const isVerified = Boolean(payload.verified);
      handlers.onMeta({
        model: metaModel,
        latencyMs: 0,
        tokenCount: 0,
        stage,
        provisional: isProvisional,
        verified: isVerified,
        hasConflictingEvidence: metaConflicts,
        ...(payload.cached ? { cached: true } : {}),
      });
      return;
    }

    if (eventName === "token") {
      // Fail closed: accept only explicitly verified batches after `streaming` release stage.
      if (
        !streamVerifiedReady ||
        payload.provisional !== false ||
        payload.verified !== true
      ) {
        throw new ApiError("Unverified or ambiguous stream token rejected.", 503);
      }
      const delta = typeof payload.delta === "string" ? payload.delta : "";
      if (delta) {
        accumulated += delta;
        handlers.onToken(delta);
      }
      return;
    }

    if (eventName === "error") {
      streamVerifiedReady = false;
      const code = typeof payload.code === "string" ? payload.code : "";
      const mappedStatus =
        code === "DOCUMENT_ACCESS_REVOKED" ||
        code === "TENANT_ACCESS_REVOKED" ||
        code === "INVALID_EVIDENCE_CITATION"
          ? 403
          : code === "DOCUMENT_EVIDENCE_STALE"
            ? 409
            : 503;
      const message =
        typeof payload.message === "string" && payload.message
          ? payload.message
          : "Streaming generation failed.";
      throw new ApiError(message, mappedStatus, payload);
    }

    if (eventName === "done") {
      if (payload.provisional !== false || payload.verified !== true) {
        throw new ApiError("Stream completed without explicit verification confirmation.", 503);
      }
      const msg = payload.message as ChatMessage | undefined;
      if (
        !msg ||
        typeof msg !== "object" ||
        typeof msg.id !== "string" ||
        msg.id.length === 0 ||
        typeof msg.content !== "string"
      ) {
        throw new ApiError("Stream completed without a valid verified message.", 503);
      }
      finalMessage = msg;
      const citations = msg.citations ?? [];
      const model = msg.model ?? metaModel;
      const latencyMs = msg.latencyMs ?? 0;
      const tokenCount = msg.tokenCount ?? 0;
      handlers.onCitations(citations);
      handlers.onMeta({
        model,
        latencyMs,
        tokenCount,
        stage: "streaming",
        provisional: false,
        verified: true,
        hasConflictingEvidence: Boolean(msg.hasConflictingEvidence),
        ...(payload.cached ? { cached: true } : {}),
      });
      handlers.onFinalMessage?.(msg);
    }
  };

  const onAbort = () => {
    void reader.cancel().catch(() => undefined);
  };
  handlers.signal?.addEventListener("abort", onAbort, { once: true });

  try {
    while (true) {
      if (handlers.signal?.aborted) {
        await reader.cancel();
        throw new DOMException("Aborted", "AbortError");
      }
      const { value, done } = await reader.read();
      if (handlers.signal?.aborted) {
        throw new DOMException("Aborted", "AbortError");
      }
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      const lines = buffer.split(/\r?\n/);
      buffer = lines.pop() ?? "";
      for (const line of lines) {
        if (line === "") {
          flushFrame();
        } else if (line.startsWith(":")) {
          continue;
        } else if (line.startsWith("event:")) {
          currentEvent = line.slice(6).trim() || "message";
        } else if (line.startsWith("data:")) {
          dataLines.push(line.slice(5).trimStart());
        }
      }
    }
    if (buffer.trim()) {
      for (const line of buffer.split(/\r?\n/)) {
        if (line === "") flushFrame();
        else if (line.startsWith("event:")) currentEvent = line.slice(6).trim() || "message";
        else if (line.startsWith("data:")) dataLines.push(line.slice(5).trimStart());
      }
    }
    flushFrame();
  } catch (err) {
    await reader.cancel().catch(() => undefined);
    throw err;
  } finally {
    handlers.signal?.removeEventListener("abort", onAbort);
  }

  if (handlers.signal?.aborted) {
    throw new DOMException("Aborted", "AbortError");
  }
  if (!finalMessage) {
    throw new ApiError("Stream closed before verification completed.", 503);
  }
  const verified: ChatMessage = finalMessage;
  return {
    id: verified.id,
    content: verified.content || accumulated,
    citations: verified.citations ?? [],
    model: verified.model ?? metaModel,
    latencyMs: verified.latencyMs ?? 0,
    tokenCount: verified.tokenCount ?? 0,
    provisional: false,
    verified: true,
    revalidationRequired: verified.revalidationRequired,
    hasConflictingEvidence: verified.hasConflictingEvidence,
    revokedCitationCount: verified.revokedCitationCount,
    claims: verified.claims,
  };
}

/**
 * Delivers an answer to the UI and owns persistence in both modes.
 *
 * Mock mode simulates a token stream, then stores the pending messages in the
 * in-memory conversation. Real mode streams SSE tokens incrementally from
 * ``/chat/conversations/{id}/messages/stream``, marking content provisional
 * until CLEVE + RELE validation completes and emits the verified ``done``
 * payload. Falls back seamlessly to non-streaming ``POST .../messages`` if
 * the streaming helper/endpoint is unavailable.
 */
export async function streamAnswer(
  question: string,
  handlers: StreamHandlers,
  conversationId: string,
  pending: PendingMessages,
): Promise<ChatResult> {
  if (USE_MOCKS) {
    const { content, citations } = answerFor(question);
    const startedAt = performance.now();
    const latencyMs = 700 + Math.round(Math.random() * 600);

    await latency(latencyMs, latencyMs + 120);
    if (handlers.signal?.aborted) throw new DOMException("Aborted", "AbortError");

    handlers.onCitations(citations);
    handlers.onMeta({ model: "gpt-4o-mini", latencyMs, tokenCount: 0, provisional: false });

    const produced = await feedTokens(content, handlers);
    const result: ChatResult = {
      id: pending.assistant.id,
      content: produced || content,
      citations,
      model: "gpt-4o-mini",
      latencyMs: Math.round(performance.now() - startedAt),
      tokenCount: Math.round(produced.length / 4),
      provisional: false,
    };
    persistMockDraft(conversationId, pending, result);
    return result;
  }

  if (typeof streamRequest === "function") {
    try {
      const sseResponse = await streamRequest(`/chat/conversations/${conversationId}/messages/stream`, {
        method: "POST",
        body: { role: "user", content: question },
        signal: handlers.signal,
      });
      return await consumeSSEStream(sseResponse, handlers);
    } catch (error) {
      if (
        !(
          error instanceof ApiError &&
          (error.status === 404 || error.status === 405 || error.status === 501)
        )
      ) {
        throw error;
      }
      // Fall through cleanly if the streaming route is unavailable
    }
  }

  const saved = await request<ChatMessage>(`/chat/conversations/${conversationId}/messages`, {
    method: "POST",
    body: { role: "user", content: question },
    signal: handlers.signal,
  });

  const content = saved.content ?? "";
  const citations = saved.citations ?? [];
  const model = saved.model ?? "assistant";
  const latencyMs = saved.latencyMs ?? 0;
  const tokenCount = saved.tokenCount ?? 0;

  handlers.onCitations(citations);
  handlers.onMeta({
    model,
    latencyMs,
    tokenCount,
    stage: "streaming",
    provisional: false,
    verified: true,
  });

  return {
    id: saved.id,
    content,
    citations,
    model,
    latencyMs,
    tokenCount,
    provisional: false,
    verified: true,
    revalidationRequired: saved.revalidationRequired,
    hasConflictingEvidence: saved.hasConflictingEvidence,
    revokedCitationCount: saved.revokedCitationCount,
    claims: saved.claims,
  };
}

export async function submitFeedback(messageId: string, feedback: "up" | "down"): Promise<void> {
  if (USE_MOCKS) {
    for (const conversation of mockConversations) {
      const message = conversation.messages.find((item) => item.id === messageId);
      if (message) message.feedback = feedback;
    }
    await latency(150, 350);
    return;
  }
  await request(`/chat/messages/${messageId}/feedback`, { method: "POST", body: { feedback } });
}

export async function getMessageLineage(
  messageId: string,
): Promise<MessageLineageResponse> {
  if (USE_MOCKS) {
    await latency(150, 300);
    return {
      messageId,
      conversationId: "",
      revalidationRequired: false,
      revokedDocumentIds: [],
      lineage: [],
      claims: [],
    };
  }
  return request<MessageLineageResponse>(`/chat/messages/${messageId}/lineage`);
}

export async function revalidateMessage(
  messageId: string,
): Promise<MessageRevalidationResponse> {
  if (USE_MOCKS) {
    await latency(300, 600);
    return {
      messageId,
      conversationId: "",
      content: "",
      citations: [],
      revalidationRequired: false,
      affectedClaimsCount: 0,
      revalidatedClaimsCount: 0,
      unsupportedClaimsCount: 0,
      claims: [],
      lineage: [],
    };
  }
  return request<MessageRevalidationResponse>(`/chat/messages/${messageId}/revalidate`, {
    method: "POST",
  });
}

export async function verifyMessageClaims(
  messageId: string,
): Promise<CleveMessageVerifyResponse> {
  if (USE_MOCKS) {
    return {
      messageId,
      conversationId: "",
      content: "",
      citations: [],
      overallStatus: "SUPPORTED",
      regenerationAttempts: 0,
      revalidationRequired: false,
      hasConflictingEvidence: false,
      supportedCount: 0,
      flaggedCount: 0,
      claims: [],
    };
  }
  return request<CleveMessageVerifyResponse>(`/chat/messages/${messageId}/verify-claims`, {
    method: "POST",
  });
}
