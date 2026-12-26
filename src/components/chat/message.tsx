"use client";

import * as React from "react";
import { toast } from "sonner";
import {
  AlertTriangle,
  Bot,
  Check,
  Copy,
  RefreshCw,
  Share2,
  ShieldAlert,
  ShieldCheck,
  ThumbsDown,
  ThumbsUp,
} from "lucide-react";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { cn, formatTime, initials } from "@/lib/utils";
import { copyToClipboard } from "@/lib/clipboard";
import { Markdown } from "@/components/chat/markdown";
import { CitationChip, CitationSource } from "@/components/chat/citation";
import { useMessageLineage, useVerifyMessageClaims } from "@/lib/queries";
import type { ChatMessage, Citation, CleveMessageVerifyResponse } from "@/lib/types";

interface MessageProps {
  message: ChatMessage;
  streaming?: boolean;
  stageLabel?: string;
  actionsDisabled?: boolean;
  activeCitation?: number | null;
  onCitationClick: (citation: Citation) => void;
  onFeedback?: (id: string, feedback: "up" | "down") => void;
  onRegenerate?: (id: string) => void;
  onRetry?: (id: string) => void;
  onRevalidate?: (id: string) => void;
  onClaimsVerified?: (res: CleveMessageVerifyResponse) => void;
  revalidating?: boolean;
  suggestedFollowUps?: string[];
  onFollowUp?: (question: string) => void;
}

export const Message = React.memo(function Message({
  message,
  streaming,
  stageLabel,
  actionsDisabled,
  activeCitation,
  onCitationClick,
  onFeedback,
  onRegenerate,
  onRetry,
  onRevalidate,
  onClaimsVerified,
  revalidating,
  suggestedFollowUps,
  onFollowUp,
}: MessageProps) {
  const [copied, setCopied] = React.useState(false);
  const [showLineage, setShowLineage] = React.useState(false);
  const lineageQuery = useMessageLineage(message.id, showLineage && !streaming && !message.error);
  const verifyClaimsMutation = useVerifyMessageClaims();
  const citations = React.useMemo(() => message.citations ?? [], [message.citations]);

  const citationRenderer = React.useCallback(
    (index: number) => (
      <CitationChip
        index={index}
        active={activeCitation === index}
        onClick={() => {
          const citation = citations.find((item) => item.index === index);
          if (citation) onCitationClick(citation);
        }}
      />
    ),
    [activeCitation, citations, onCitationClick],
  );

  const copy = async () => {
    const ok = await copyToClipboard(message.content);
    if (!ok) {
      toast.error("Clipboard permission denied. Please copy manually.");
      return;
    }
    setCopied(true);
    toast.success("Answer copied to clipboard.");
    setTimeout(() => setCopied(false), 1600);
  };

  const share = async () => {
    const sourcesText =
      citations.length > 0
        ? `\n\nSources:\n${citations
            .map(
              (c) =>
                `[${c.index}] ${c.documentName} (p. ${c.pageNumber}${
                  c.collectionName ? `, ${c.collectionName}` : ""
                })`,
            )
            .join("\n")}`
        : "";
    const ok = await copyToClipboard(`${message.content}${sourcesText}`);
    if (!ok) {
      toast.error("Clipboard permission denied. Please copy manually.");
      return;
    }
    toast.success("Answer with citations copied to clipboard.");
  };

  if (message.role === "user") {
    return (
      <div className="flex justify-end animate-fade-in">
        <div className="max-w-[85%] rounded-2xl rounded-br-md bg-primary px-4 py-2.5 text-sm leading-relaxed text-primary-foreground sm:max-w-[70%]">
          {message.content}
          <p className="mt-1 text-right text-[10px] text-primary-foreground/70">
            {formatTime(message.createdAt)}
          </p>
        </div>
      </div>
    );
  }

  return (
    <div className="flex gap-3 animate-fade-in">
      <span className="mt-0.5 flex h-8 w-8 shrink-0 items-center justify-center rounded-full bg-primary/10 text-primary">
        <Bot className="h-4 w-4" />
      </span>

      <div className="min-w-0 flex-1">
        <div className="mb-1 flex items-center gap-2 text-xs text-muted-foreground">
          <span className="font-medium text-foreground">Knowledge Assistant</span>
          {message.model ? (
            <span className="rounded border px-1.5 py-0.5 font-mono text-[10px]">
              {message.model}
            </span>
          ) : null}
          {streaming ? (
            <Badge variant="secondary" className="h-4 px-1.5 text-[10px] font-normal">
              {message.verified && message.content ? "Streaming verified" : "Verifying before display"}
            </Badge>
          ) : message.error ? (
            <Badge variant="destructive" className="h-4 px-1.5 text-[10px] font-normal">
              Blocked / Error
            </Badge>
          ) : message.cancelled ? (
            <Badge variant="secondary" className="h-4 px-1.5 text-[10px] font-normal">
              Stopped
            </Badge>
          ) : message.cached ? (
            <Badge variant="outline" className="h-4 px-1.5 text-[10px] font-normal">
              Verified (cached)
            </Badge>
          ) : message.revalidationRequired ? (
            <Badge variant="secondary" className="h-4 px-1.5 text-[10px] font-normal">
              Revalidation required
            </Badge>
          ) : message.verified ? (
            <Badge variant="outline" className="h-4 px-1.5 text-[10px] font-normal">
              Verified
            </Badge>
          ) : null}
          {message.latencyMs ? <span>{message.latencyMs} ms</span> : null}
          <span>{formatTime(message.createdAt)}</span>
        </div>

        {message.hasConflictingEvidence ? (
          <div
            role="status"
            className="mb-3 flex items-center gap-2 rounded-lg border border-amber-500/40 bg-amber-500/10 px-3 py-2 text-xs text-foreground"
          >
            <AlertTriangle className="h-4 w-4 shrink-0 text-amber-500" />
            <span>
              Disputed knowledge notice: supporting evidence for this response involves an open
              conflict between documents. Verify critical policy figures before acting on them.
            </span>
          </div>
        ) : null}

        {message.revalidationRequired || (message.revokedCitationCount ?? 0) > 0 ? (
          <div
            role="status"
            className="mb-3 flex flex-wrap items-center justify-between gap-2 rounded-lg border border-amber-500/40 bg-amber-500/10 px-3 py-2 text-xs text-foreground"
          >
            <div className="flex items-center gap-2">
              <AlertTriangle className="h-4 w-4 shrink-0 text-amber-500" />
              <span>
                {(message.revokedCitationCount ?? 0) > 0
                  ? `Evidence changed: access to ${message.revokedCitationCount} supporting source(s) was revoked. Revalidate claims against currently authorized evidence.`
                  : "Evidence changed: supporting document version or trust status changed. Revalidate claims against currently authorized evidence."}
              </span>
            </div>
            {onRevalidate ? (
              <Button
                type="button"
                size="sm"
                variant="outline"
                className="h-7 text-xs"
                disabled={revalidating}
                onClick={() => onRevalidate(message.id)}
              >
                {revalidating ? "Revalidating…" : "Revalidate answer"}
              </Button>
            ) : null}
          </div>
        ) : null}

        {streaming && !message.content ? (
          <div className="py-1">
            <StreamingIndicator label={stageLabel} />
          </div>
        ) : (
          <Markdown
            content={message.content}
            className="text-foreground"
            citationRenderer={citationRenderer}
          />
        )}
        {streaming && message.content ? (
          <span
            className="inline-block h-4 w-2 translate-y-0.5 animate-caret-blink bg-primary"
            aria-hidden="true"
          />
        ) : null}

        {message.error ? (
          <div
            role="alert"
            className="mt-3 flex flex-wrap items-center justify-between gap-2 rounded-lg border border-destructive/40 bg-destructive/10 px-3 py-2 text-xs text-foreground"
          >
            <div className="flex items-center gap-2">
              <AlertTriangle className="h-4 w-4 shrink-0 text-destructive" />
              <span>{message.error}</span>
            </div>
            {onRetry && message.errorRetryable !== false ? (
              <Button
                type="button"
                size="sm"
                variant="outline"
                className="h-7 gap-1.5 text-xs"
                disabled={actionsDisabled}
                onClick={() => onRetry(message.id)}
              >
                <RefreshCw className="h-3 w-3" />
                Retry
              </Button>
            ) : null}
          </div>
        ) : null}

        {citations.length > 0 && !streaming && !message.error ? (
          <div className="mt-4 rounded-xl border bg-muted/30 p-3">
            <p className="mb-2 flex items-center gap-2 text-xs font-semibold uppercase tracking-wide text-muted-foreground">
              <span className="h-px flex-1 bg-border" />
              {message.revalidationRequired || (message.revokedCitationCount ?? 0) > 0
                ? "Authorized Sources (Revalidation Notice)"
                : "Verified Sources"}
              <span className="h-px flex-1 bg-border" />
            </p>
            <div className="space-y-2">
              {citations.map((citation) => (
                <CitationSource
                  key={citation.index}
                  index={citation.index}
                  documentName={citation.documentName}
                  collectionName={citation.collectionName}
                  pageNumber={citation.pageNumber}
                  quote={citation.quote}
                  active={activeCitation === citation.index}
                  onClick={() => onCitationClick(citation)}
                />
              ))}
            </div>
          </div>
        ) : null}

        {!streaming && !message.error ? (
          <div className="mt-2.5 flex flex-wrap items-center gap-1">
            <ActionButton
              label={copied ? "Copied" : "Copy answer"}
              onClick={() => void copy()}
            >
              {copied ? <Check className="h-3.5 w-3.5" /> : <Copy className="h-3.5 w-3.5" />}
            </ActionButton>
            <ActionButton
              label="Regenerate"
              disabled={actionsDisabled}
              onClick={() => onRegenerate?.(message.id)}
            >
              <RefreshCw className="h-3.5 w-3.5" />
            </ActionButton>
            {message.cancelled && onRetry ? (
              <ActionButton
                label="Retry"
                disabled={actionsDisabled}
                onClick={() => onRetry(message.id)}
              >
                <RefreshCw className="h-3.5 w-3.5" />
              </ActionButton>
            ) : null}
            <ActionButton
              label="Helpful"
              active={message.feedback === "up"}
              onClick={() => onFeedback?.(message.id, "up")}
            >
              <ThumbsUp className="h-3.5 w-3.5" />
            </ActionButton>
            <ActionButton
              label="Not helpful"
              active={message.feedback === "down"}
              onClick={() => onFeedback?.(message.id, "down")}
            >
              <ThumbsDown className="h-3.5 w-3.5" />
            </ActionButton>
            <ActionButton label="Copy with sources" onClick={() => void share()}>
              <Share2 className="h-3.5 w-3.5" />
            </ActionButton>
            <ActionButton
              label={showLineage ? "Hide lineage" : "Evidence lineage"}
              active={showLineage}
              onClick={() => setShowLineage((current) => !current)}
            >
              {message.revalidationRequired ? (
                <ShieldAlert className="h-3.5 w-3.5 text-amber-500" />
              ) : (
                <ShieldCheck className="h-3.5 w-3.5" />
              )}
            </ActionButton>
            {onRevalidate && (message.revalidationRequired || showLineage) ? (
              <ActionButton
                label={revalidating ? "Revalidating…" : "Revalidate"}
                onClick={() => onRevalidate(message.id)}
              >
                <RefreshCw className={cn("h-3.5 w-3.5", revalidating && "animate-spin")} />
              </ActionButton>
            ) : null}
          </div>
        ) : null}

        {showLineage && !streaming ? (
          <div className="mt-3 space-y-3 rounded-xl border bg-muted/20 p-3 text-xs">
            <div className="flex items-center justify-between gap-2">
              <p className="font-semibold uppercase tracking-wide text-muted-foreground">
                Claim Verification &amp; Evidence Lineage
              </p>
              <div className="flex items-center gap-2">
                {lineageQuery.isFetching ? (
                  <span className="text-muted-foreground">Checking current permissions…</span>
                ) : null}
                <Button
                  size="sm"
                  variant="outline"
                  className="h-6 px-2 text-[11px]"
                  disabled={verifyClaimsMutation.isPending}
                  onClick={() =>
                    verifyClaimsMutation.mutate(message.id, {
                      onSuccess: (data) => onClaimsVerified?.(data),
                    })
                  }
                >
                  {verifyClaimsMutation.isPending ? "Verifying…" : "Verify Claims"}
                </Button>
              </div>
            </div>
            {lineageQuery.isError ? (
              <p className="text-destructive">Unable to load evidence lineage.</p>
            ) : (
              <>
                {(lineageQuery.data?.claims ?? message.claims ?? []).length > 0 ? (
                  <div className="space-y-2">
                    {(lineageQuery.data?.claims ?? message.claims ?? []).map((claim) => {
                      const cleveStatus = claim.cleveStatus ?? "SUPPORTED";
                      const cleveVariant =
                        cleveStatus === "SUPPORTED"
                          ? "outline"
                          : cleveStatus === "PARTIALLY_SUPPORTED" ||
                              cleveStatus === "NOT_VERIFIABLE"
                            ? "secondary"
                            : "destructive";
                      return (
                        <div key={claim.id} className="rounded-lg border bg-background/70 p-2.5">
                          <div className="mb-1 flex flex-wrap items-center justify-between gap-2">
                            <span className="font-medium text-muted-foreground">
                              Claim #{claim.claimIndex}
                            </span>
                            <div className="flex flex-wrap items-center gap-1.5">
                              <Badge variant={cleveVariant} className="text-[10px]">
                                {cleveStatus}
                              </Badge>
                              <Badge
                                variant={
                                  claim.verificationStatus === "VERIFIED"
                                    ? "outline"
                                    : claim.verificationStatus === "REVALIDATION_REQUIRED"
                                      ? "secondary"
                                      : "destructive"
                                }
                                className="text-[10px]"
                              >
                                RELE: {claim.verificationStatus}
                              </Badge>
                              {claim.evidenceTrustStatus &&
                              claim.evidenceTrustStatus !== "VERIFIED" ? (
                                <Badge variant="secondary" className="text-[10px]">
                                  {claim.evidenceTrustStatus}
                                </Badge>
                              ) : null}
                            </div>
                          </div>
                          <p className="text-foreground">
                            {claim.verificationStatus === "REVOKED_EVIDENCE" ||
                            claim.verificationStatus === "REVALIDATION_REQUIRED" ||
                            claim.verificationStatus === "UNSUPPORTED"
                              ? claim.revalidatedText || claim.claimText
                              : (claim.validatedText ?? (claim.revalidatedText || claim.claimText))}
                          </p>
                          {claim.verificationExplanation ? (
                            <p className="mt-1 text-[11px] text-muted-foreground">
                              {claim.verificationExplanation}
                            </p>
                          ) : null}
                        </div>
                      );
                    })}
                  </div>
                ) : (
                  <p className="text-muted-foreground">No claim breakdown stored for this message.</p>
                )}

                {(lineageQuery.data?.lineage ?? []).length > 0 ? (
                  <div className="space-y-1 border-t pt-2">
                    <p className="font-medium text-muted-foreground">Supporting chunks</p>
                    <div className="flex flex-wrap gap-1.5">
                      {(lineageQuery.data?.lineage ?? []).map((item) => (
                        <Badge
                          key={item.id}
                          variant={item.authorizedForViewer ? "secondary" : "destructive"}
                          className="text-[10px] font-normal"
                        >
                          {item.authorizedForViewer
                            ? `${item.documentName ?? "Document"} (v${item.documentVersion ?? 1}) · p.${item.pageNumber}`
                            : item.evidenceStatus === "DELETED"
                              ? "Deleted source redacted"
                              : "Revoked source redacted"}
                        </Badge>
                      ))}
                    </div>
                  </div>
                ) : null}
              </>
            )}
          </div>
        ) : null}

        {suggestedFollowUps?.length ? (
          <div className="mt-4 flex flex-wrap gap-2">
            {suggestedFollowUps.map((question) => (
              <button
                key={question}
                type="button"
                disabled={actionsDisabled}
                onClick={() => onFollowUp?.(question)}
                className="rounded-full border bg-card px-3 py-1.5 text-xs text-muted-foreground transition-colors hover:border-primary/50 hover:text-foreground disabled:cursor-not-allowed disabled:opacity-50"
              >
                {question}
              </button>
            ))}
          </div>
        ) : null}
      </div>
    </div>
  );
});

function ActionButton({
  label,
  onClick,
  active,
  disabled,
  children,
}: {
  label: string;
  onClick: () => void;
  active?: boolean;
  disabled?: boolean;
  children: React.ReactNode;
}) {
  return (
    <Button
      variant="ghost"
      size="sm"
      disabled={disabled}
      onClick={onClick}
      aria-label={label}
      className={cn(
        "h-7 gap-1.5 px-2 text-xs text-muted-foreground hover:text-foreground",
        active && "bg-primary/10 text-primary hover:bg-primary/15 hover:text-primary",
      )}
    >
      {children}
      <span className="hidden sm:inline">{label}</span>
    </Button>
  );
}

export function StreamingIndicator({ label }: { label?: string }) {
  return (
    <span className="inline-flex items-center gap-1.5 text-xs text-muted-foreground">
      <span className="flex gap-1">
        <span className="h-1.5 w-1.5 animate-bounce rounded-full bg-primary [animation-delay:-0.2s]" />
        <span className="h-1.5 w-1.5 animate-bounce rounded-full bg-primary [animation-delay:-0.1s]" />
        <span className="h-1.5 w-1.5 animate-bounce rounded-full bg-primary" />
      </span>
      {label || "Retrieving passages…"}
    </span>
  );
}

export function UserAvatar({ name }: { name: string }) {
  return (
    <span className="mt-0.5 flex h-8 w-8 shrink-0 items-center justify-center rounded-full bg-secondary text-xs font-semibold">
      {initials(name)}
    </span>
  );
}
