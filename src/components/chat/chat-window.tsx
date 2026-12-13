"use client";

import * as React from "react";
import { useSearchParams } from "next/navigation";
import { useQueryClient } from "@tanstack/react-query";
import { toast } from "sonner";
import {
  Eraser,
  Menu,
  PanelLeftClose,
  Sparkles,
  SquarePen,
} from "lucide-react";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { Sheet, SheetContent } from "@/components/ui/sheet";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { Skeleton } from "@/components/common/skeletons";
import { ConversationList } from "@/components/chat/conversation-list";
import { Message } from "@/components/chat/message";
import { MessageInput } from "@/components/chat/message-input";
import {
  appendMessageToken,
  classifyChatError,
  createChatScopeGuard,
  createTokenBatcher,
  mergeRefetchedConversations,
  patchMessageInConversations,
  removeMessagePairOrAssistant,
  resolveStreamStageLabel,
  type ChatScopeGuard,
  type StreamStage,
  type TokenBatcher,
} from "@/components/chat/streaming-helpers";
import { SourcePreview } from "@/components/chat/source-preview";
import { UploadDialog } from "@/components/documents/upload-dialog";
import {
  createConversation,
  getConversation,
  streamAnswer,
  submitFeedback,
} from "@/lib/api/chat";
import { ApiError, USE_MOCKS } from "@/lib/api/client";
import {
  queryKeys,
  useCollections,
  useConversations,
  useDeleteConversation,
  useDocument,
  useRevalidateMessage,
} from "@/lib/queries";
import { useAuthStore, useUIStore } from "@/stores/ui";
import { suggestedQuestions as mockSuggestedQuestions } from "@/lib/mock/conversations";
import type {
  ChatMessage,
  Citation,
  CleveMessageVerifyResponse,
  Collection,
  Conversation,
} from "@/lib/types";

const defaultStarterQuestions = [
  "Summarize the key policies in our knowledge base",
  "What security or compliance controls are documented?",
  "Which procedures apply to onboarding and access reviews?",
  "What incident response steps are defined?",
];

const suggestedQuestions = USE_MOCKS ? mockSuggestedQuestions : defaultStarterQuestions;

const followUps: Record<string, string[]> = {
  default: [
    "What exceptions apply?",
    "Who approves this?",
    "Where is this documented?",
  ],
  security: ["What is the escalation path?", "How often are reviews run?", "Show the data classes"],
  finance: ["Break this down by cost centre", "What is the runway?", "Compare to last quarter"],
};

function pickFollowUps(content: string): string[] {
  if (/security|access|mfa|incident/i.test(content)) return followUps.security;
  if (/expense|cash|budget|financ/i.test(content)) return followUps.finance;
  return followUps.default;
}

function newId(prefix: string) {
  return `${prefix}_${Date.now().toString(36)}${Math.random().toString(36).slice(2, 7)}`;
}

export function ChatWindow() {
  const searchParams = useSearchParams();
  const collectionParam = searchParams.get("collection");
  const documentParam = searchParams.get("document");
  const queryClient = useQueryClient();
  const activeOrgId = useUIStore((state) => state.activeOrganizationId);
  const currentUserId = useAuthStore((state) => state.user?.id ?? "");

  const conversationsQuery = useConversations();
  const collections = useCollections();
  const focusedDocument = useDocument(documentParam ?? "");
  const deleteConversation = useDeleteConversation();
  const revalidateMutation = useRevalidateMessage();

  const [conversations, setConversations] = React.useState<Conversation[] | null>(null);
  const [activeId, setActiveId] = React.useState<string | null>(null);
  const [collectionId, setCollectionId] = React.useState(collectionParam || "all");
  const [input, setInput] = React.useState("");
  const [generating, setGenerating] = React.useState(false);
  const [streamStage, setStreamStage] = React.useState<StreamStage>("retrieving");
  const [activeCitation, setActiveCitation] = React.useState<Citation | null>(null);
  const [mobileListOpen, setMobileListOpen] = React.useState(false);
  const [uploadOpen, setUploadOpen] = React.useState(false);

  const abortRef = React.useRef<AbortController | null>(null);
  const convoFetchAbortRef = React.useRef<AbortController | null>(null);
  const batcherRef = React.useRef<TokenBatcher | null>(null);
  const inFlightRef = React.useRef(false);
  const inFlightConvIdRef = React.useRef<string | null>(null);
  const scrollRef = React.useRef<HTMLDivElement>(null);
  const scrollRafRef = React.useRef<number | null>(null);
  const conversationsRef = React.useRef<Conversation[] | null>(null);
  const activeIdRef = React.useRef<string | null>(null);
  const collectionIdRef = React.useRef<string>(collectionId);
  const scopeGuardRef = React.useRef<ChatScopeGuard>(
    createChatScopeGuard(activeOrgId, currentUserId),
  );

  conversationsRef.current = conversations;
  activeIdRef.current = activeId;
  collectionIdRef.current = collectionId;

  React.useEffect(() => {
    return () => {
      abortRef.current?.abort();
      convoFetchAbortRef.current?.abort();
      batcherRef.current?.cancel();
      if (scrollRafRef.current !== null && typeof cancelAnimationFrame === "function") {
        cancelAnimationFrame(scrollRafRef.current);
      }
    };
  }, []);

  React.useEffect(() => {
    if (collectionParam) {
      setCollectionId(collectionParam);
      setActiveId(null);
    }
  }, [collectionParam]);

  React.useEffect(() => {
    if (documentParam && focusedDocument.data) {
      if (focusedDocument.data.collectionId) {
        setCollectionId(focusedDocument.data.collectionId);
      }
      setActiveId(null);
      setInput((current) =>
        current.trim()
          ? current
          : `Summarize the key points and obligations in ${focusedDocument.data.name}.`,
      );
    }
  }, [documentParam, focusedDocument.data]);

  React.useEffect(() => {
    if (!scopeGuardRef.current.syncScope(activeOrgId, currentUserId)) return;
    abortRef.current?.abort();
    convoFetchAbortRef.current?.abort();
    batcherRef.current?.cancel();
    inFlightRef.current = false;
    inFlightConvIdRef.current = null;
    activeIdRef.current = null;
    setGenerating(false);
    setStreamStage("retrieving");
    setConversations(null);
    setActiveId(null);
    setActiveCitation(null);
    setInput("");
  }, [activeOrgId, currentUserId]);

  React.useEffect(() => {
    if (conversationsQuery.isError) {
      const err = conversationsQuery.error;
      if (err instanceof ApiError && (err.status === 403 || err.status === 404)) {
        setConversations([]);
        setActiveId(null);
        setActiveCitation(null);
      }
      return;
    }
    if (!conversationsQuery.data) return;
    const remote = conversationsQuery.data;
    setConversations((current) =>
      mergeRefetchedConversations(current, remote, inFlightConvIdRef.current),
    );
    setActiveId((currentActive) => {
      if (currentActive === null) {
        return !collectionParam && !documentParam ? (remote[0]?.id ?? null) : null;
      }
      if (
        remote.some((item) => item.id === currentActive) ||
        inFlightConvIdRef.current === currentActive
      ) {
        return currentActive;
      }
      setActiveCitation(null);
      return remote[0]?.id ?? null;
    });
  }, [
    conversationsQuery.data,
    conversationsQuery.isError,
    conversationsQuery.error,
    collectionParam,
    documentParam,
  ]);

  const active = React.useMemo(
    () => conversations?.find((item) => item.id === activeId) ?? null,
    [conversations, activeId],
  );
  const messages = React.useMemo(() => active?.messages ?? [], [active]);
  const lastMessage = messages[messages.length - 1];
  const lastMessageContent = lastMessage?.content ?? "";
  const lastMessageId = lastMessage?.id;
  const stageLabel = React.useMemo(() => resolveStreamStageLabel(streamStage), [streamStage]);

  React.useEffect(() => {
    const el = scrollRef.current;
    if (!el) return;
    if (generating) {
      if (scrollRafRef.current !== null) return;
      if (typeof requestAnimationFrame === "function") {
        scrollRafRef.current = requestAnimationFrame(() => {
          scrollRafRef.current = null;
          el.scrollTop = el.scrollHeight;
        });
      } else {
        el.scrollTop = el.scrollHeight;
      }
      return;
    }
    el.scrollTo({
      top: el.scrollHeight,
      behavior: "smooth",
    });
  }, [activeId, messages.length, lastMessageContent, generating]);

  const patchConversation = React.useCallback(
    (id: string, updater: (conversation: Conversation) => Conversation) =>
      setConversations((current) =>
        current ? current.map((item) => (item.id === id ? updater(item) : item)) : current,
      ),
    [],
  );

  const patchMessage = React.useCallback(
    (conversationId: string, messageId: string, patch: Partial<ChatMessage>) =>
      setConversations((current) =>
        patchMessageInConversations(current, conversationId, messageId, patch),
      ),
    [],
  );

  const runAnswerRequest = React.useCallback(
    async (
      rawQuestion: string,
      retryTarget?: { conversationId: string; userMessage: ChatMessage; assistantId: string },
    ) => {
      const question = rawQuestion.trim();
      if (!question || inFlightRef.current) return;

      const requestEpoch = scopeGuardRef.current.epoch();
      inFlightRef.current = true;
      setGenerating(true);
      setStreamStage("retrieving");
      const controller = new AbortController();
      abortRef.current = controller;

      let conversationId: string | null = retryTarget?.conversationId ?? null;
      let assistantId: string | null = retryTarget?.assistantId ?? null;

      const batcher = createTokenBatcher((delta) => {
        if (scopeGuardRef.current.isStale(requestEpoch)) return;
        if (!conversationId || !assistantId) return;
        setStreamStage("streaming");
        setConversations((current) =>
          appendMessageToken(current, conversationId!, assistantId!, delta),
        );
      });
      batcherRef.current = batcher;

      try {
        if (!conversationId) {
          if (activeIdRef.current) {
            conversationId = activeIdRef.current;
          } else {
            const activeCollection = collectionIdRef.current;
            const created = await createConversation(
              "New conversation",
              activeCollection === "all" ? null : activeCollection,
            );
            if (controller.signal.aborted || scopeGuardRef.current.isStale(requestEpoch)) {
              throw new DOMException("Aborted", "AbortError");
            }
            conversationId = created.id;
            activeIdRef.current = created.id;
            setConversations((current) => [created, ...(current ?? [])]);
            setActiveId(created.id);
          }
        }
        if (scopeGuardRef.current.isStale(requestEpoch)) {
          throw new DOMException("Aborted", "AbortError");
        }
        inFlightConvIdRef.current = conversationId;

        let userMessage: ChatMessage;
        let assistantMessage: ChatMessage;

        if (retryTarget) {
          userMessage = retryTarget.userMessage;
          assistantMessage = {
            id: retryTarget.assistantId,
            role: "assistant",
            content: "",
            citations: [],
            provisional: false,
            verified: false,
            cancelled: false,
            error: undefined,
            errorCode: undefined,
            errorRetryable: undefined,
            claims: undefined,
            createdAt: new Date().toISOString(),
          };
          patchMessage(conversationId, retryTarget.assistantId, {
            content: "",
            citations: [],
            provisional: false,
            verified: false,
            cancelled: false,
            error: undefined,
            errorCode: undefined,
            errorRetryable: undefined,
            claims: undefined,
          });
        } else {
          userMessage = {
            id: newId("msg"),
            role: "user",
            content: question,
            createdAt: new Date().toISOString(),
          };
          assistantId = newId("msg");
          assistantMessage = {
            id: assistantId,
            role: "assistant",
            content: "",
            citations: [],
            provisional: false,
            verified: false,
            createdAt: new Date().toISOString(),
          };

          const targetConvId = conversationId;
          setConversations((current) =>
            (current ?? []).map((item) =>
              item.id === targetConvId
                ? {
                    ...item,
                    title:
                      item.messages.length === 0 && item.title === "New conversation"
                        ? question.slice(0, 48)
                        : item.title,
                    messageCount: item.messages.length + 2,
                    updatedAt: new Date().toISOString(),
                    messages: [...item.messages, userMessage, assistantMessage],
                  }
                : item,
            ),
          );
          setInput("");
        }

        const targetConvId = conversationId;
        const targetAssistantId = assistantId!;
        const result = await streamAnswer(
          question,
          {
            signal: controller.signal,
            onToken: (token) => {
              if (scopeGuardRef.current.isStale(requestEpoch)) return;
              setStreamStage("streaming");
              batcher.push(token);
            },
            onCitations: (citations) => {
              if (scopeGuardRef.current.isStale(requestEpoch)) return;
              batcher.flush();
              patchMessage(targetConvId, targetAssistantId, { citations });
            },
            onMeta: (meta) => {
              if (scopeGuardRef.current.isStale(requestEpoch)) return;
              if (meta.stage) {
                setStreamStage(meta.stage);
              } else if (meta.cached) {
                setStreamStage("cached");
              } else if (meta.verified) {
                setStreamStage("streaming");
              } else if (meta.provisional) {
                setStreamStage("generating");
              } else {
                setStreamStage("verifying");
              }
              patchMessage(targetConvId, targetAssistantId, {
                model: meta.model,
                latencyMs: meta.latencyMs,
                tokenCount: meta.tokenCount,
                provisional: Boolean(meta.provisional),
                verified: Boolean(meta.verified),
                cached: meta.cached,
                hasConflictingEvidence: meta.hasConflictingEvidence,
              });
            },
            onFinalMessage: (verified) => {
              if (scopeGuardRef.current.isStale(requestEpoch)) return;
              batcher.flush();
              patchMessage(targetConvId, targetAssistantId, {
                ...verified,
                provisional: false,
                verified: true,
                cancelled: false,
                error: undefined,
                errorCode: undefined,
                errorRetryable: undefined,
              });
            },
          },
          targetConvId,
          { user: userMessage, assistant: assistantMessage },
        );

        if (scopeGuardRef.current.isStale(requestEpoch)) return;
        batcher.flush();
        patchMessage(targetConvId, targetAssistantId, {
          id: result.id ?? targetAssistantId,
          content: result.content,
          citations: result.citations,
          model: result.model,
          latencyMs: result.latencyMs,
          tokenCount: result.tokenCount,
          provisional: false,
          verified: true,
          cancelled: false,
          error: undefined,
          errorCode: undefined,
          errorRetryable: undefined,
          revalidationRequired: result.revalidationRequired,
          hasConflictingEvidence: result.hasConflictingEvidence,
          revokedCitationCount: result.revokedCitationCount,
          claims: result.claims,
        });
        void queryClient.invalidateQueries({ queryKey: queryKeys.conversations });
        void queryClient.invalidateQueries({ queryKey: queryKeys.conversation(targetConvId) });
      } catch (error) {
        batcher.cancel();
        if (scopeGuardRef.current.isStale(requestEpoch)) return;
        if (error instanceof DOMException && error.name === "AbortError") {
          if (conversationId && assistantId) {
            const existingMsg = conversationsRef.current
              ?.find((item) => item.id === conversationId)
              ?.messages.find((m) => m.id === assistantId);
            if (existingMsg && existingMsg.content.trim().length > 0 && existingMsg.verified) {
              patchMessage(conversationId, assistantId, {
                provisional: false,
                verified: false,
                cancelled: true,
              });
            } else {
              const targetConvId = conversationId;
              const targetAssistantId = assistantId;
              setConversations((current) =>
                removeMessagePairOrAssistant(current, targetConvId, targetAssistantId),
              );
            }
          }
          toast.info("Generation stopped.");
        } else {
          const classified = classifyChatError(error);
          if (conversationId && assistantId) {
            // Fail closed: clear partial unverified or revoked batch text/citations cleanly.
            patchMessage(conversationId, assistantId, {
              content: "",
              citations: [],
              claims: undefined,
              provisional: false,
              verified: false,
              cancelled: false,
              error: classified.message,
              errorCode: classified.code,
              errorRetryable: classified.retryable,
            });
          }
          setActiveCitation(null);
          if (classified.authRevoked || (error instanceof ApiError && error.status === 409)) {
            void queryClient.invalidateQueries({ queryKey: queryKeys.conversations });
            if (conversationId) {
              const refreshedConvId = conversationId;
              void queryClient.invalidateQueries({
                queryKey: queryKeys.conversation(refreshedConvId),
              });
              void getConversation(refreshedConvId, convoFetchAbortRef.current?.signal)
                .then((fresh) => {
                  if (
                    scopeGuardRef.current.isStale(requestEpoch) ||
                    inFlightConvIdRef.current === refreshedConvId
                  ) {
                    return;
                  }
                  patchConversation(refreshedConvId, () => fresh);
                })
                .catch(() => undefined);
            }
          }
          toast.error(classified.message);
        }
      } finally {
        batcher.cancel();
        if (!scopeGuardRef.current.isStale(requestEpoch)) {
          batcherRef.current = null;
          inFlightRef.current = false;
          inFlightConvIdRef.current = null;
          setGenerating(false);
          setStreamStage("retrieving");
          abortRef.current = null;
        }
      }
    },
    [patchConversation, patchMessage, queryClient],
  );

  const send = React.useCallback(
    (raw: string) => runAnswerRequest(raw),
    [runAnswerRequest],
  );

  const stop = React.useCallback(() => {
    abortRef.current?.abort();
  }, []);

  const findTurnUserQuestion = React.useCallback(
    (conversationId: string, assistantMessageId: string): { userMessage: ChatMessage; index: number } | null => {
      const targetConv = conversationsRef.current?.find((item) => item.id === conversationId);
      if (!targetConv) return null;
      const idx = targetConv.messages.findIndex((message) => message.id === assistantMessageId);
      if (idx <= 0) return null;
      for (let i = idx - 1; i >= 0; i--) {
        if (targetConv.messages[i].role === "user") {
          return { userMessage: targetConv.messages[i], index: idx };
        }
      }
      return null;
    },
    [],
  );

  const regenerate = React.useCallback(
    (messageId: string) => {
      const convId = activeIdRef.current;
      if (!convId || inFlightRef.current) return;
      const found = findTurnUserQuestion(convId, messageId);
      if (!found) return;
      setConversations((current) =>
        (current ?? []).map((item) =>
          item.id === convId
            ? {
                ...item,
                messages: item.messages.filter(
                  (message) => message.id !== messageId && message.id !== found.userMessage.id,
                ),
                messageCount: Math.max(item.messageCount - 2, 0),
              }
            : item,
        ),
      );
      void runAnswerRequest(found.userMessage.content);
    },
    [findTurnUserQuestion, runAnswerRequest],
  );

  const retryMessage = React.useCallback(
    (messageId: string) => {
      const convId = activeIdRef.current;
      if (!convId || inFlightRef.current) return;
      const found = findTurnUserQuestion(convId, messageId);
      if (!found) return;
      void runAnswerRequest(found.userMessage.content, {
        conversationId: convId,
        userMessage: found.userMessage,
        assistantId: messageId,
      });
    },
    [findTurnUserQuestion, runAnswerRequest],
  );

  const handleFeedback = React.useCallback(
    (messageId: string, feedback: "up" | "down") => {
      const convId = activeIdRef.current;
      if (convId) patchMessage(convId, messageId, { feedback });
      void submitFeedback(messageId, feedback)
        .then(() => {
          toast.success(feedback === "up" ? "Thanks for the feedback." : "Feedback recorded.");
        })
        .catch((error) => {
          toast.error(error instanceof Error ? error.message : "Could not save feedback.");
        });
    },
    [patchMessage],
  );

  const handleCitationClick = React.useCallback(
    (citation: Citation) => setActiveCitation(citation),
    [],
  );

  const handleClaimsVerified = React.useCallback(
    (res: CleveMessageVerifyResponse) => {
      const convId = res.conversationId || activeIdRef.current;
      if (!convId) return;
      patchMessage(convId, res.messageId, {
        content: res.content,
        citations: res.citations,
        revalidationRequired: res.revalidationRequired,
        hasConflictingEvidence: res.hasConflictingEvidence,
        claims: res.claims,
      });
    },
    [patchMessage],
  );

  const handleRevalidate = React.useCallback(
    (messageId: string) => {
      const requestEpoch = scopeGuardRef.current.epoch();
      const convId = activeIdRef.current;
      revalidateMutation.mutate(messageId, {
        onSuccess: (res) => {
          if (scopeGuardRef.current.isStale(requestEpoch)) return;
          const targetConv = res.conversationId || convId;
          if (targetConv) {
            patchMessage(targetConv, messageId, {
              content: res.content,
              citations: res.citations,
              revalidationRequired: res.revalidationRequired,
              revokedCitationCount: 0,
              claims: res.claims,
            });
          }
        },
      });
    },
    [patchMessage, revalidateMutation],
  );

  const selectConversation = React.useCallback(
    async (id: string) => {
      const requestEpoch = scopeGuardRef.current.epoch();
      abortRef.current?.abort();
      convoFetchAbortRef.current?.abort();
      const fetchController = new AbortController();
      convoFetchAbortRef.current = fetchController;

      activeIdRef.current = id;
      setActiveId(id);
      setActiveCitation(null);
      setMobileListOpen(false);
      const local = conversationsRef.current?.find((item) => item.id === id);
      if (local) {
        setCollectionId(local.collectionId ?? "all");
      }
      try {
        const fresh = await getConversation(id, fetchController.signal);
        if (
          fetchController.signal.aborted ||
          scopeGuardRef.current.isStale(requestEpoch) ||
          activeIdRef.current !== id
        ) {
          return;
        }
        patchConversation(id, () => fresh);
        setCollectionId(fresh.collectionId ?? "all");
      } catch (error) {
        if (
          fetchController.signal.aborted ||
          scopeGuardRef.current.isStale(requestEpoch) ||
          activeIdRef.current !== id
        ) {
          return;
        }
        if (error instanceof ApiError && (error.status === 403 || error.status === 404)) {
          patchConversation(id, (existing) => ({
            ...existing,
            messages: [],
            messageCount: 0,
          }));
          toast.error("Conversation history is no longer accessible.");
        }
      }
    },
    [patchConversation],
  );

  const startNewConversation = React.useCallback(() => {
    abortRef.current?.abort();
    convoFetchAbortRef.current?.abort();
    activeIdRef.current = null;
    setActiveId(null);
    setInput("");
    setActiveCitation(null);
    setMobileListOpen(false);
  }, []);

  const removeConversation = React.useCallback(
    (id: string) => {
      if (activeIdRef.current === id) {
        abortRef.current?.abort();
      }
      deleteConversation.mutate(id, {
        onSuccess: () => {
          setConversations((current) => (current ?? []).filter((item) => item.id !== id));
          if (activeIdRef.current === id) setActiveId(null);
        },
      });
    },
    [deleteConversation],
  );

  const handleSelectConversation = React.useCallback(
    (id: string) => {
      void selectConversation(id);
    },
    [selectConversation],
  );

  const handleSubmitInput = React.useCallback(() => {
    void send(input);
  }, [input, send]);

  const handleFollowUp = React.useCallback(
    (question: string) => {
      void send(question);
    },
    [send],
  );

  const handleAttach = React.useCallback(() => setUploadOpen(true), []);

  const list = React.useMemo(
    () => (
      <ConversationList
        conversations={conversations ?? []}
        activeId={activeId}
        onSelect={handleSelectConversation}
        onNew={startNewConversation}
        onDelete={removeConversation}
      />
    ),
    [conversations, activeId, handleSelectConversation, startNewConversation, removeConversation],
  );

  const lastAssistant = React.useMemo(() => {
    for (let i = messages.length - 1; i >= 0; i--) {
      if (messages[i].role === "assistant") return messages[i];
    }
    return undefined;
  }, [messages]);
  const showFollowUps =
    Boolean(lastAssistant) &&
    !generating &&
    !lastAssistant?.error &&
    !lastAssistant?.revalidationRequired &&
    lastAssistant?.id === lastMessageId &&
    (lastAssistant?.citations?.length ?? 0) > 0;

  return (
    <div className="flex h-[calc(100vh-3.5rem)] min-h-[520px]">
      <aside className="hidden w-72 shrink-0 border-r bg-sidebar lg:block">{list}</aside>

      <Sheet open={mobileListOpen} onOpenChange={setMobileListOpen}>
        <SheetContent side="left" className="w-72 p-0">
          {list}
        </SheetContent>
      </Sheet>

      <section className="flex min-w-0 flex-1 flex-col">
        <header className="flex h-14 shrink-0 items-center justify-between gap-3 border-b px-4 sm:px-6">
          <div className="flex min-w-0 items-center gap-2">
            <Button
              variant="ghost"
              size="icon"
              className="h-8 w-8 lg:hidden"
              onClick={() => setMobileListOpen(true)}
              aria-label="Open conversation history"
            >
              <Menu className="h-4 w-4" />
            </Button>
            <span className="flex h-7 w-7 items-center justify-center rounded-md bg-primary/10 text-primary">
              <Sparkles className="h-4 w-4" />
            </span>
            <div className="min-w-0">
              <p className="truncate text-sm font-semibold leading-tight">
                Knowledge Assistant
              </p>
              <p className="truncate text-xs text-muted-foreground">
                Answers grounded in your organization&apos;s documents
              </p>
            </div>
          </div>

          <div className="flex shrink-0 items-center gap-2">
            <Badge variant="outline" className="hidden text-muted-foreground md:inline-flex">
              Citations enabled
            </Badge>
            <Select value={collectionId} onValueChange={setCollectionId}>
              <SelectTrigger className="h-8 w-[150px] text-xs" aria-label="Filter by collection">
                <SelectValue placeholder="Collection" />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="all">All collections</SelectItem>
                {collections.data?.map((collection) => (
                  <SelectItem key={collection.id} value={collection.id}>
                    {collection.name}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
            <Button
              variant="ghost"
              size="icon"
              className="h-8 w-8 text-muted-foreground"
              onClick={() => {
                if (activeId) removeConversation(activeId);
                else startNewConversation();
              }}
              aria-label="Clear conversation"
            >
              <Eraser className="h-4 w-4" />
            </Button>
            <Button
              variant="ghost"
              size="icon"
              className="hidden h-8 w-8 text-muted-foreground sm:inline-flex"
              onClick={startNewConversation}
              aria-label="New conversation"
            >
              <SquarePen className="h-4 w-4" />
            </Button>
          </div>
        </header>

        <div ref={scrollRef} className="scrollbar-thin min-h-0 flex-1 overflow-y-auto">
          <div className="mx-auto w-full max-w-3xl space-y-6 px-4 py-6 sm:px-6">
            {conversations === null ? (
              <div className="space-y-4">
                <Skeleton className="h-20 w-3/4 self-end" />
                <Skeleton className="h-28 w-full" />
              </div>
            ) : messages.length === 0 ? (
              <EmptyChat
                collections={collections.data ?? []}
                disabled={generating}
                onPick={handleFollowUp}
              />
            ) : (
              messages.map((message) => {
                const isStreamingMessage = generating && message.id === lastMessageId;
                return (
                  <Message
                    key={message.id}
                    message={message}
                    streaming={isStreamingMessage}
                    stageLabel={isStreamingMessage ? stageLabel : undefined}
                    actionsDisabled={generating}
                    activeCitation={
                      activeCitation && message.citations?.some((c) => c.index === activeCitation.index)
                        ? activeCitation.index
                        : null
                    }
                    onCitationClick={handleCitationClick}
                    onFeedback={handleFeedback}
                    onRegenerate={regenerate}
                    onRetry={retryMessage}
                    onRevalidate={handleRevalidate}
                    onClaimsVerified={handleClaimsVerified}
                    revalidating={
                      revalidateMutation.isPending && revalidateMutation.variables === message.id
                    }
                    suggestedFollowUps={
                      showFollowUps && message.id === lastAssistant?.id
                        ? pickFollowUps(message.content)
                        : undefined
                    }
                    onFollowUp={handleFollowUp}
                  />
                );
              })
            )}
          </div>
        </div>

        <div className="shrink-0 border-t bg-background/60 px-4 py-3 backdrop-blur sm:px-6">
          <div className="mx-auto w-full max-w-3xl">
            <MessageInput
              value={input}
              onChange={setInput}
              onSubmit={handleSubmitInput}
              onStop={stop}
              onAttach={handleAttach}
              generating={generating}
              disabled={conversations === null}
            />
            <p className="mt-2 text-center text-[11px] text-muted-foreground">
              Responses are grounded in your organization&apos;s documents. Verify critical details
              against the cited sources.
            </p>
          </div>
        </div>
      </section>

      <SourcePreview citation={activeCitation} onOpenChange={(open) => !open && setActiveCitation(null)} />
      <UploadDialog
        open={uploadOpen}
        onOpenChange={setUploadOpen}
        onUploaded={() => void collections.refetch()}
      />
    </div>
  );
}

const EmptyChat = React.memo(function EmptyChat({
  collections,
  disabled,
  onPick,
}: {
  collections: Collection[];
  disabled?: boolean;
  onPick: (question: string) => void;
}) {
  const starters =
    collections.length > 0 && !USE_MOCKS
      ? [
          `What are the key topics covered in ${collections[0].name}?`,
          ...defaultStarterQuestions.slice(0, 3),
        ]
      : suggestedQuestions;

  return (
    <div className="flex flex-col items-center justify-center py-16 text-center animate-fade-in">
      <span className="mb-4 flex h-12 w-12 items-center justify-center rounded-xl bg-primary/10 text-primary">
        <Sparkles className="h-6 w-6" />
      </span>
      <h2 className="text-lg font-semibold tracking-tight">Ask your knowledge base</h2>
      <p className="mt-1.5 max-w-md text-sm text-muted-foreground">
        Answers are generated only from documents your account can access, with citations back to
        the exact page.
      </p>

      <div className="mt-6 grid w-full max-w-lg gap-2 sm:grid-cols-2">
        {starters.map((question) => (
          <button
            key={question}
            type="button"
            disabled={disabled}
            onClick={() => onPick(question)}
            className="rounded-lg border bg-card p-3 text-left text-sm transition-colors hover:border-primary/50 hover:bg-muted/50 disabled:cursor-not-allowed disabled:opacity-50"
          >
            {question}
          </button>
        ))}
      </div>

      <div className="mt-6 flex items-center gap-2 text-xs text-muted-foreground">
        <PanelLeftClose className="hidden h-3.5 w-3.5 lg:block" />
        <span>Pick a past conversation on the left, or start fresh above.</span>
      </div>
    </div>
  );
});
