import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError } from "@/lib/api/client";
import type { Conversation } from "@/lib/types";
import {
  appendMessageToken,
  classifyChatError,
  createChatScopeGuard,
  createTokenBatcher,
  formatChatErrorMessage,
  mergeRefetchedConversations,
  patchMessageInConversations,
  removeMessagePairOrAssistant,
  resolveStreamStageLabel,
} from "@/components/chat/streaming-helpers";

describe("Phase 5 streaming helpers", () => {
  beforeEach(() => {
    vi.useFakeTimers();
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  it("flushes the very first token immediately (0ms TTFT) and coalesces burst tokens", () => {
    const flushed: string[] = [];
    const batcher = createTokenBatcher((chunk) => flushed.push(chunk));

    // Token 1 commits synchronously immediately on arrival
    batcher.push("Hello");
    expect(flushed).toEqual(["Hello"]);

    // Subsequent burst of 10 micro-tokens coalesces into a single frame update
    for (const part of [" world", ",", " this", " is", " a", " fast", " batch", " test", "!", ""]) {
      batcher.push(part);
    }
    expect(flushed).toEqual(["Hello"]);

    vi.advanceTimersByTime(20);
    expect(flushed).toEqual(["Hello", " world, this is a fast batch test!"]);
  });

  it("flushes trailing buffered tokens immediately when requested and cancels cleanly", () => {
    const flushed: string[] = [];
    const batcher = createTokenBatcher((chunk) => flushed.push(chunk));

    batcher.push("First");
    batcher.push(" second");
    batcher.push(" third");
    expect(flushed).toEqual(["First"]);

    batcher.flush();
    expect(flushed).toEqual(["First", " second third"]);

    batcher.push(" dropped");
    batcher.cancel();
    vi.advanceTimersByTime(50);
    expect(flushed).toEqual(["First", " second third"]);
  });

  it("preserves object identity on untouched conversations and messages to prevent re-renders", () => {
    const msg1 = {
      id: "m1",
      role: "user" as const,
      content: "Q1",
      createdAt: "2026-01-01T00:00:00Z",
    };
    const msg2 = {
      id: "m2",
      role: "assistant" as const,
      content: "A1",
      createdAt: "2026-01-01T00:00:01Z",
    };
    const msg3 = {
      id: "m3",
      role: "assistant" as const,
      content: "",
      provisional: true,
      createdAt: "2026-01-01T00:00:02Z",
    };
    const convA: Conversation = {
      id: "c1",
      title: "Conv A",
      collectionId: null,
      updatedAt: "2026-01-01T00:00:00Z",
      messageCount: 3,
      messages: [msg1, msg2, msg3],
    };
    const convB: Conversation = {
      id: "c2",
      title: "Conv B",
      collectionId: null,
      updatedAt: "2026-01-01T00:00:00Z",
      messageCount: 0,
      messages: [],
    };

    const next = appendMessageToken([convA, convB], "c1", "m3", "Hello");
    expect(next).not.toBeNull();
    // Unchanged sibling conversation keeps exact reference
    expect(next![1]).toBe(convB);
    // Earlier historical messages keep exact object references for React.memo
    expect(next![0].messages[0]).toBe(msg1);
    expect(next![0].messages[1]).toBe(msg2);
    expect(next![0].messages[2]).not.toBe(msg3);
    expect(next![0].messages[2].content).toBe("Hello");

    const patched = patchMessageInConversations(next, "c1", "m3", {
      provisional: false,
      error: "Upstream timeout",
    });
    expect(patched![0].messages[0]).toBe(msg1);
    expect(patched![0].messages[2].error).toBe("Upstream timeout");

    const cleaned = removeMessagePairOrAssistant(patched, "c1", "m3");
    expect(cleaned![0].messages).toHaveLength(2);
    expect(cleaned![0].messageCount).toBe(2);
  });

  it("formats stage labels and sanitizes unexpected network errors", () => {
    expect(resolveStreamStageLabel("retrieving")).toContain("Retrieving");
    expect(resolveStreamStageLabel("generating")).toContain("Generating");
    expect(resolveStreamStageLabel("cached")).toContain("cached");
    expect(resolveStreamStageLabel("verifying")).toContain("CLEVE");
    expect(resolveStreamStageLabel("streaming")).toContain("verified");

    const revokedErr = classifyChatError(
      new ApiError("Revoked", 403, { code: "DOCUMENT_ACCESS_REVOKED" }),
    );
    expect(revokedErr.authRevoked).toBe(true);
    expect(revokedErr.retryable).toBe(false);

    const staleErr = classifyChatError(
      new ApiError("Document changed", 409, { code: "DOCUMENT_EVIDENCE_STALE" }),
    );
    expect(staleErr.authRevoked).toBe(false);
    expect(staleErr.retryable).toBe(true);

    expect(formatChatErrorMessage(new ApiError("Rate limit exceeded", 429))).toBe(
      "Rate limit exceeded",
    );
    expect(formatChatErrorMessage(new TypeError("Failed to fetch"))).toBe(
      "Unable to complete your request. Please retry in a moment.",
    );
  });

  it("replaces stale local history on refetch without reconstructing hidden claims", () => {
    const oldConv: Conversation = {
      id: "conv_1",
      title: "Policy",
      collectionId: null,
      updatedAt: "2026-01-01T00:00:00Z",
      messageCount: 1,
      messages: [
        {
          id: "m1",
          role: "assistant",
          content: "Sensitive salary cap is 720k [1].",
          citations: [
            {
              index: 1,
              documentId: "doc_1",
              documentName: "secret.pdf",
              collectionName: "HR",
              pageNumber: 1,
              quote: "720k",
            },
          ],
          createdAt: "2026-01-01T00:00:00Z",
        },
      ],
    };
    const refetchedRedacted: Conversation = {
      ...oldConv,
      messages: [
        {
          id: "m1",
          role: "assistant",
          content: "[Claim unavailable: access to supporting evidence was revoked; revalidation required.]",
          citations: [],
          revalidationRequired: true,
          revokedCitationCount: 1,
          createdAt: "2026-01-01T00:00:00Z",
        },
      ],
    };

    const merged = mergeRefetchedConversations([oldConv], [refetchedRedacted], null);
    expect(merged[0].messages[0].content).not.toContain("720k");
    expect(merged[0].messages[0].citations).toEqual([]);
    expect(merged[0].messages[0].revalidationRequired).toBe(true);
  });

  it("reduces 50 burst token commits while delivering first token synchronously", async () => {
    vi.useRealTimers();
    const flushes: string[] = [];
    const t0 = performance.now();
    let firstFlushMs = -1;
    const batcher = createTokenBatcher((chunk) => {
      if (firstFlushMs < 0) firstFlushMs = performance.now() - t0;
      flushes.push(chunk);
    });

    batcher.push("The ");
    for (let i = 0; i < 49; i++) {
      batcher.push(`word${i} `);
      if (i % 20 === 19) {
        await new Promise((resolve) => setTimeout(resolve, 20));
      }
    }
    batcher.flush();

    expect(firstFlushMs).toBeLessThan(2);
    expect(flushes.length).toBeLessThanOrEqual(5);
    expect(flushes.join("")).toContain("word48 ");
  });

  it("blocks tenant-switch, rapid switch, user change, and logout race conditions via ChatScopeGuard", () => {
    const guard = createChatScopeGuard("orgA", "user1");
    const epochA = guard.epoch();
    expect(guard.isStale(epochA)).toBe(false);

    // Simulate switching to Tenant B before Tenant A stream finishes
    expect(guard.syncScope("orgB", "user1")).toBe(true);
    expect(guard.isStale(epochA)).toBe(true);

    // Rapid switch back A -> B -> A must NOT un-stale the abandoned epochA stream
    expect(guard.syncScope("orgA", "user1")).toBe(true);
    expect(guard.isStale(epochA)).toBe(true);
    const epochA2 = guard.epoch();
    expect(guard.isStale(epochA2)).toBe(false);

    // Different user in the same org invalidates epochA2
    expect(guard.syncScope("orgA", "user2")).toBe(true);
    expect(guard.isStale(epochA2)).toBe(true);
    const epochUser2 = guard.epoch();

    // Logout clears active scope and invalidates user2 request
    expect(guard.syncScope("", "")).toBe(true);
    expect(guard.isStale(epochUser2)).toBe(true);

    // Delayed refetch cannot clobber unrelated scope or in-flight active conversation
    const merged = mergeRefetchedConversations(
      null,
      [{ id: "c_b", title: "B", collectionId: null, updatedAt: "", messageCount: 0, messages: [] }],
      "c_a",
    );
    expect(merged.map((c) => c.id)).toEqual(["c_b"]);

    // Failed tenant-switch / membership revocation classifies as non-retryable auth failure
    const membershipErr = classifyChatError(
      new ApiError("Not a member", 403, { code: "TENANT_ACCESS_DENIED" }),
    );
    expect(membershipErr.authRevoked).toBe(true);
    expect(membershipErr.retryable).toBe(false);
  });
});
