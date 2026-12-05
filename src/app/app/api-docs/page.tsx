"use client";

import * as React from "react";
import { toast } from "sonner";
import { Check, Copy, ExternalLink, FileCode2, Lock, ShieldCheck, Terminal } from "lucide-react";
import { PageHeader } from "@/components/common/page-header";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { useAuthStore, useUIStore } from "@/stores/ui";
import { copyToClipboard } from "@/lib/clipboard";

const API_BASE = process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000";

const endpoints = [
  { method: "POST", path: "/api/v1/auth/login", scope: "Public", desc: "Authenticate and receive session cookies + Bearer token" },
  { method: "POST", path: "/api/v1/auth/refresh", scope: "Cookie", desc: "Rotate access & refresh tokens using HttpOnly refresh cookie" },
  { method: "GET", path: "/api/v1/documents", scope: "Member+", desc: "List tenant-scoped documents visible to the caller" },
  { method: "POST", path: "/api/v1/documents/upload", scope: "Member+", desc: "Upload PDF, DOCX, TXT, MD, CSV, or JSON and index into Qdrant + FTS" },
  { method: "GET", path: "/api/v1/documents/{id}/download", scope: "Authorized", desc: "Download exact stored document bytes (audit logged)" },
  { method: "POST", path: "/api/v1/search/retrieve", scope: "Member+", desc: "Permission-aware hybrid/vector retrieval + reranking" },
  { method: "POST", path: "/api/v1/chat/conversations", scope: "Member+", desc: "Create a tenant- and collection-scoped conversation" },
  { method: "POST", path: "/api/v1/chat/conversations/{id}/messages", scope: "Member+", desc: "Ask a grounded question and receive citations" },
  { method: "GET", path: "/api/v1/collections", scope: "Member+", desc: "List collections with document counts and storage stats" },
  { method: "POST", path: "/api/v1/api-keys/{id}/rotate", scope: "Admin+", desc: "Revoke an active key and issue a replacement" },
];

const methodTone: Record<string, string> = {
  GET: "border-success/30 bg-success/10 text-success",
  POST: "border-primary/30 bg-primary/10 text-primary",
  PATCH: "border-warning/30 bg-warning/10 text-warning",
  DELETE: "border-destructive/30 bg-destructive/10 text-destructive",
};

export default function ApiDocsPage() {
  const activeOrgId = useUIStore((state) => state.activeOrganizationId);
  const orgs = useAuthStore((state) => state.organizations);
  const orgId = activeOrgId || orgs[0]?.id || "<your-organization-id>";
  const [copiedId, setCopiedId] = React.useState<string | null>(null);

  const curlExample = `curl -X POST "${API_BASE}/api/v1/search/retrieve" \\
  -H "Authorization: Bearer <ACCESS_TOKEN>" \\
  -H "X-Tenant-Id: ${orgId}" \\
  -H "Content-Type: application/json" \\
  -d '{"query": "What is our access review schedule?", "topK": 5}'`;

  const tsExample = `const res = await fetch("${API_BASE}/api/v1/chat/conversations/<CONV_ID>/messages", {
  method: "POST",
  credentials: "include",
  headers: {
    "Authorization": "Bearer <ACCESS_TOKEN>",
    "X-Tenant-Id": "${orgId}",
    "Content-Type": "application/json",
  },
  body: JSON.stringify({ role: "user", content: "Summarize the security policy." }),
});
const answer = await res.json();`;

  const pythonExample = `import httpx

with httpx.Client(base_url="${API_BASE}") as client:
    r = client.post(
        "/api/v1/search/retrieve",
        headers={"Authorization": "Bearer <ACCESS_TOKEN>", "X-Tenant-Id": "${orgId}"},
        json={"query": "incident response", "topK": 5},
    )
    print(r.json())`;

  const copyCode = async (id: string, text: string) => {
    const ok = await copyToClipboard(text);
    if (!ok) {
      toast.error("Clipboard permission denied. Please copy manually.");
      return;
    }
    setCopiedId(id);
    toast.success("Snippet copied.");
    setTimeout(() => setCopiedId(null), 1600);
  };

  return (
    <div className="mx-auto w-full max-w-[1500px] space-y-6 p-4 sm:p-6 lg:p-8">
      <PageHeader
        title="API Documentation"
        description="Integrate SecureRAG retrieval, grounded chat, and document ingestion into your services."
        actions={
          <div className="flex flex-wrap gap-2">
            <Button variant="outline" asChild>
              <a href={`${API_BASE}/docs`} target="_blank" rel="noreferrer">
                OpenAPI Swagger
                <ExternalLink className="ml-2 h-4 w-4" />
              </a>
            </Button>
            <Button variant="outline" asChild>
              <a href={`${API_BASE}/redoc`} target="_blank" rel="noreferrer">
                ReDoc
                <ExternalLink className="ml-2 h-4 w-4" />
              </a>
            </Button>
          </div>
        }
      />

      <div className="flex flex-wrap items-center gap-2">
        <Badge variant="secondary" className="gap-1.5">
          <Lock className="h-3.5 w-3.5 text-success" />
          Base URL: <code className="font-mono">{API_BASE}/api/v1</code>
        </Badge>
        <Badge variant="outline" className="gap-1.5 text-muted-foreground">
          <ShieldCheck className="h-3.5 w-3.5 text-primary" />
          Tenant ID: <code className="font-mono">{orgId}</code>
        </Badge>
      </div>

      <div className="grid gap-4 lg:grid-cols-3">
        <Card className="lg:col-span-2">
          <CardHeader>
            <CardTitle className="flex items-center gap-2 text-base font-semibold">
              <Terminal className="h-4 w-4 text-primary" />
              Quickstart examples
            </CardTitle>
            <CardDescription>
              Every request is authenticated and tenant-isolated server-side against your verified
              organization memberships.
            </CardDescription>
          </CardHeader>
          <CardContent>
            <Tabs defaultValue="curl">
              <TabsList>
                <TabsTrigger value="curl">cURL</TabsTrigger>
                <TabsTrigger value="typescript">TypeScript</TabsTrigger>
                <TabsTrigger value="python">Python</TabsTrigger>
              </TabsList>

              {[
                { id: "curl", code: curlExample },
                { id: "typescript", code: tsExample },
                { id: "python", code: pythonExample },
              ].map((item) => (
                <TabsContent key={item.id} value={item.id} className="mt-3">
                  <div className="relative rounded-lg border bg-muted/40 p-4">
                    <Button
                      size="sm"
                      variant="ghost"
                      className="absolute right-2 top-2 h-7 px-2 text-xs"
                      onClick={() => void copyCode(item.id, item.code)}
                    >
                      {copiedId === item.id ? (
                        <Check className="mr-1 h-3.5 w-3.5" />
                      ) : (
                        <Copy className="mr-1 h-3.5 w-3.5" />
                      )}
                      {copiedId === item.id ? "Copied" : "Copy"}
                    </Button>
                    <pre className="scrollbar-thin overflow-x-auto pr-16 font-mono text-xs leading-relaxed">
                      {item.code}
                    </pre>
                  </div>
                </TabsContent>
              ))}
            </Tabs>
          </CardContent>
        </Card>

        <Card>
          <CardHeader>
            <CardTitle className="flex items-center gap-2 text-base font-semibold">
              <ShieldCheck className="h-4 w-4 text-primary" />
              Authentication &amp; Security
            </CardTitle>
            <CardDescription>How requests are authorized</CardDescription>
          </CardHeader>
          <CardContent className="space-y-3 text-xs leading-relaxed text-muted-foreground">
            <div className="rounded-lg border bg-muted/20 p-3">
              <p className="font-semibold text-foreground">1. Bearer JWT or HttpOnly Cookie</p>
              <p className="mt-1">
                Pass <code className="font-mono">Authorization: Bearer &lt;token&gt;</code> or use
                browser credentials. Short-lived access tokens rotate via{" "}
                <code className="font-mono">POST /api/v1/auth/refresh</code>.
              </p>
            </div>
            <div className="rounded-lg border bg-muted/20 p-3">
              <p className="font-semibold text-foreground">2. Multi-Tenant Isolation</p>
              <p className="mt-1">
                <code className="font-mono">X-Tenant-Id</code> selects among organizations you
                belong to. Foreign tenant IDs are rejected with HTTP 403.
              </p>
            </div>
            <div className="rounded-lg border bg-muted/20 p-3">
              <p className="font-semibold text-foreground">3. Grounded Citations</p>
              <p className="mt-1">
                Citations in chat responses are resolved server-side from authorized retrieved chunks
                and never fabricated by the LLM.
              </p>
            </div>
          </CardContent>
        </Card>
      </div>

      <Card>
        <CardHeader>
          <CardTitle className="flex items-center gap-2 text-base font-semibold">
            <FileCode2 className="h-4 w-4 text-primary" />
            Core REST endpoints
          </CardTitle>
          <CardDescription>
            All paths are available under <code className="font-mono">/api/v1</code>
          </CardDescription>
        </CardHeader>
        <CardContent>
          <div className="divide-y rounded-lg border">
            {endpoints.map((ep) => (
              <div
                key={`${ep.method}-${ep.path}`}
                className="flex flex-col gap-2 px-4 py-3 sm:flex-row sm:items-center sm:justify-between"
              >
                <div className="flex min-w-0 items-center gap-3">
                  <Badge
                    variant="outline"
                    className={`w-16 justify-center font-mono text-[11px] ${
                      methodTone[ep.method] ?? ""
                    }`}
                  >
                    {ep.method}
                  </Badge>
                  <code className="truncate font-mono text-xs font-medium">{ep.path}</code>
                </div>
                <div className="flex items-center gap-3 text-xs text-muted-foreground">
                  <span>{ep.desc}</span>
                  <Badge variant="secondary" className="shrink-0 text-[10px]">
                    {ep.scope}
                  </Badge>
                </div>
              </div>
            ))}
          </div>
        </CardContent>
      </Card>
    </div>
  );
}
