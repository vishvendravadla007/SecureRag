import { beforeEach, describe, expect, it, vi } from "vitest";
import type { ChatMessage, Citation } from "@/lib/types";

const { requestMock, streamRequestMock } = vi.hoisted(() => ({
  requestMock: vi.fn(),
  streamRequestMock: vi.fn(),
}));

vi.mock("@/lib/api/client", () => ({
  USE_MOCKS: false,
  request: requestMock,
  streamRequest: streamRequestMock,
  ApiError: class extends Error {
    readonly status: number;
    readonly details?: unknown;
    constructor(message: string, status: number, details?: unknown) {
      super(message);
      this.name = "ApiError";
      this.status = status;
      this.details = details;
    }
  },
}));

vi.mock("@/lib/mock/conversations", () => ({
  answerFor: vi.fn(),
  conversations: [],
}));

vi.mock("@/lib/mock/utils", () => ({
  latency: vi.fn(),
  DEMO_NOTICE: "Demo data - backend not connected",
}));

import {
  getConversation,
  streamAnswer,
  type StreamHandlers,
  type PendingMessages,
} from "@/lib/api/chat";

describe("chat streamAnswer real backend mode (P0-1)", () => {
  beforeEach(() => {
    requestMock.mockReset();
    streamRequestMock.mockReset();
  });

  function makeSseResponse(frames: string[]): Response {
    const encoder = new TextEncoder();
    const stream = new ReadableStream<Uint8Array>({
      start(controller) {
        for (const frame of frames) {
          controller.enqueue(encoder.encode(frame));
        }
        controller.close();
      },
    });
    return new Response(stream, {
      status: 200,
      headers: { "Content-Type": "text/event-stream" },
    });
  }

  it("enforces generating -> verifying -> streaming stages and finalizes verified message", async () => {
    const citation: Citation = {
      index: 1,
      documentId: "doc_1",
      documentName: "policy.pdf",
      collectionName: "Policies",
      pageNumber: 1,
      quote: "Grounded text.",
    };
    const finalMsg: ChatMessage = {
      id: "msg_verified",
      role: "assistant",
      content: "Grounded answer. [1]",
      citations: [citation],
      createdAt: new Date().toISOString(),
      model: "llama-3.1-8b-instant",
      latencyMs: 42,
      tokenCount: 11,
      revalidationRequired: false,
      claims: [],
    };
    streamRequestMock.mockResolvedValue(
      makeSseResponse([
        'event: status\ndata: {"stage":"generating","provisional":false,"hasConflictingEvidence":false,"model":"llama-3.1-8b-instant"}\n\n',
        'event: status\ndata: {"stage":"verifying","provisional":false,"hasConflictingEvidence":false,"model":"llama-3.1-8b-instant"}\n\n',
        'event: status\ndata: {"stage":"streaming","provisional":false,"verified":true,"hasConflictingEvidence":false,"model":"llama-3.1-8b-instant"}\n\n',
        'event: token\ndata: {"delta":"Grounded ","provisional":false,"verified":true}\n\n',
        'event: token\ndata: {"delta":"answer. [1]","provisional":false,"verified":true}\n\n',
        `event: done\ndata: ${JSON.stringify({ provisional: false, verified: true, message: finalMsg })}\n\n`,
      ]),
    );

    const onFinalMessage = vi.fn();
    const handlers: StreamHandlers = {
      onToken: vi.fn(),
      onCitations: vi.fn(),
      onMeta: vi.fn(),
      onFinalMessage,
    };
    const pending: PendingMessages = {
      user: {
        id: "msg_u",
        role: "user",
        content: "What is the policy?",
        createdAt: new Date().toISOString(),
      },
      assistant: {
        id: "msg_a",
        role: "assistant",
        content: "",
        createdAt: new Date().toISOString(),
      },
    };

    const result = await streamAnswer("What is the policy?", handlers, "conv_1", pending);

    expect(streamRequestMock).toHaveBeenCalledTimes(1);
    expect(streamRequestMock.mock.calls[0]?.[0]).toBe(
      "/chat/conversations/conv_1/messages/stream",
    );
    expect(handlers.onToken).toHaveBeenCalledTimes(2);
    expect(handlers.onToken).toHaveBeenNthCalledWith(1, "Grounded ");
    expect(handlers.onToken).toHaveBeenNthCalledWith(2, "answer. [1]");
    expect(handlers.onMeta).toHaveBeenNthCalledWith(1, {
      model: "llama-3.1-8b-instant",
      latencyMs: 0,
      tokenCount: 0,
      stage: "generating",
      provisional: false,
      verified: false,
      hasConflictingEvidence: false,
    });
    expect(handlers.onMeta).toHaveBeenNthCalledWith(2, {
      model: "llama-3.1-8b-instant",
      latencyMs: 0,
      tokenCount: 0,
      stage: "verifying",
      provisional: false,
      verified: false,
      hasConflictingEvidence: false,
    });
    expect(handlers.onMeta).toHaveBeenNthCalledWith(3, {
      model: "llama-3.1-8b-instant",
      latencyMs: 0,
      tokenCount: 0,
      stage: "streaming",
      provisional: false,
      verified: true,
      hasConflictingEvidence: false,
    });
    expect(handlers.onMeta).toHaveBeenNthCalledWith(4, {
      model: "llama-3.1-8b-instant",
      latencyMs: 42,
      tokenCount: 11,
      stage: "streaming",
      provisional: false,
      verified: true,
      hasConflictingEvidence: false,
    });
    expect(handlers.onCitations).toHaveBeenCalledWith([citation]);
    expect(onFinalMessage).toHaveBeenCalledWith(finalMsg);
    expect(result.provisional).toBe(false);
    expect(result.verified).toBe(true);
    expect(result.id).toBe("msg_verified");
  });

  it("maps authorization & stale SSE error codes without falling back and fails on unexpected EOF", async () => {
    streamRequestMock.mockResolvedValue(
      makeSseResponse([
        'event: status\ndata: {"stage":"verifying","provisional":false,"model":"llama"}\n\n',
        'event: error\ndata: {"code":"DOCUMENT_ACCESS_REVOKED","message":"Access revoked during generation."}\n\n',
      ]),
    );
    const handlers: StreamHandlers = {
      onToken: vi.fn(),
      onCitations: vi.fn(),
      onMeta: vi.fn(),
    };
    const pending: PendingMessages = {
      user: { id: "u", role: "user", content: "q", createdAt: new Date().toISOString() },
      assistant: { id: "a", role: "assistant", content: "", createdAt: new Date().toISOString() },
    };

    await expect(streamAnswer("q", handlers, "conv_1", pending)).rejects.toMatchObject({
      status: 403,
      message: "Access revoked during generation.",
    });
    expect(requestMock).not.toHaveBeenCalled();

    // Unexpected EOF without `done` event must throw, never mark completed
    streamRequestMock.mockResolvedValue(
      makeSseResponse([
        'event: status\ndata: {"stage":"streaming","provisional":false,"verified":true}\n\n',
        'event: token\ndata: {"delta":"Batch 0 ","provisional":false,"verified":true}\n\n',
      ]),
    );
    await expect(streamAnswer("q", handlers, "conv_1", pending)).rejects.toThrow(
      "Stream closed before verification completed.",
    );

    // 403 from streamRequest must not silently fall back to /messages
    const { ApiError } = await import("@/lib/api/client");
    streamRequestMock.mockRejectedValue(new ApiError("Forbidden", 403));
    await expect(streamAnswer("q", handlers, "conv_1", pending)).rejects.toThrow("Forbidden");
    expect(requestMock).not.toHaveBeenCalled();
  });

  it("throws when server emits structured SSE error event", async () => {
    streamRequestMock.mockResolvedValue(
      makeSseResponse([
        'event: status\ndata: {"stage":"generating","provisional":false,"model":"llama"}\n\n',
        'event: error\ndata: {"code":"SERVICE_UNAVAILABLE","message":"Provider timed out."}\n\n',
      ]),
    );
    const handlers: StreamHandlers = {
      onToken: vi.fn(),
      onCitations: vi.fn(),
      onMeta: vi.fn(),
    };
    const pending: PendingMessages = {
      user: { id: "u", role: "user", content: "q", createdAt: new Date().toISOString() },
      assistant: { id: "a", role: "assistant", content: "", createdAt: new Date().toISOString() },
    };

    await expect(streamAnswer("q", handlers, "conv_1", pending)).rejects.toThrow(
      "Provider timed out.",
    );
  });

  it("falls back to non-streaming /messages endpoint if streaming route returns 404", async () => {
    const { ApiError } = await import("@/lib/api/client");
    streamRequestMock.mockRejectedValue(new ApiError("Not Found", 404));
    const citation: Citation = {
      index: 1,
      documentId: "doc_1",
      documentName: "policy.pdf",
      collectionName: "Policies",
      pageNumber: 1,
      quote: "Grounded text.",
    };
    const saved: ChatMessage = {
      id: "msg_1",
      role: "assistant",
      content: "Grounded answer. [1]",
      citations: [citation],
      createdAt: new Date().toISOString(),
      model: "test-model",
      latencyMs: 12,
      tokenCount: 7,
    };
    requestMock.mockResolvedValue(saved);

    const handlers: StreamHandlers = {
      onToken: vi.fn(),
      onCitations: vi.fn(),
      onMeta: vi.fn(),
      signal: undefined,
    };
    const pending: PendingMessages = {
      user: {
        id: "msg_u",
        role: "user",
        content: "What is the policy?",
        createdAt: new Date().toISOString(),
      },
      assistant: {
        id: "msg_a",
        role: "assistant",
        content: "",
        createdAt: new Date().toISOString(),
      },
    };

    const result = await streamAnswer("What is the policy?", handlers, "conv_1", pending);

    expect(requestMock).toHaveBeenCalledTimes(1);
    expect(requestMock.mock.calls[0]?.[0]).toBe("/chat/conversations/conv_1/messages");
    expect(result.content).toBe("Grounded answer. [1]");
    expect(result.citations).toEqual([citation]);
    expect(handlers.onToken).not.toHaveBeenCalled();
    expect(handlers.onCitations).toHaveBeenCalledWith([citation]);
    expect(handlers.onMeta).toHaveBeenCalledWith({
      model: "test-model",
      latencyMs: 12,
      tokenCount: 7,
      stage: "streaming",
      provisional: false,
      verified: true,
    });
  });

  it("propagates cached SSE metadata and cancels stream immediately on AbortSignal", async () => {
    const citation: Citation = {
      index: 1,
      documentId: "doc_1",
      documentName: "policy.pdf",
      collectionName: "Policies",
      pageNumber: 1,
      quote: "Grounded text.",
    };
    const finalMsg: ChatMessage = {
      id: "msg_cached",
      role: "assistant",
      content: "Cached grounded answer. [1]",
      citations: [citation],
      createdAt: new Date().toISOString(),
      model: "llama-3.1-8b-instant",
      latencyMs: 3,
      tokenCount: 9,
      cached: true,
    };
    streamRequestMock.mockResolvedValue(
      makeSseResponse([
        'event: status\ndata: {"stage":"streaming","provisional":false,"verified":true,"cached":true,"hasConflictingEvidence":false,"model":"llama-3.1-8b-instant"}\n\n',
        'event: token\ndata: {"delta":"Cached grounded answer. [1]","provisional":false,"verified":true}\n\n',
        `event: done\ndata: ${JSON.stringify({ provisional: false, verified: true, cached: true, message: finalMsg })}\n\n`,
      ]),
    );

    const handlers: StreamHandlers = {
      onToken: vi.fn(),
      onCitations: vi.fn(),
      onMeta: vi.fn(),
    };
    const pending: PendingMessages = {
      user: { id: "u", role: "user", content: "q", createdAt: new Date().toISOString() },
      assistant: { id: "a", role: "assistant", content: "", createdAt: new Date().toISOString() },
    };

    await streamAnswer("q", handlers, "conv_1", pending);
    expect(handlers.onMeta).toHaveBeenNthCalledWith(1, {
      model: "llama-3.1-8b-instant",
      latencyMs: 0,
      tokenCount: 0,
      stage: "streaming",
      provisional: false,
      verified: true,
      hasConflictingEvidence: false,
      cached: true,
    });

    // Mid-stream abort cancels the underlying reader immediately
    let cancelled = false;
    const hangingStream = new ReadableStream<Uint8Array>({
      pull() {
        return new Promise(() => undefined);
      },
      cancel() {
        cancelled = true;
      },
    });
    streamRequestMock.mockResolvedValue(
      new Response(hangingStream, {
        status: 200,
        headers: { "Content-Type": "text/event-stream" },
      }),
    );

    const controller = new AbortController();
    const promise = streamAnswer(
      "q",
      { ...handlers, signal: controller.signal },
      "conv_1",
      pending,
    );
    controller.abort();
    await expect(promise).rejects.toThrow();
    expect(cancelled).toBe(true);

    // Web Streams readers may close/resolve { done: true } right as AbortSignal fires
    const controller2 = new AbortController();
    let readDoneTimer: ReturnType<typeof setTimeout> | null = null;
    const resolveDoneOnCancel = new ReadableStream<Uint8Array>({
      pull(ctrl) {
        return new Promise<void>((resolve) => {
          readDoneTimer = setTimeout(() => {
            try {
              ctrl.close();
            } catch {
              // stream already cancelled
            }
            resolve();
          }, 5);
        });
      },
      cancel() {
        if (readDoneTimer) clearTimeout(readDoneTimer);
      },
    });
    streamRequestMock.mockResolvedValue(
      new Response(resolveDoneOnCancel, {
        status: 200,
        headers: { "Content-Type": "text/event-stream" },
      }),
    );
    const promise2 = streamAnswer(
      "q",
      { ...handlers, signal: controller2.signal },
      "conv_1",
      pending,
    );
    controller2.abort();
    await expect(promise2).rejects.toMatchObject({ name: "AbortError" });
  });

  it("rejects provisional/missing/contradictory token metadata and unknown events stay harmless", async () => {
    const pending: PendingMessages = {
      user: { id: "u", role: "user", content: "q", createdAt: new Date().toISOString() },
      assistant: { id: "a", role: "assistant", content: "", createdAt: new Date().toISOString() },
    };
    const makeHandlers = (): StreamHandlers => ({
      onToken: vi.fn(),
      onCitations: vi.fn(),
      onMeta: vi.fn(),
      onFinalMessage: vi.fn(),
    });

    const badPayloads = [
      // provisional: true token even after streaming status
      [
        'event: status\ndata: {"stage":"streaming","provisional":false,"verified":true}\n\n',
        'event: token\ndata: {"delta":"leak","provisional":true,"verified":false}\n\n',
      ],
      // missing provisional field
      [
        'event: status\ndata: {"stage":"streaming","provisional":false,"verified":true}\n\n',
        'event: token\ndata: {"delta":"leak","verified":true}\n\n',
      ],
      // missing verified field
      [
        'event: status\ndata: {"stage":"streaming","provisional":false,"verified":true}\n\n',
        'event: token\ndata: {"delta":"leak","provisional":false}\n\n',
      ],
      // verified: false
      [
        'event: status\ndata: {"stage":"streaming","provisional":false,"verified":true}\n\n',
        'event: token\ndata: {"delta":"leak","provisional":false,"verified":false}\n\n',
      ],
      // contradictory status metadata (generating + verified=true)
      ['event: status\ndata: {"stage":"generating","provisional":false,"verified":true}\n\n'],
      // contradictory status metadata (streaming + provisional=true + verified=true)
      ['event: status\ndata: {"stage":"streaming","provisional":true,"verified":true}\n\n'],
      // token arriving before verification finishes (stage=verifying)
      [
        'event: status\ndata: {"stage":"verifying","provisional":false}\n\n',
        'event: token\ndata: {"delta":"early","provisional":false,"verified":true}\n\n',
      ],
      // malformed JSON token payload
      [
        'event: status\ndata: {"stage":"streaming","provisional":false,"verified":true}\n\n',
        "event: token\ndata: {not-valid-json\n\n",
      ],
      // malformed completion event (missing message id or provisional: true)
      [
        'event: status\ndata: {"stage":"streaming","provisional":false,"verified":true}\n\n',
        'event: done\ndata: {"provisional":true,"verified":true,"message":{"id":"m1","content":"bad"}}\n\n',
      ],
      [
        'event: status\ndata: {"stage":"streaming","provisional":false,"verified":true}\n\n',
        'event: done\ndata: {"provisional":false,"verified":true,"message":{"content":"missing-id"}}\n\n',
      ],
    ];

    for (const frames of badPayloads) {
      const h = makeHandlers();
      streamRequestMock.mockResolvedValue(makeSseResponse(frames));
      await expect(streamAnswer("q", h, "conv_1", pending)).rejects.toThrow();
      expect(h.onToken).not.toHaveBeenCalled();
      expect(h.onFinalMessage).not.toHaveBeenCalled();
    }

    // Unknown SSE events are ignored while legitimate verified frames still succeed
    const hOk = makeHandlers();
    const validMsg: ChatMessage = {
      id: "m_ok",
      role: "assistant",
      content: "Verified text.",
      citations: [],
      createdAt: new Date().toISOString(),
    };
    streamRequestMock.mockResolvedValue(
      makeSseResponse([
        'event: telemetry\ndata: {"debug":"ignored"}\n\n',
        'event: status\ndata: {"stage":"streaming","provisional":false,"verified":true}\n\n',
        'event: token\ndata: {"delta":"Verified text.","provisional":false,"verified":true}\n\n',
        `event: done\ndata: ${JSON.stringify({ provisional: false, verified: true, message: validMsg })}\n\n`,
      ]),
    );
    const okRes = await streamAnswer("q", hOk, "conv_1", pending);
    expect(okRes.content).toBe("Verified text.");
    expect(hOk.onToken).toHaveBeenCalledWith("Verified text.");
  });

  it("handles EOF during generating/verifying, network read drop, revoked cache, and AbortSignal in getConversation", async () => {
    const pending: PendingMessages = {
      user: { id: "u", role: "user", content: "q", createdAt: new Date().toISOString() },
      assistant: { id: "a", role: "assistant", content: "", createdAt: new Date().toISOString() },
    };

    for (const stageFrames of [
      ['event: status\ndata: {"stage":"generating","provisional":false}\n\n'],
      ['event: status\ndata: {"stage":"verifying","provisional":false}\n\n'],
      [
        'event: status\ndata: {"stage":"verifying","provisional":false,"cached":true}\n\n',
        'event: error\ndata: {"code":"DOCUMENT_ACCESS_REVOKED","message":"Cached evidence revoked."}\n\n',
      ],
    ]) {
      const h: StreamHandlers = {
        onToken: vi.fn(),
        onCitations: vi.fn(),
        onMeta: vi.fn(),
        onFinalMessage: vi.fn(),
      };
      streamRequestMock.mockResolvedValue(makeSseResponse(stageFrames));
      await expect(streamAnswer("q", h, "conv_1", pending)).rejects.toThrow();
      expect(h.onToken).not.toHaveBeenCalled();
      expect(h.onFinalMessage).not.toHaveBeenCalled();
    }

    // Network read interruption rejects cleanly without leaving partial state
    const failingStream = new ReadableStream<Uint8Array>({
      pull() {
        return Promise.reject(new TypeError("network connection reset"));
      },
    });
    streamRequestMock.mockResolvedValue(
      new Response(failingStream, {
        status: 200,
        headers: { "Content-Type": "text/event-stream" },
      }),
    );
    await expect(
      streamAnswer(
        "q",
        { onToken: vi.fn(), onCitations: vi.fn(), onMeta: vi.fn() },
        "conv_1",
        pending,
      ),
    ).rejects.toThrow("network connection reset");

    // Server error event mid-open-stream cancels underlying reader cleanly
    let readerCancelled = false;
    const encoder = new TextEncoder();
    const cancelCheckStream = new ReadableStream<Uint8Array>({
      start(ctrl) {
        ctrl.enqueue(
          encoder.encode(
            'event: error\ndata: {"code":"DOCUMENT_ACCESS_REVOKED","message":"Revoked."}\n\n',
          ),
        );
      },
      cancel() {
        readerCancelled = true;
      },
    });
    streamRequestMock.mockResolvedValue(
      new Response(cancelCheckStream, {
        status: 200,
        headers: { "Content-Type": "text/event-stream" },
      }),
    );
    await expect(
      streamAnswer(
        "q",
        { onToken: vi.fn(), onCitations: vi.fn(), onMeta: vi.fn() },
        "conv_1",
        pending,
      ),
    ).rejects.toThrow("Revoked.");
    expect(readerCancelled).toBe(true);

    // getConversation forwards AbortSignal to client request
    const ac = new AbortController();
    requestMock.mockResolvedValue({ id: "conv_1", messages: [] });
    await getConversation("conv_1", ac.signal);
    expect(requestMock).toHaveBeenCalledWith("/chat/conversations/conv_1", { signal: ac.signal });
  });
});
